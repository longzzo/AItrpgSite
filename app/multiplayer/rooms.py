"""멀티플레이 방 관리 (3단계).

코어 TurnEngine.run_turn()을 그대로 감싼다 — 방은 세션 1개(sessions.room_id=접속코드)
+ 파티(session_players) + 접속 중 WebSocket 목록이다.

- 행동 직렬화: 방마다 asyncio.Lock — 한 번에 한 행동만 (LLM 40 RPM 큐는 클라이언트 계층에 이미 있음)
- 전투 상태 기계: 적대 엔티티에 공격이 발생하면 전투 시작 → 파티 전원 이니셔티브
  (d20+DEX 수정치, 서버 굴림) → 순서 강제·라운드 진행 → 적 전멸 시 종료
- 재접속: client_token으로 파티 슬롯 복구 + 최근 턴 로그·상태 재전송
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import string
from dataclasses import dataclass, field
from typing import Any, Optional

from fastapi import WebSocket

from ..config import GameConfig
from ..db.repo import Repos
from ..engine.turn_loop import TurnEngine, TurnError, build_encounter, new_room_state
from ..rules.engine import RulesEngine

logger = logging.getLogger(__name__)

ROOM_CODE_ALPHABET = string.ascii_uppercase + string.digits


class RoomError(Exception):
    def __init__(self, message: str, *, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class Connection:
    ws: WebSocket
    character_id: int
    player_name: str
    client_token: str


@dataclass
class Room:
    code: str
    session_id: int
    connections: list[Connection] = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    busy_with: Optional[int] = None  # 처리 중인 행동의 character_id


class RoomManager:
    def __init__(self, repos: Repos, engine: TurnEngine, rules: RulesEngine, game_cfg: GameConfig):
        self.repos = repos
        self.engine = engine
        self.rules = rules
        self.cfg = game_cfg
        self.rooms: dict[str, Room] = {}          # code -> Room
        self._by_session: dict[int, Room] = {}    # session_id -> Room

    # --- 방 수명 ---

    def create_room(self, campaign_id: int, host_character_id: int, title: str = "") -> dict[str, Any]:
        campaign = self.repos.campaigns.get(campaign_id)
        if not campaign:
            raise RoomError("캠페인 없음", status=404)
        host = self.repos.characters.get(host_character_id)
        if not host or host["campaign_id"] != campaign_id:
            raise RoomError("해당 캠페인의 캐릭터가 아님", status=404)
        code = self._new_code()
        state = new_room_state(self.rules, party_size=2)
        session_id = self.repos.sessions.create(
            campaign_id, host_character_id, title or f"{campaign['name']} 모험", state, room_id=code
        )
        self._get_or_load_room(code)
        return {"room_code": code, "session_id": session_id, "campaign_id": campaign_id}

    def room_info(self, code: str) -> dict[str, Any]:
        session = self.repos.sessions.get_by_room(code.upper())
        if not session:
            raise RoomError("방 없음", status=404)
        campaign = self.repos.campaigns.get(session["campaign_id"])
        return {
            "room_code": code.upper(),
            "session_id": session["id"],
            "campaign_id": session["campaign_id"],
            "campaign_name": campaign["name"] if campaign else "",
            "title": session["title"],
            "status": session["status"],
            "party": self._party_view(session["id"]),
            "combat": (session["state"] or {}).get("combat", {}),
        }

    def _new_code(self) -> str:
        for _ in range(50):
            code = "".join(secrets.choice(ROOM_CODE_ALPHABET) for _ in range(6))
            if not self.repos.sessions.get_by_room(code):
                return code
        raise RoomError("방 코드 생성 실패")

    def _get_or_load_room(self, code: str) -> Room:
        code = code.upper()
        room = self.rooms.get(code)
        if room is None:
            session = self.repos.sessions.get_by_room(code)
            if not session:
                raise RoomError("방 없음", status=404)
            room = Room(code=code, session_id=session["id"])
            self.rooms[code] = room
            self._by_session[session["id"]] = room
        return room

    # --- 접속/재접속 ---

    async def join(
        self, ws: WebSocket, code: str, player_name: str,
        character_id: int | None = None, client_token: str | None = None,
    ) -> Connection:
        room = self._get_or_load_room(code)
        session = self.repos.sessions.get(room.session_id)

        # 재접속: 토큰으로 기존 슬롯 복구
        if client_token:
            existing = self.repos.party.find_by_token(room.session_id, client_token)
            if existing:
                character_id = existing["character_id"]
                player_name = player_name or existing["player_name"]

        if not character_id:
            raise RoomError("character_id가 필요함 (첫 접속)")
        character = self.repos.characters.get(character_id)
        if not character or character["campaign_id"] != session["campaign_id"]:
            raise RoomError("이 캠페인의 캐릭터가 아님", status=404)

        party = self.repos.party.list(room.session_id)
        already = any(p["character_id"] == character_id for p in party)
        if not already and len(party) >= self.cfg.max_players:
            raise RoomError(f"방이 가득 참 (최대 {self.cfg.max_players}명)")

        token = client_token or secrets.token_hex(16)
        self.repos.party.join(room.session_id, character_id, player_name or character["name"], token)

        # 같은 캐릭터의 이전 연결이 남아 있으면 끊는다 (중복 접속 방지)
        for conn in list(room.connections):
            if conn.character_id == character_id:
                room.connections.remove(conn)

        conn = Connection(ws=ws, character_id=character_id,
                          player_name=player_name or character["name"], client_token=token)
        room.connections.append(conn)

        # 전투 중 새 참가자는 이니셔티브 순서 끝에 붙는다
        state = session["state"] or {}
        combat = state.get("combat") or {}
        if combat.get("active") and all(o["character_id"] != character_id for o in combat.get("order", [])):
            combat["order"].append(self._roll_initiative_for(character))
            self.repos.sessions.update_state(room.session_id, state)

        await self._send(conn, {
            "type": "joined",
            "you": {"character_id": character_id, "player_name": conn.player_name, "client_token": token},
            "room_code": room.code,
            "session_id": room.session_id,
            "scene": state.get("scene", ""),
            "entities": state.get("entities", []),
            "combat": state.get("combat", {}),
            "party": self._party_view(room.session_id),
            "recent": self._recent_log(room.session_id),
            "images": [self._image_view(i) for i in self.repos.images.recent(room.session_id, 6)],
            "busy_with": room.busy_with,
        })
        await self.broadcast(room, {"type": "party_update", "party": self._party_view(room.session_id)}, exclude=conn)
        logger.info("방 %s: %s(캐릭터 %d) 접속 (%d명 온라인)", room.code, conn.player_name, character_id, len(room.connections))
        return conn

    async def leave(self, ws: WebSocket) -> None:
        for room in self.rooms.values():
            for conn in list(room.connections):
                if conn.ws is ws:
                    room.connections.remove(conn)
                    await self.broadcast(room, {"type": "party_update", "party": self._party_view(room.session_id)})
                    logger.info("방 %s: %s 접속 해제", room.code, conn.player_name)
                    return

    # --- 행동 처리 (코어 턴 루프 랩핑) ---

    async def handle_action(self, conn: Connection, room: Room, player_input: str) -> None:
        session = self.repos.sessions.get(room.session_id)
        state = session["state"] or {}
        combat = state.get("combat") or {}

        # 전투 중이면 이니셔티브 순서 강제
        if combat.get("active"):
            current = self._current_actor(combat)
            if current is not None and current != conn.character_id:
                cur_name = next(
                    (o["name"] for o in combat["order"] if o["character_id"] == current), "?"
                )
                raise RoomError(f"지금은 {cur_name}의 차례다 (이니셔티브 순서)")

        if room.lock.locked():
            raise RoomError("다른 행동을 처리 중이다 — 잠시 후 다시 시도")

        async with room.lock:
            room.busy_with = conn.character_id
            await self.broadcast(room, {
                "type": "turn_started", "character_id": conn.character_id,
                "player_name": conn.player_name, "input": player_input,
            })

            async def progress(stage: str) -> None:
                await self.broadcast(room, {"type": "turn_progress", "stage": stage})

            async def on_token(piece: str) -> None:
                # 서사 토큰을 도착하는 대로 방 전원에게 흘려보낸다 (스트리밍)
                await self.broadcast(room, {
                    "type": "narration_token", "character_id": conn.character_id, "text": piece,
                })

            try:
                result = await self.engine.run_turn(
                    room.session_id, player_input,
                    character_id=conn.character_id, progress=progress, on_token=on_token,
                )
            except TurnError as e:
                raise RoomError(str(e))
            finally:
                room.busy_with = None

            # 전투 상태 기계 갱신 (이니셔티브/라운드/종료)
            combat_changed = self._update_combat(room, result.model_dump())
            payload = {
                "type": "turn_result",
                **result.model_dump(),
                "party": self._party_view(room.session_id),
            }
            session = self.repos.sessions.get(room.session_id)
            payload["entities"] = (session["state"] or {}).get("entities", [])
            payload["combat"] = (session["state"] or {}).get("combat", {})
            await self.broadcast(room, payload)
            if combat_changed:
                await self.broadcast(room, {
                    "type": "combat_state", "combat": payload["combat"],
                })

    async def handle_chat(self, conn: Connection, room: Room, text: str) -> None:
        """OOC(잡담) 채팅 — 방 전원에게 전달. 게임 상태와 무관."""
        text = (text or "").strip()[:500]
        if not text:
            return
        await self.broadcast(room, {
            "type": "chat", "player_name": conn.player_name,
            "character_id": conn.character_id, "text": text,
        })

    def spawn_encounter(self, code: str, cr: float, count: int, scene: str = "") -> dict[str, Any]:
        """CR 표 기반으로 적을 생성해 방 장면에 추가 (GM 도구). 방송은 호출부에서."""
        room = self._get_or_load_room(code)
        session = self.repos.sessions.get(room.session_id)
        state = session["state"] or {}
        enemies = build_encounter(self.rules, cr, count)
        state.setdefault("entities", [])
        state["entities"].extend(enemies)
        if scene:
            state["scene"] = scene
        self.repos.sessions.update_state(room.session_id, state)
        return {"entities": enemies, "state_entities": state["entities"]}

    async def broadcast_encounter(self, code: str, spawned: dict) -> None:
        room = self._get_or_load_room(code)
        session = self.repos.sessions.get(room.session_id)
        await self.broadcast(room, {
            "type": "encounter",
            "new": spawned["entities"],
            "entities": spawned["state_entities"],
            "scene": (session["state"] or {}).get("scene", ""),
        })

    async def handle_rollback(self, conn: Connection, room: Room) -> None:
        """마지막 턴을 취소(되돌리기). 방장 성격상 누구나 가능하되 처리 중이면 거부."""
        if room.lock.locked():
            raise RoomError("행동 처리 중에는 되돌릴 수 없다")
        async with room.lock:
            undone = self.engine.rollback_last_turn(room.session_id)
        if not undone:
            raise RoomError("되돌릴 턴이 없다")
        session = self.repos.sessions.get(room.session_id)
        state = session["state"] or {}
        # 전투 상태도 스냅샷과 함께 복원됨 → 방에 알림
        await self.broadcast(room, {
            "type": "rolled_back",
            "turn_no": undone["turn_no"],
            "by": conn.player_name,
            "party": self._party_view(room.session_id),
            "entities": state.get("entities", []),
            "combat": state.get("combat", {}),
            "recent": self._recent_log(room.session_id),
        })

    # --- 전투 상태 기계 ---

    def _update_combat(self, room: Room, result: dict) -> bool:
        """턴 결과를 보고 전투 시작/진행/종료를 판정. 상태가 바뀌면 True."""
        session = self.repos.sessions.get(room.session_id)
        state = session["state"] or {}
        combat = state.setdefault("combat", {"active": False, "round": 0, "order": [], "turn_idx": 0})
        hostiles_alive = any(
            e.get("hostile") and e.get("alive", True) for e in state.get("entities", [])
        )
        changed = False

        was_attack = result.get("mechanics", {}).get("type") == "attack"
        if not combat["active"] and was_attack and hostiles_alive:
            # 전투 시작: 파티 전원 이니셔티브 (서버 주사위)
            order = []
            for p in self.repos.party.list(room.session_id):
                ch = self.repos.characters.get(p["character_id"])
                if ch and ch["alive"]:
                    order.append(self._roll_initiative_for(ch))
            if not order:
                host = self.repos.characters.get(session["character_id"])
                if host:
                    order.append(self._roll_initiative_for(host))
            order.sort(key=lambda o: o["initiative"], reverse=True)
            combat.update(active=True, round=1, order=order, turn_idx=0)
            changed = True
            logger.info("방 %s: 전투 시작 — 이니셔티브 %s", room.code, [(o['name'], o['initiative']) for o in order])

        if combat["active"]:
            if not hostiles_alive:
                combat.update(active=False, round=0, order=[], turn_idx=0)
                changed = True
                logger.info("방 %s: 전투 종료 (적 전멸)", room.code)
            else:
                # 행동한 캐릭터가 현재 차례였다면 다음으로
                current = self._current_actor(combat)
                if current == result.get("character", {}).get("id"):
                    self._advance_turn(combat)
                    changed = True

        self.repos.sessions.update_state(room.session_id, state)
        return changed

    def _roll_initiative_for(self, character: dict) -> dict:
        dex_mod = self.rules.ability_modifier(character["abilities"].get("DEX", 10))
        roll = self.engine.dice.d20_check(modifier=dex_mod)
        return {
            "character_id": character["id"], "name": character["name"],
            "initiative": roll.total, "d20": roll.d20, "dex_mod": dex_mod,
        }

    def _current_actor(self, combat: dict) -> Optional[int]:
        order = combat.get("order", [])
        if not order:
            return None
        idx = combat.get("turn_idx", 0) % len(order)
        return order[idx]["character_id"]

    def _advance_turn(self, combat: dict) -> None:
        order = combat.get("order", [])
        if not order:
            return
        for _ in range(len(order)):
            combat["turn_idx"] = combat.get("turn_idx", 0) + 1
            if combat["turn_idx"] >= len(order):
                combat["turn_idx"] = 0
                combat["round"] = combat.get("round", 1) + 1
            # 죽은 파티원은 건너뛴다
            actor = self.repos.characters.get(order[combat["turn_idx"]]["character_id"])
            if actor and actor["alive"]:
                return

    # --- 브로드캐스트/뷰 ---

    async def broadcast(self, room: Room, message: dict, exclude: Connection | None = None) -> None:
        dead: list[Connection] = []
        for conn in room.connections:
            if exclude is not None and conn is exclude:
                continue
            try:
                await conn.ws.send_json(message)
            except Exception:
                dead.append(conn)
        for conn in dead:
            if conn in room.connections:
                room.connections.remove(conn)

    async def broadcast_to_session(self, session_id: int, message: dict) -> None:
        """세션 ID 기반 브로드캐스트 — 이미지 파이프라인 등 외부 모듈용."""
        room = self._by_session.get(session_id)
        if room:
            await self.broadcast(room, message)

    async def _send(self, conn: Connection, message: dict) -> None:
        await conn.ws.send_json(message)

    def _party_view(self, session_id: int) -> list[dict]:
        room = self._by_session.get(session_id)
        online_ids = {c.character_id for c in room.connections} if room else set()
        out = []
        for p in self.repos.party.list(session_id):
            ch = self.repos.characters.get(p["character_id"])
            if not ch:
                continue
            out.append({
                "character_id": ch["id"], "name": ch["name"], "class_name": ch["class_name"],
                "level": ch["level"], "hp": ch["hp"], "max_hp": ch["max_hp"], "ac": ch["ac"],
                "alive": ch["alive"], "abilities": ch["abilities"],
                "inventory": ch["inventory"], "conditions": ch["conditions"],
                "player_name": p["player_name"], "online": ch["id"] in online_ids,
            })
        return out

    def _recent_log(self, session_id: int) -> list[dict]:
        turns = self.repos.turns.recent(session_id, self.cfg.recover_turns)
        return [
            {
                "turn_no": t["turn_no"], "player_input": t["player_input"],
                "narration": t["narration"], "mechanics": t["mechanics"],
            }
            for t in turns
        ]

    @staticmethod
    def _image_view(img: dict) -> dict:
        return {
            "turn_no": img["turn_no"], "trigger": img["trigger"], "status": img["status"],
            "prompt": img["prompt"],
            "url": f"/images/{img['path']}" if img.get("path") else None,
        }
