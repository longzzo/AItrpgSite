"""웹/멀티플레이 훅 (3단계에서 구현 완료 — app/multiplayer/rooms.py).

RoomManager가 API 계층(app/api/play.py의 WebSocket)에서 TurnEngine.run_turn()을
직접 감싸고 브로드캐스트까지 처리하므로, 이 훅의 broadcast_turn_result는
중복 방송을 피하기 위해 no-op으로 유지한다. (단일 플레이 REST 턴에는 방이 없다.)
"""

from __future__ import annotations

from typing import Any


async def broadcast_turn_result(session_id: int, turn_result: dict[str, Any]) -> None:
    """(하위호환 no-op) 방 브로드캐스트는 RoomManager.handle_action이 담당한다."""
    return None
