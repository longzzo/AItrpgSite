"""이미지(SDXL) 훅 (3단계에서 구현 완료).

부착 지점: TurnEngine.run_turn()이 서사 확정 직후 on_narration()을 호출한다.
실제 구현은 app/imagegen/service.py 의 ImageService — lifespan에서 set_service()로 주입.
서비스가 없으면(테스트 등) no-op — 코어 동작에 영향 없음.
"""

from __future__ import annotations

from typing import Optional

from ..imagegen.service import ImageService

_service: Optional[ImageService] = None


def set_service(service: Optional[ImageService]) -> None:
    global _service
    _service = service


def get_service() -> Optional[ImageService]:
    return _service


async def extract_image_prompt(narration: str) -> Optional[str]:
    """서사에서 삽화 프롬프트만 추출 (생성 없이)."""
    if _service is None:
        return None
    return await _service._extract_prompt(narration, "scene")


async def on_narration(
    session_id: int, turn_no: int, narration: str,
    mechanics: dict | None = None, state: dict | None = None,
) -> None:
    """서사 확정 시 호출 — 트리거 판정 후 비동기 이미지 파이프라인 시작."""
    if _service is None:
        return
    await _service.on_narration(session_id, turn_no, narration, mechanics=mechanics, state=state)
