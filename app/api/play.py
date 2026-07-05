"""플레이(멀티) HTTP+WebSocket 인터페이스: /v1/rooms/*, /ws/rooms/{code}"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from ..multiplayer.rooms import RoomError, RoomManager

logger = logging.getLogger(__name__)

router = APIRouter(tags=["play"])


def _mgr(request_or_ws) -> RoomManager:
    return request_or_ws.app.state.rooms


class RoomIn(BaseModel):
    campaign_id: int
    character_id: int          # 방장 캐릭터
    title: str = Field("", max_length=200)


@router.post("/v1/rooms", status_code=201)
async def create_room(body: RoomIn, request: Request):
    try:
        return _mgr(request).create_room(body.campaign_id, body.character_id, body.title)
    except RoomError as e:
        raise HTTPException(e.status, str(e))


@router.get("/v1/rooms/{code}")
async def room_info(code: str, request: Request):
    try:
        return _mgr(request).room_info(code)
    except RoomError as e:
        raise HTTPException(e.status, str(e))


@router.get("/v1/campaigns/{campaign_id}/characters")
async def campaign_characters(campaign_id: int, request: Request):
    repos = request.app.state.repos
    if not repos.campaigns.get(campaign_id):
        raise HTTPException(404, "캠페인 없음")
    return repos.characters.list_for_campaign(campaign_id)


@router.get("/v1/sessions/{session_id}/images")
async def session_images(session_id: int, request: Request, limit: int = 10):
    repos = request.app.state.repos
    if not repos.sessions.get(session_id):
        raise HTTPException(404, "세션 없음")
    return [RoomManager._image_view(i) for i in repos.images.recent(session_id, max(1, min(limit, 50)))]


class EncounterIn(BaseModel):
    cr: float = Field(0.25, ge=0, le=30)
    count: int = Field(1, ge=1, le=8)
    scene: str = Field("", max_length=1000)


@router.post("/v1/rooms/{code}/encounter")
async def spawn_encounter(code: str, body: EncounterIn, request: Request):
    """GM 도구: CR 표 기반으로 적을 생성해 방에 추가하고 전원에게 방송."""
    mgr = _mgr(request)
    try:
        spawned = mgr.spawn_encounter(code, body.cr, body.count, body.scene)
        await mgr.broadcast_encounter(code, spawned)
    except RoomError as e:
        raise HTTPException(e.status, str(e))
    return {"added": len(spawned["entities"]), "entities": spawned["entities"]}


@router.delete("/v1/characters/{character_id}")
async def delete_character(character_id: int, request: Request):
    repos = request.app.state.repos
    ch = repos.characters.get(character_id)
    if not ch:
        raise HTTPException(404, "캐릭터 없음")
    # 소유자 검증 (로그인 켜져 있으면 본인 것만 삭제)
    user = getattr(request.state, "user", None)
    if user and ch.get("owner_user_id") and ch["owner_user_id"] != user["id"]:
        raise HTTPException(403, "내 캐릭터만 삭제할 수 있습니다")
    if repos.characters.in_use(character_id):
        raise HTTPException(409, "이미 방/세션에 참가 중인 캐릭터는 삭제할 수 없습니다")
    repos.characters.delete(character_id)
    return {"deleted": character_id}


@router.websocket("/ws/rooms/{code}")
async def room_ws(ws: WebSocket, code: str):
    """멀티플레이 소켓.

    클라→서버: {"type":"join", player_name, character_id?, client_token?}
              {"type":"action", "input": str} / {"type":"ping"}
    서버→클라: joined / party_update / turn_started / turn_progress / turn_result
              / combat_state / image_status / error / pong
    """
    manager: RoomManager = ws.app.state.rooms
    # 인증 켜져 있으면 쿠키 세션 확인 후에만 accept
    auth_svc = getattr(ws.app.state, "auth", None)
    ws_user = None
    if auth_svc is not None:
        token = ws.cookies.get(ws.app.state.cfg.auth.cookie_name)
        ws_user = auth_svc.user_for_token(token)
        if not ws_user:
            await ws.close(code=4401)  # 로그인 필요
            return
    await ws.accept()
    conn = None
    room = None
    try:
        while True:
            msg = await ws.receive_json()
            mtype = msg.get("type")

            if mtype == "join":
                try:
                    # 로그인된 경우 표시 이름은 계정 이름으로 고정 (사칭 방지)
                    pname = ws_user["display_name"] if ws_user else str(msg.get("player_name", "")).strip()[:50]
                    conn = await manager.join(
                        ws, code,
                        player_name=pname,
                        character_id=msg.get("character_id"),
                        client_token=msg.get("client_token"),
                    )
                    room = manager._get_or_load_room(code)
                except RoomError as e:
                    await ws.send_json({"type": "error", "message": str(e)})
                continue

            if mtype == "ping":
                await ws.send_json({"type": "pong"})
                continue

            if mtype in ("action", "chat", "rollback"):
                if conn is None or room is None:
                    await ws.send_json({"type": "error", "message": "먼저 join 하세요"})
                    continue
                try:
                    if mtype == "action":
                        await manager.handle_action(conn, room, str(msg.get("input", "")))
                    elif mtype == "chat":
                        await manager.handle_chat(conn, room, str(msg.get("text", "")))
                    else:
                        await manager.handle_rollback(conn, room)
                except RoomError as e:
                    await ws.send_json({"type": "error", "message": str(e)})
                except Exception as e:  # 하나의 실패가 소켓을 죽이면 안 된다
                    logger.exception("메시지 처리 중 예기치 못한 오류")
                    await ws.send_json({"type": "error", "message": f"서버 오류: {e}"})
                continue

            await ws.send_json({"type": "error", "message": f"알 수 없는 메시지 타입: {mtype}"})
    except WebSocketDisconnect:
        pass
    finally:
        await manager.leave(ws)
