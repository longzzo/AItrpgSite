"""테이블별 저장소. dict 기반의 얇은 CRUD — ORM 없이 명시적으로 유지한다."""

from __future__ import annotations

import json
from typing import Any, Optional

from .database import Database, loads, utcnow


class CampaignRepo:
    def __init__(self, db: Database):
        self.db = db

    def create(self, name: str, description: str = "", settings: dict | None = None) -> int:
        now = utcnow()
        cur = self.db.execute(
            "INSERT INTO campaigns (name, description, settings_json, created_at, updated_at) VALUES (?,?,?,?,?)",
            (name, description, json.dumps(settings or {}, ensure_ascii=False), now, now),
        )
        return int(cur.lastrowid)

    def get(self, campaign_id: int) -> Optional[dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM campaigns WHERE id=?", (campaign_id,))
        if row:
            row["settings"] = loads(row.pop("settings_json"), {})
        return row

    def list(self) -> list[dict[str, Any]]:
        return self.db.query_all("SELECT id, name, description, created_at FROM campaigns ORDER BY id")


class CharacterRepo:
    def __init__(self, db: Database):
        self.db = db

    def create(
        self,
        campaign_id: int,
        name: str,
        class_name: str,
        abilities: dict[str, int],
        hp: int,
        max_hp: int,
        ac: int,
        inventory: list[dict] | None = None,
        owner_user_id: int | None = None,
        race: str = "human",
    ) -> int:
        now = utcnow()
        cur = self.db.execute(
            """INSERT INTO characters
               (campaign_id, name, class_name, race, abilities_json, hp, max_hp, ac, inventory_json,
                owner_user_id, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                campaign_id, name, class_name, race,
                json.dumps(abilities), hp, max_hp, ac,
                json.dumps(inventory or [], ensure_ascii=False), owner_user_id, now, now,
            ),
        )
        return int(cur.lastrowid)

    def delete(self, character_id: int) -> None:
        # 파티/세션에 묶여 있지 않은 캐릭터만 삭제 (참조 무결성)
        self.db.execute("DELETE FROM characters WHERE id=?", (character_id,))

    def in_use(self, character_id: int) -> bool:
        row = self.db.query_one(
            "SELECT 1 FROM session_players WHERE character_id=? LIMIT 1", (character_id,)
        )
        return row is not None

    def restore(self, character_id: int, snap: dict) -> None:
        """스냅샷(턴 이전 상태)으로 캐릭터를 되돌린다 (턴 롤백용)."""
        self.update_state(
            character_id,
            hp=snap.get("hp"), xp=snap.get("xp"), level=snap.get("level"),
            max_hp=snap.get("max_hp"), alive=snap.get("alive"),
            inventory=snap.get("inventory"), conditions=snap.get("conditions"),
        )

    def get(self, character_id: int) -> Optional[dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM characters WHERE id=?", (character_id,))
        return self._hydrate(row)

    def list_for_campaign(self, campaign_id: int) -> list[dict[str, Any]]:
        rows = self.db.query_all(
            "SELECT * FROM characters WHERE campaign_id=? ORDER BY id", (campaign_id,)
        )
        return [self._hydrate(r) for r in rows]

    def _hydrate(self, row: Optional[dict]) -> Optional[dict[str, Any]]:
        if not row:
            return None
        row["abilities"] = loads(row.pop("abilities_json"), {})
        row["inventory"] = loads(row.pop("inventory_json"), [])
        row["conditions"] = loads(row.pop("conditions_json"), [])
        row["alive"] = bool(row["alive"])
        row.setdefault("race", "human")
        return row

    def update_state(
        self,
        character_id: int,
        *,
        hp: int | None = None,
        xp: int | None = None,
        level: int | None = None,
        max_hp: int | None = None,
        alive: bool | None = None,
        inventory: list | None = None,
        conditions: list | None = None,
    ) -> None:
        sets, params = ["updated_at=?"], [utcnow()]
        for col, val in [("hp", hp), ("xp", xp), ("level", level), ("max_hp", max_hp)]:
            if val is not None:
                sets.append(f"{col}=?")
                params.append(val)
        if alive is not None:
            sets.append("alive=?")
            params.append(1 if alive else 0)
        if inventory is not None:
            sets.append("inventory_json=?")
            params.append(json.dumps(inventory, ensure_ascii=False))
        if conditions is not None:
            sets.append("conditions_json=?")
            params.append(json.dumps(conditions, ensure_ascii=False))
        params.append(character_id)
        self.db.execute(f"UPDATE characters SET {', '.join(sets)} WHERE id=?", tuple(params))


class SessionRepo:
    def __init__(self, db: Database):
        self.db = db

    def create(
        self, campaign_id: int, character_id: int, title: str, state: dict,
        room_id: str | None = None,
    ) -> int:
        now = utcnow()
        cur = self.db.execute(
            "INSERT INTO sessions (campaign_id, character_id, title, state_json, room_id, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (campaign_id, character_id, title, json.dumps(state, ensure_ascii=False), room_id, now, now),
        )
        return int(cur.lastrowid)

    def get(self, session_id: int) -> Optional[dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM sessions WHERE id=?", (session_id,))
        if row:
            row["state"] = loads(row.pop("state_json"), {})
        return row

    def get_by_room(self, room_id: str) -> Optional[dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM sessions WHERE room_id=?", (room_id,))
        if row:
            row["state"] = loads(row.pop("state_json"), {})
        return row

    def update_state(self, session_id: int, state: dict, status: str | None = None) -> None:
        if status:
            self.db.execute(
                "UPDATE sessions SET state_json=?, status=?, updated_at=? WHERE id=?",
                (json.dumps(state, ensure_ascii=False), status, utcnow(), session_id),
            )
        else:
            self.db.execute(
                "UPDATE sessions SET state_json=?, updated_at=? WHERE id=?",
                (json.dumps(state, ensure_ascii=False), utcnow(), session_id),
            )


class TurnLogRepo:
    def __init__(self, db: Database):
        self.db = db

    def append(
        self,
        session_id: int,
        turn_no: int,
        player_input: str,
        intent: dict,
        mechanics: dict,
        narration: str,
        state_delta: dict,
        snapshot: dict | None = None,
    ) -> int:
        cur = self.db.execute(
            """INSERT INTO turn_log
               (session_id, turn_no, player_input, intent_json, mechanics_json, narration, state_delta_json, snapshot_json, created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                session_id, turn_no, player_input,
                json.dumps(intent, ensure_ascii=False),
                json.dumps(mechanics, ensure_ascii=False),
                narration,
                json.dumps(state_delta, ensure_ascii=False),
                json.dumps(snapshot or {}, ensure_ascii=False),
                utcnow(),
            ),
        )
        return int(cur.lastrowid)

    def last(self, session_id: int) -> Optional[dict[str, Any]]:
        row = self.db.query_one(
            "SELECT * FROM turn_log WHERE session_id=? ORDER BY turn_no DESC LIMIT 1", (session_id,)
        )
        if row:
            row["snapshot"] = loads(row.pop("snapshot_json"), {})
            row["mechanics"] = loads(row.pop("mechanics_json"), {})
        return row

    def delete(self, turn_log_id: int) -> None:
        self.db.execute("DELETE FROM turn_log WHERE id=?", (turn_log_id,))

    def recent(self, session_id: int, limit: int) -> list[dict[str, Any]]:
        rows = self.db.query_all(
            "SELECT * FROM turn_log WHERE session_id=? ORDER BY turn_no DESC LIMIT ?",
            (session_id, limit),
        )
        rows.reverse()
        for r in rows:
            r["intent"] = loads(r.pop("intent_json"), {})
            r["mechanics"] = loads(r.pop("mechanics_json"), {})
            r["state_delta"] = loads(r.pop("state_delta_json"), {})
        return rows

    def next_turn_no(self, session_id: int) -> int:
        row = self.db.query_one(
            "SELECT COALESCE(MAX(turn_no), 0) AS n FROM turn_log WHERE session_id=?", (session_id,)
        )
        return int(row["n"]) + 1 if row else 1


class WorldDocRepo:
    """RAG/저작 확장에서 주로 쓰일 저장소. 코어에서는 저장/조회만 제공."""

    def __init__(self, db: Database):
        self.db = db

    def create(self, campaign_id: int, doc_type: str, title: str, content: str, meta: dict | None = None) -> int:
        now = utcnow()
        cur = self.db.execute(
            "INSERT INTO world_docs (campaign_id, doc_type, title, content, meta_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (campaign_id, doc_type, title, content, json.dumps(meta or {}, ensure_ascii=False), now, now),
        )
        return int(cur.lastrowid)

    def list_for_campaign(self, campaign_id: int) -> list[dict[str, Any]]:
        return self.db.query_all(
            "SELECT id, doc_type, title, created_at FROM world_docs WHERE campaign_id=? ORDER BY id",
            (campaign_id,),
        )


class AuthoringRepo:
    """저작 세션(대화 + 초안) 저장소."""

    def __init__(self, db: Database):
        self.db = db

    def create(self, kind: str, title: str, draft: dict) -> int:
        now = utcnow()
        cur = self.db.execute(
            "INSERT INTO authoring_sessions (kind, title, draft_json, created_at, updated_at) VALUES (?,?,?,?,?)",
            (kind, title, json.dumps(draft, ensure_ascii=False), now, now),
        )
        return int(cur.lastrowid)

    def get(self, session_id: int) -> Optional[dict[str, Any]]:
        row = self.db.query_one("SELECT * FROM authoring_sessions WHERE id=?", (session_id,))
        if row:
            row["messages"] = loads(row.pop("messages_json"), [])
            row["draft"] = loads(row.pop("draft_json"), {})
        return row

    def list(self) -> list[dict[str, Any]]:
        return self.db.query_all(
            "SELECT id, kind, title, status, created_at, updated_at FROM authoring_sessions ORDER BY id DESC"
        )

    def update(
        self,
        session_id: int,
        *,
        messages: list | None = None,
        draft: dict | None = None,
        status: str | None = None,
    ) -> None:
        sets, params = ["updated_at=?"], [utcnow()]
        if messages is not None:
            sets.append("messages_json=?")
            params.append(json.dumps(messages, ensure_ascii=False))
        if draft is not None:
            sets.append("draft_json=?")
            params.append(json.dumps(draft, ensure_ascii=False))
        if status is not None:
            sets.append("status=?")
            params.append(status)
        params.append(session_id)
        self.db.execute(f"UPDATE authoring_sessions SET {', '.join(sets)} WHERE id=?", tuple(params))


class PartyRepo:
    """멀티플레이 파티(세션 참가자) 저장소."""

    def __init__(self, db: Database):
        self.db = db

    def join(self, session_id: int, character_id: int, player_name: str, client_token: str) -> int:
        cur = self.db.execute(
            """INSERT INTO session_players (session_id, character_id, player_name, client_token, joined_at)
               VALUES (?,?,?,?,?)
               ON CONFLICT(session_id, character_id)
               DO UPDATE SET player_name=excluded.player_name, client_token=excluded.client_token""",
            (session_id, character_id, player_name, client_token, utcnow()),
        )
        row = self.db.query_one(
            "SELECT id FROM session_players WHERE session_id=? AND character_id=?",
            (session_id, character_id),
        )
        return int(row["id"])

    def list(self, session_id: int) -> list[dict[str, Any]]:
        return self.db.query_all(
            "SELECT * FROM session_players WHERE session_id=? ORDER BY joined_at, id",
            (session_id,),
        )

    def find_by_token(self, session_id: int, client_token: str) -> Optional[dict[str, Any]]:
        return self.db.query_one(
            "SELECT * FROM session_players WHERE session_id=? AND client_token=?",
            (session_id, client_token),
        )


class TurnImageRepo:
    def __init__(self, db: Database):
        self.db = db

    def create(self, session_id: int, turn_no: int, trigger: str, prompt: str = "", status: str = "pending") -> int:
        cur = self.db.execute(
            "INSERT INTO turn_images (session_id, turn_no, trigger, prompt, status, created_at) VALUES (?,?,?,?,?,?)",
            (session_id, turn_no, trigger, prompt, status, utcnow()),
        )
        return int(cur.lastrowid)

    def update(self, image_id: int, *, prompt: str | None = None, status: str | None = None, path: str | None = None) -> None:
        sets, params = [], []
        for col, val in [("prompt", prompt), ("status", status), ("path", path)]:
            if val is not None:
                sets.append(f"{col}=?")
                params.append(val)
        if not sets:
            return
        params.append(image_id)
        self.db.execute(f"UPDATE turn_images SET {', '.join(sets)} WHERE id=?", tuple(params))

    def get(self, image_id: int) -> Optional[dict[str, Any]]:
        return self.db.query_one("SELECT * FROM turn_images WHERE id=?", (image_id,))

    def recent(self, session_id: int, limit: int = 10) -> list[dict[str, Any]]:
        rows = self.db.query_all(
            "SELECT * FROM turn_images WHERE session_id=? ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        )
        rows.reverse()
        return rows


class Repos:
    """DB 하나에 대한 저장소 묶음."""

    def __init__(self, db: Database):
        self.db = db
        self.campaigns = CampaignRepo(db)
        self.characters = CharacterRepo(db)
        self.sessions = SessionRepo(db)
        self.turns = TurnLogRepo(db)
        self.world_docs = WorldDocRepo(db)
        self.authoring = AuthoringRepo(db)
        self.party = PartyRepo(db)
        self.images = TurnImageRepo(db)
