"""역할 기반 LLM 라우터.

- 시작 시 각 백엔드(NVIDIA/Ollama) 가용성 탐지 + /v1/models 조회로 역할별 모델 자동 선별.
- 역할 config: backend(기본) → fallback(대체) → mock(최종) 순서로 폴백.
- NVIDIA 쪽은 모델 단위 폴백도 지원: 선택 모델 실패 시 preferred_models의 다음 후보로 재시도.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

from ..config import LLMConfig
from .client import OpenAICompatClient
from .mock import MockBackend
from .types import ChatBackend, ChatMessage, LLMError, LLMResult

logger = logging.getLogger(__name__)


@dataclass
class ResolvedRole:
    backend_name: str          # nvidia | ollama | mock
    model: str
    fallback_models: list[str] = field(default_factory=list)
    fallback_backend: Optional[str] = None   # 호출 시점 백엔드 폴백 (혼잡/장애 대비)


class LLMRouter:
    def __init__(self, cfg: LLMConfig):
        self.cfg = cfg
        self.backends: dict[str, ChatBackend] = {}
        self.available: dict[str, list[str]] = {}  # backend -> 조회된 모델 목록
        self.resolved: dict[str, ResolvedRole] = {}  # role -> 라우팅 결과
        self.mock = MockBackend()
        self.backends["mock"] = self.mock

    async def initialize(self) -> None:
        """백엔드 탐지 → 역할별 라우팅 확정. 실패해도 서버는 뜨되 mock으로 폴백."""
        nv = self.cfg.nvidia
        if self.cfg.mode == "mock":
            logger.warning("llm.mode=mock: 모든 역할을 mock 백엔드로 강제")
        else:
            if nv.api_key:
                client = OpenAICompatClient(
                    "nvidia", nv.base_url, api_key=nv.api_key,
                    timeout_s=nv.timeout_s, max_retries=nv.max_retries,
                    backoff_base_s=nv.backoff_base_s, rpm_limit=nv.rpm_limit,
                )
                try:
                    self.available["nvidia"] = await client.list_models()
                    self.backends["nvidia"] = client
                    logger.info("nvidia 사용 가능: 모델 %d개", len(self.available["nvidia"]))
                except Exception as e:
                    logger.warning("nvidia /models 조회 실패, 비활성화: %s", e)
                    await client.close()
            else:
                logger.warning("NVIDIA_API_KEY(%s) 미설정 → nvidia 백엔드 비활성화", nv.api_key_env)

            ol = self.cfg.ollama
            base = ol.base_url.rstrip("/")
            if not base.endswith("/v1"):
                base += "/v1"
            client = OpenAICompatClient(
                "ollama", base, timeout_s=ol.timeout_s,
                max_retries=ol.max_retries, backoff_base_s=ol.backoff_base_s,
            )
            try:
                self.available["ollama"] = await client.list_models()
                self.backends["ollama"] = client
                logger.info("ollama 사용 가능: %s", self.available["ollama"])
            except Exception as e:
                logger.warning("ollama 응답 없음, 비활성화: %s", e)
                await client.close()

        for role, rc in self.cfg.roles.items():
            self.resolved[role] = self._resolve_role(role, rc.backend, rc.fallback, rc.model)
            r = self.resolved[role]
            logger.info("역할 %-9s → %s / %s", role, r.backend_name, r.model)

    def _resolve_role(
        self, role: str, primary: str, fallback: Optional[str], forced_model: Optional[str]
    ) -> ResolvedRole:
        for backend_name in [primary, fallback]:
            if backend_name and backend_name in self.backends and backend_name != "mock":
                model = forced_model or self._auto_model(backend_name, role)
                if model:
                    other = fallback if backend_name == primary else None
                    fb_backend = (
                        other if other and other != "mock" and other in self.backends
                        and self._auto_model(other, role) else None
                    )
                    return ResolvedRole(
                        backend_name=backend_name,
                        model=model,
                        fallback_models=self._fallback_models(backend_name, model),
                        fallback_backend=fb_backend,
                    )
                logger.warning("역할 %s: %s에서 쓸 모델을 못 찾음", role, backend_name)
        if role == "embedding":
            logger.warning("임베딩 전용 모델 없음 → 해시 임베딩 폴백 (ollama pull nomic-embed-text 권장)")
        return ResolvedRole(backend_name="mock", model="mock-model")

    def _auto_model(self, backend_name: str, role: str = "") -> Optional[str]:
        listed = self.available.get(backend_name, [])
        if role == "embedding":
            # 임베딩은 전용 모델만 허용 — 생성 모델 임베딩은 느리고 품질이 낮다
            if backend_name != "ollama":
                return None
            for cand in self.cfg.ollama.preferred_embedding_models:
                for m in listed:
                    if m == cand or m.startswith(cand):
                        return m
            return None
        preferred = (
            self.cfg.nvidia.preferred_models if backend_name == "nvidia"
            else self.cfg.ollama.preferred_models
        )
        for cand in preferred:
            for m in listed:
                if m == cand or m.startswith(cand):
                    return m
        # 선호 목록에 매치가 없으면 instruct 계열 아무거나
        for m in listed:
            if "instruct" in m.lower():
                return m
        return listed[0] if listed else None

    def _fallback_models(self, backend_name: str, chosen: str) -> list[str]:
        listed = set(self.available.get(backend_name, []))
        preferred = (
            self.cfg.nvidia.preferred_models if backend_name == "nvidia"
            else self.cfg.ollama.preferred_models
        )
        return [m for m in preferred if m in listed and m != chosen]

    async def chat(
        self,
        role: str,
        messages: list[ChatMessage],
        *,
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> LLMResult:
        """역할 라우팅 + 모델 폴백 + 최종 mock 폴백까지 처리한 chat 호출."""
        r = self.resolved.get(role)
        if r is None:
            raise LLMError(f"알 수 없는 역할: {role}")
        backend = self.backends[r.backend_name]
        # 지연 상한을 위해 모델 폴백은 1개까지만 시도
        models_to_try = [r.model] + r.fallback_models[:1]
        last_err: Optional[Exception] = None
        for model in models_to_try:
            try:
                return await backend.chat(
                    messages, model=model, temperature=temperature, max_tokens=max_tokens
                )
            except LLMError as e:
                last_err = e
                # 혼잡(타임아웃/5xx)이면 같은 백엔드의 다른 모델도 같은 상태 → 형제 모델 건너뛰고
                # 곧장 백엔드 폴백으로. 모델 고유 오류(404 등)일 때만 다음 모델을 시도한다.
                if getattr(e, "retryable", False) and r.fallback_backend:
                    logger.warning("역할 %s: %s/%s 혼잡 → 형제 모델 건너뛰고 백엔드 폴백", role, r.backend_name, model)
                    break
                logger.warning("역할 %s: %s/%s 실패 → 다음 후보 시도 (%s)", role, r.backend_name, model, e)
        # 호출 시점 백엔드 폴백: 주 백엔드가 살아 있어도 혼잡하면 대체 백엔드로 계속 진행
        if r.fallback_backend:
            fb_model = self._auto_model(r.fallback_backend, role)
            if fb_model:
                logger.warning("역할 %s: %s 전멸 → %s/%s 로 백엔드 폴백", role, r.backend_name, r.fallback_backend, fb_model)
                try:
                    return await self.backends[r.fallback_backend].chat(
                        messages, model=fb_model, temperature=temperature, max_tokens=max_tokens
                    )
                except LLMError as e:
                    last_err = e
        raise LLMError(f"역할 {role}: 모든 모델 실패 ({last_err})")

    async def chat_stream(
        self, role: str, messages: list[ChatMessage], *,
        temperature: float = 0.7, max_tokens: int = 1024,
    ):
        """역할 라우팅 + 스트리밍. 첫 토큰 전에 실패하면 대체 백엔드로 폴백."""
        r = self.resolved.get(role)
        if r is None:
            raise LLMError(f"알 수 없는 역할: {role}")
        candidates: list[tuple[str, str]] = [(r.backend_name, r.model)]
        if r.fallback_backend:
            fb_model = self._auto_model(r.fallback_backend, role)
            if fb_model:
                candidates.append((r.fallback_backend, fb_model))
        last_err: Optional[Exception] = None
        for bname, model in candidates:
            yielded = False
            try:
                async for piece in self.backends[bname].chat_stream(
                    messages, model=model, temperature=temperature, max_tokens=max_tokens
                ):
                    yielded = True
                    yield piece
                return
            except LLMError as e:
                last_err = e
                if yielded:
                    return  # 이미 일부 출력됨 — 중간 실패는 종료
                logger.warning("역할 %s: %s/%s 스트림 실패 → 폴백", role, bname, model)
                continue
        if last_err:
            raise last_err

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """embedding 역할로 라우팅된 임베딩 호출. 실패 시 LLMError."""
        r = self.resolved.get("embedding")
        if r is None:
            raise LLMError("embedding 역할이 config에 없음")
        backend = self.backends[r.backend_name]
        return await backend.embed(texts, model=r.model)

    def status(self) -> dict:
        return {
            "mode": self.cfg.mode,
            "backends_up": [b for b in self.backends if b != "mock"],
            "roles": {
                role: {"backend": r.backend_name, "model": r.model, "fallback_models": r.fallback_models}
                for role, r in self.resolved.items()
            },
        }

    async def close(self) -> None:
        for b in self.backends.values():
            await b.close()
