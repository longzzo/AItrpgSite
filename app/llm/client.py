"""OpenAI 호환 chat.completions 클라이언트 + 레이트리밋/재시도 래퍼.

NVIDIA NIM과 Ollama 둘 다 /v1/chat/completions, /v1/models 를 제공하므로
하나의 클라이언트로 감싼다. 차이는 base_url·인증·리밋 정책뿐이다.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from typing import Optional

import httpx

from .types import ChatMessage, LLMError, LLMResult

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class OpenAICompatClient:
    """단일 OpenAI 호환 엔드포인트 클라이언트.

    rpm_limit이 있으면 요청 간 최소 간격(60/rpm 초)을 강제하는 직렬 큐로 동작하고,
    429/5xx/타임아웃은 지수 백오프(+지터, Retry-After 존중)로 재시도한다.
    """

    def __init__(
        self,
        name: str,
        base_url: str,
        *,
        api_key: Optional[str] = None,
        timeout_s: float = 60.0,
        max_retries: int = 3,
        backoff_base_s: float = 1.0,
        rpm_limit: Optional[int] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.max_retries = max_retries
        self.backoff_base_s = backoff_base_s
        self.min_interval_s = (60.0 / rpm_limit) if rpm_limit else 0.0
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            headers=headers,
            timeout=timeout_s,
            transport=transport,
        )
        self._queue_lock = asyncio.Lock()  # 요청 큐: 간격 강제를 위해 직렬화
        self._next_allowed = 0.0

    async def _throttle(self) -> None:
        if self.min_interval_s <= 0:
            return
        async with self._queue_lock:
            now = time.monotonic()
            wait = self._next_allowed - now
            if wait > 0:
                await asyncio.sleep(wait)
            self._next_allowed = max(now, self._next_allowed) + self.min_interval_s

    async def chat(
        self,
        messages: list[ChatMessage],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> LLMResult:
        # 스트리밍으로 요청한다: 느린 생성(무료 티어 70B 등)에서 읽기 타임아웃은
        # '전체 응답'이 아니라 '다음 청크'까지의 대기에만 걸리므로 훨씬 견고하다.
        payload = {
            "model": model,
            "messages": [m.as_dict() for m in messages],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        last_err: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            await self._throttle()
            try:
                async with self._http.stream("POST", "/chat/completions", json=payload) as resp:
                    if resp.status_code == 200:
                        ctype = resp.headers.get("content-type", "")
                        if "text/event-stream" in ctype:
                            result = await self._read_sse(resp, model)
                            if not result.text.strip():
                                # 내용 없이 끝난 스트림 = 업스트림 이상 → 재시도/모델 폴백
                                last_err = LLMError(f"[{self.name}] 빈 스트림 응답", retryable=True)
                                logger.warning(
                                    "[%s] 빈 스트림 응답 (attempt %d/%d)",
                                    self.name, attempt + 1, self.max_retries + 1,
                                )
                                await self._backoff(attempt)
                                continue
                            return result
                        # 스트림이 아닌 JSON 응답(mock/일부 서버) — 통째로 읽어 파싱
                        body = await resp.aread()
                        return self._read_json(body, model)

                    body = await resp.aread()
                    if resp.status_code in RETRYABLE_STATUS:
                        last_err = LLMError(
                            f"[{self.name}] HTTP {resp.status_code}", status=resp.status_code, retryable=True
                        )
                        retry_after = _parse_retry_after(resp)
                        logger.warning(
                            "[%s] HTTP %d (attempt %d/%d, retry_after=%s)",
                            self.name, resp.status_code, attempt + 1, self.max_retries + 1, retry_after,
                        )
                        await self._backoff(attempt, retry_after)
                        continue

                    # 재시도 불가 (401/404 모델 없음 등) → 즉시 실패시켜 상위에서 모델/백엔드 폴백
                    raise LLMError(
                        f"[{self.name}] HTTP {resp.status_code}: {body.decode(errors='replace')[:300]}",
                        status=resp.status_code,
                        retryable=False,
                    )
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last_err = e
                logger.warning("[%s] %s (attempt %d/%d)", self.name, type(e).__name__, attempt + 1, self.max_retries + 1)
                await self._backoff(attempt)
                continue

        raise LLMError(
            f"[{self.name}] 재시도 {self.max_retries + 1}회 소진: {last_err}",
            status=getattr(last_err, "status", None),
            retryable=True,
        )

    async def chat_stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ):
        """토큰 조각을 순차적으로 yield하는 스트리밍 chat.

        레이트리밋은 지키되 재시도/폴백은 상위(router)가 담당한다 — 스트림 도중
        실패는 되돌리기 어렵기 때문. 첫 청크 전 실패는 LLMError로 올려 상위가 폴백하게 한다.
        """
        payload = {
            "model": model,
            "messages": [m.as_dict() for m in messages],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        await self._throttle()
        try:
            async with self._http.stream("POST", "/chat/completions", json=payload) as resp:
                if resp.status_code != 200:
                    body = await resp.aread()
                    raise LLMError(
                        f"[{self.name}] HTTP {resp.status_code}: {body.decode(errors='replace')[:200]}",
                        status=resp.status_code, retryable=resp.status_code in RETRYABLE_STATUS,
                    )
                ctype = resp.headers.get("content-type", "")
                if "text/event-stream" in ctype:
                    async for line in resp.aiter_lines():
                        line = line.strip()
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        choices = chunk.get("choices") or []
                        if choices:
                            piece = (choices[0].get("delta") or {}).get("content")
                            if piece:
                                yield piece
                else:
                    # 스트림 미지원(mock 등): 통째로 받아 한 번에 yield
                    body = await resp.aread()
                    yield self._read_json(body, model).text
        except (httpx.TimeoutException, httpx.TransportError) as e:
            raise LLMError(f"[{self.name}] 스트림 실패: {e}", retryable=True) from e

    async def _read_sse(self, resp: httpx.Response, model: str) -> LLMResult:
        """OpenAI 호환 SSE 스트림에서 delta.content를 이어붙여 최종 텍스트를 만든다."""
        parts: list[str] = []
        model_name, usage = model, {}
        async for line in resp.aiter_lines():
            line = line.strip()
            if not line or not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue
            model_name = chunk.get("model", model_name)
            if chunk.get("usage"):
                usage = chunk["usage"]
            choices = chunk.get("choices") or []
            if choices:
                piece = (choices[0].get("delta") or {}).get("content")
                if piece:
                    parts.append(piece)
        return LLMResult(text="".join(parts), model=model_name, backend=self.name, usage=usage)

    def _read_json(self, body: bytes, model: str) -> LLMResult:
        """비스트리밍 JSON 응답 파싱 (mock 및 stream 미지원 서버 대비)."""
        data = json.loads(body)
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError(f"[{self.name}] 응답 형식 오류: {data!r}"[:500]) from e
        return LLMResult(
            text=text, model=data.get("model", model), backend=self.name, usage=data.get("usage") or {}
        )

    async def _backoff(self, attempt: int, retry_after: Optional[float] = None) -> None:
        delay = retry_after if retry_after is not None else self.backoff_base_s * (2**attempt)
        delay += random.uniform(0, 0.25 * self.backoff_base_s)
        await asyncio.sleep(delay)

    async def embed(self, texts: list[str], *, model: str) -> list[list[float]]:
        """OpenAI 호환 /embeddings. Ollama·NVIDIA 둘 다 지원한다."""
        if not texts:
            return []
        resp = await self._http.post("/embeddings", json={"model": model, "input": texts})
        if resp.status_code != 200:
            raise LLMError(
                f"[{self.name}] embeddings HTTP {resp.status_code}: {resp.text[:200]}",
                status=resp.status_code,
                retryable=resp.status_code in RETRYABLE_STATUS,
            )
        data = resp.json()
        items = sorted(data.get("data", []), key=lambda d: d.get("index", 0))
        vectors = [d.get("embedding") for d in items]
        if len(vectors) != len(texts) or any(not isinstance(v, list) for v in vectors):
            raise LLMError(f"[{self.name}] embeddings 응답 형식 오류")
        return vectors

    async def list_models(self) -> list[str]:
        resp = await self._http.get("/models")
        resp.raise_for_status()
        data = resp.json()
        return [m["id"] for m in data.get("data", []) if isinstance(m, dict) and "id" in m]

    async def close(self) -> None:
        await self._http.aclose()


def _parse_retry_after(resp: httpx.Response) -> Optional[float]:
    v = resp.headers.get("retry-after")
    if not v:
        return None
    try:
        return max(0.0, float(v))
    except ValueError:
        return None
