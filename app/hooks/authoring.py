"""저작 모드 훅 (2단계에서 구현 완료).

실제 구현은 app/authoring/service.py 의 AuthoringService.
HTTP 인터페이스는 app/api/authoring.py (POST /v1/authoring/...).
이 모듈은 1단계 훅 시그니처의 하위호환 진입점만 유지한다.
"""

from __future__ import annotations

from typing import Any, Optional

from ..authoring.service import AuthoringService

_service: Optional[AuthoringService] = None


def set_service(service: Optional[AuthoringService]) -> None:
    global _service
    _service = service


def get_service() -> Optional[AuthoringService]:
    return _service


async def generate_world_doc(campaign_id: int, doc_type: str, brief: str) -> dict[str, Any]:
    """(하위호환) 세계관 문서 생성 — 저작 세션을 만들어 첫 제안을 받는다."""
    if _service is None:
        raise RuntimeError("AuthoringService 미초기화 — 서버 lifespan에서 주입된다")
    return await _service.create_session("world", brief)


async def generate_ruleset_patch(campaign_id: int, brief: str) -> str:
    """(하위호환) 룰셋 수정 초안 — 저작 세션을 만들어 첫 제안의 룰셋 전문을 반환."""
    if _service is None:
        raise RuntimeError("AuthoringService 미초기화 — 서버 lifespan에서 주입된다")
    result = await _service.create_session("rules", brief)
    return result["draft"].get("ruleset_md", "")
