"""이미지 서비스: 트리거 판정 → 프롬프트 추출(로컬 유틸 LLM) → ComfyUI 생성 → 브로드캐스트.

무거운 DM 서사(클라우드)와 병렬로 돌도록 파이프라인은 asyncio.create_task로 띄운다.
ComfyUI가 없으면 프롬프트 추출까지만 하고 status='unavailable'로 남긴다
(나중에 ComfyUI를 켜면 그대로 이어 쓸 수 있게 프롬프트는 저장).
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
from typing import Any, Awaitable, Callable, Optional

from ..config import ImagegenConfig
from ..db.repo import Repos
from ..llm.router import LLMRouter
from ..llm.types import ChatMessage, strip_thinking
from .comfy import ComfyClient, sdxl_workflow

logger = logging.getLogger(__name__)

BroadcastFn = Callable[[int, dict], Awaitable[None]]


def image_prompt_messages(narration: str, trigger: str, style_suffix: str) -> list[ChatMessage]:
    system = (
        "TASK: image_prompt\n"
        "You convert Korean TRPG narration into ONE concise English SDXL prompt.\n"
        "Rules: comma-separated visual keywords only (subject, setting, mood, lighting). "
        "No names of game mechanics, no numbers, no Korean, under 60 words. "
        "Output the prompt text ONLY — no quotes, no explanations."
    )
    user = f"[trigger] {trigger}\n[narration]\n{narration[:1500]}\n[style] {style_suffix}"
    return [ChatMessage("system", system), ChatMessage("user", user)]


class ImageService:
    def __init__(
        self,
        repos: Repos,
        router: LLMRouter,
        cfg: ImagegenConfig,
        broadcast: Optional[BroadcastFn] = None,
        comfy: Optional[ComfyClient] = None,
    ):
        self.repos = repos
        self.router = router
        self.cfg = cfg
        self.broadcast = broadcast
        self.comfy = comfy or ComfyClient(cfg.comfyui_url, timeout_s=cfg.timeout_s)
        self._tasks: set[asyncio.Task] = set()

    def set_broadcast(self, fn: BroadcastFn) -> None:
        self.broadcast = fn

    # --- 훅 진입점 (turn_loop가 서사 확정 직후 호출) ---

    async def on_narration(
        self, session_id: int, turn_no: int, narration: str,
        mechanics: dict | None = None, state: dict | None = None,
    ) -> None:
        if not self.cfg.enabled or not narration:
            return
        trigger = self._decide_trigger(session_id, turn_no, mechanics or {})
        if not trigger:
            return
        image_id = self.repos.images.create(session_id, turn_no, trigger)
        task = asyncio.create_task(self._pipeline(image_id, session_id, turn_no, narration, trigger))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def wait_idle(self) -> None:
        """진행 중인 파이프라인 완료 대기 (테스트/종료용)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    # --- 트리거 규칙 (LLM 없이 결정적) ---

    def _decide_trigger(self, session_id: int, turn_no: int, mechanics: dict) -> Optional[str]:
        mtype = mechanics.get("type", "")
        summary = mechanics.get("summary", "")
        if mtype == "blocked":
            return None
        if turn_no == 1:
            return "scene"                       # 씬 도입
        if "처치" in summary:
            return "kill"                        # 적 처치 (서버 생성 요약 문자열 기준)
        recent = self.repos.images.recent(session_id, 1)
        last_turn = recent[-1]["turn_no"] if recent else -999
        gap_ok = (turn_no - last_turn) >= self.cfg.min_gap_turns
        if mtype == "attack" and gap_ok:
            return "combat"                      # 전투 장면 (간격 준수)
        if self.cfg.every_n_turns and turn_no % self.cfg.every_n_turns == 0 and gap_ok:
            return "interval"                    # 주기 삽화
        return None

    # --- 파이프라인 ---

    async def _pipeline(self, image_id: int, session_id: int, turn_no: int, narration: str, trigger: str) -> None:
        try:
            prompt = await self._extract_prompt(narration, trigger)
            self.repos.images.update(image_id, prompt=prompt)

            if not await self.comfy.is_up():
                self.repos.images.update(image_id, status="unavailable")
                await self._notify(session_id, image_id)
                logger.info("이미지 %d: ComfyUI 미가동 — 프롬프트만 저장", image_id)
                return

            self.repos.images.update(image_id, status="generating")
            await self._notify(session_id, image_id)

            workflow = sdxl_workflow(
                prompt=prompt, negative=self.cfg.negative_prompt, checkpoint=self.cfg.checkpoint,
                width=self.cfg.width, height=self.cfg.height, steps=self.cfg.steps,
                cfg_scale=self.cfg.cfg_scale, seed=random.randint(0, 2**31 - 1),
            )
            png = await self.comfy.generate(workflow)

            out_dir = self.cfg.resolved_output_dir()
            out_dir.mkdir(parents=True, exist_ok=True)
            filename = f"s{session_id}_t{turn_no}_{image_id}.png"
            (out_dir / filename).write_bytes(png)
            self.repos.images.update(image_id, status="done", path=filename)
            logger.info("이미지 %d 생성 완료: %s", image_id, filename)
        except Exception as e:
            logger.warning("이미지 %d 파이프라인 실패: %s", image_id, e)
            self.repos.images.update(image_id, status="failed")
        await self._notify(session_id, image_id)

    async def _extract_prompt(self, narration: str, trigger: str) -> str:
        """서사 → SDXL 영어 프롬프트 (로컬 유틸 모델). 실패 시 규칙 기반 폴백."""
        try:
            result = await self.router.chat(
                "util",
                image_prompt_messages(narration, trigger, self.cfg.style_suffix),
                temperature=0.4,
                max_tokens=200,
            )
            prompt = strip_thinking(result.text).strip().strip('"')
            prompt = re.sub(r"\s+", " ", prompt)
            if prompt and len(prompt) < 500:
                if self.cfg.style_suffix and self.cfg.style_suffix not in prompt:
                    prompt = f"{prompt}, {self.cfg.style_suffix}"
                return prompt
        except Exception as e:
            logger.warning("이미지 프롬프트 추출 실패 → 폴백: %s", e)
        return f"fantasy TRPG scene, {trigger}, {self.cfg.style_suffix}"

    async def _notify(self, session_id: int, image_id: int) -> None:
        if not self.broadcast:
            return
        img = self.repos.images.get(image_id)
        if not img:
            return
        try:
            await self.broadcast(session_id, {
                "type": "image_status",
                "image": {
                    "turn_no": img["turn_no"], "trigger": img["trigger"], "status": img["status"],
                    "prompt": img["prompt"],
                    "url": f"/images/{img['path']}" if img.get("path") else None,
                },
            })
        except Exception as e:
            logger.warning("이미지 브로드캐스트 실패: %s", e)

    async def close(self) -> None:
        await self.comfy.close()
