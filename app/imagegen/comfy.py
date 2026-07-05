"""ComfyUI API 클라이언트 (SDXL text-to-image).

ComfyUI는 로컬(기본 http://127.0.0.1:8188)에서 돌아간다.
프로토콜: POST /prompt (워크플로 JSON) → GET /history/{prompt_id} 폴링
        → GET /view?filename=... 로 PNG 다운로드.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Optional

import httpx

logger = logging.getLogger(__name__)


def sdxl_workflow(
    prompt: str, negative: str, checkpoint: str,
    width: int, height: int, steps: int, cfg_scale: float, seed: int,
) -> dict[str, Any]:
    """기본 SDXL 워크플로 그래프. SaveImage 노드 id는 '9'."""
    return {
        "3": {"class_type": "KSampler", "inputs": {
            "seed": seed, "steps": steps, "cfg": cfg_scale,
            "sampler_name": "euler", "scheduler": "normal", "denoise": 1.0,
            "model": ["4", 0], "positive": ["6", 0], "negative": ["7", 0], "latent_image": ["5", 0],
        }},
        "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": checkpoint}},
        "5": {"class_type": "EmptyLatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["4", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["4", 1]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
        "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "trpg", "images": ["8", 0]}},
    }


class ComfyClient:
    def __init__(
        self, base_url: str, *, timeout_s: float = 300,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self._http = httpx.AsyncClient(base_url=self.base_url, timeout=30, transport=transport)

    async def is_up(self) -> bool:
        try:
            resp = await self._http.get("/system_stats")
            return resp.status_code == 200
        except httpx.HTTPError:
            return False

    async def generate(self, workflow: dict[str, Any]) -> bytes:
        """워크플로 제출 → 완료 폴링 → 첫 이미지 PNG bytes 반환. 실패 시 RuntimeError."""
        resp = await self._http.post("/prompt", json={"prompt": workflow, "client_id": uuid.uuid4().hex})
        if resp.status_code != 200:
            raise RuntimeError(f"ComfyUI /prompt 실패 HTTP {resp.status_code}: {resp.text[:200]}")
        prompt_id = resp.json().get("prompt_id")
        if not prompt_id:
            raise RuntimeError(f"ComfyUI 응답에 prompt_id 없음: {resp.text[:200]}")

        deadline = asyncio.get_event_loop().time() + self.timeout_s
        while asyncio.get_event_loop().time() < deadline:
            hist_resp = await self._http.get(f"/history/{prompt_id}")
            if hist_resp.status_code == 200:
                hist = hist_resp.json().get(prompt_id)
                if hist:
                    status = hist.get("status", {})
                    if status.get("status_str") == "error":
                        raise RuntimeError("ComfyUI 워크플로 실행 오류 (체크포인트 이름 확인)")
                    image_ref = self._first_image(hist)
                    if image_ref:
                        return await self._download(image_ref)
            await asyncio.sleep(1.5)
        raise RuntimeError(f"ComfyUI 생성 타임아웃 ({self.timeout_s}초)")

    @staticmethod
    def _first_image(hist: dict) -> Optional[dict]:
        for node_output in (hist.get("outputs") or {}).values():
            images = node_output.get("images") or []
            if images:
                return images[0]
        return None

    async def _download(self, image_ref: dict) -> bytes:
        resp = await self._http.get("/view", params={
            "filename": image_ref["filename"],
            "subfolder": image_ref.get("subfolder", ""),
            "type": image_ref.get("type", "output"),
        })
        if resp.status_code != 200:
            raise RuntimeError(f"ComfyUI /view 실패 HTTP {resp.status_code}")
        return resp.content

    async def close(self) -> None:
        await self._http.aclose()
