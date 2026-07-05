"""추가 기능 검증 — 되묻기(clarify), 세션 요약, 인카운터, 롤백, 스트리밍, 캐릭터 소유/삭제."""

import json

import pytest
import yaml
from fastapi.testclient import TestClient

from app.config import GameConfig
from app.engine.turn_loop import TurnEngine, build_encounter, new_room_state
from app.llm.types import ChatMessage
from app.rules.dice import DiceEngine
from app.main import create_app
from tests.conftest import PROJECT, make_character

VALID = {"STR": 16, "DEX": 14, "CON": 14, "INT": 10, "WIS": 12, "CHA": 8}


# ---------- 순수 유닛 ----------

def test_build_encounter_respects_cr_table(rules):
    enemies = build_encounter(rules, cr=1, count=3)
    assert len(enemies) == 3
    for e in enemies:
        assert e["hostile"] and e["alive"]
        assert rules.validate_monster(e["cr"], e["hp"], e["ac"], 11) is None
    # 표 밖 CR은 가장 가까운 값으로 클램프
    assert build_encounter(rules, cr=999, count=1)[0]["cr"] in (16, 18, 20)


async def test_router_chat_stream_mock(mock_router):
    parts = []
    async for piece in mock_router.chat_stream("narrative", [ChatMessage("user", "TASK: narration\n서술")]):
        parts.append(piece)
    assert len(parts) >= 1 and "".join(parts)  # 조각으로 나뉘어 옴


# ---------- 턴 엔진 ----------

@pytest.fixture
def engine_setup(repos, rules, mock_router):
    ch = make_character(repos, rules)
    sid = repos.sessions.create(ch["campaign_id"], ch["id"], "t", new_room_state(rules))
    engine = TurnEngine(repos, rules, mock_router, GameConfig(context_turns=3), DiceEngine(seed=5))
    return engine, repos, sid, ch, mock_router


async def test_clarify_when_ambiguous(engine_setup):
    engine, repos, sid, ch, mock = engine_setup
    mock.mock.enqueue(json.dumps({"feasible": "yes", "reason": "", "requires_roll": False}))  # coherence
    mock.mock.enqueue(json.dumps({"action_type": "other", "clear": False, "question": "누구에게, 무엇으로?"}))
    result = await engine.run_turn(sid, "그거 해")
    assert result.clarify and "누구" in result.question
    # 되묻는 턴은 상태를 바꾸지 않고 turn_log에도 남기지 않는다
    assert repos.turns.next_turn_no(sid) == 1


async def test_streaming_tokens_collected(engine_setup):
    engine, repos, sid, ch, mock = engine_setup
    tokens = []
    async def on_token(t): tokens.append(t)
    result = await engine.run_turn(sid, "주변을 둘러본다", on_token=on_token)
    assert tokens and "".join(tokens)  # 토큰이 흘러나옴
    assert result.narration


async def test_rollback_restores_state(engine_setup):
    engine, repos, sid, ch, mock = engine_setup
    # 공격 턴으로 상태 변화 유발 (반격으로 HP 감소 가능)
    before = repos.characters.get(ch["id"])
    await engine.run_turn(sid, "고블린을 공격한다")
    session_after = repos.sessions.get(sid)
    assert repos.turns.next_turn_no(sid) == 2  # 턴 1개 기록됨
    # 롤백
    undone = engine.rollback_last_turn(sid)
    assert undone["turn_no"] == 1
    after = repos.characters.get(ch["id"])
    assert after["hp"] == before["hp"] and after["xp"] == before["xp"]
    assert repos.turns.next_turn_no(sid) == 1  # 턴 로그 삭제됨


async def test_session_summary_updates(engine_setup):
    engine, repos, sid, ch, mock = engine_setup  # context_turns=3
    for i in range(6):
        await engine.run_turn(sid, f"{i}번째로 조심스럽게 걷는다")
    state = repos.sessions.get(sid)["state"]
    assert state.get("summary"), "6턴(>3) 진행 후 요약이 생겨야 함"


# ---------- API ----------

@pytest.fixture
def client(tmp_path):
    raw = yaml.safe_load((PROJECT / "config.yaml").read_text(encoding="utf-8"))
    raw["llm"]["mode"] = "mock"
    raw["database"]["path"] = str(tmp_path / "t.db")
    raw["rules"]["path"] = str(PROJECT / "rules" / "ruleset.md")
    raw["rag"]["enabled"] = False
    raw["imagegen"]["enabled"] = False
    raw["authoring"] = {"lore_dir": str(tmp_path / "lore")}
    raw["auth"] = {"enabled": False}
    cfg_path = tmp_path / "c.yaml"
    cfg_path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    with TestClient(create_app(str(cfg_path))) as c:
        yield c


def test_character_create_with_race_and_delete(client):
    cid = client.post("/v1/campaigns", json={"name": "c"}).json()["id"]
    ch = client.post("/v1/characters", json={"campaign_id": cid, "name": "엘라", "race": "엘프", "abilities": VALID}).json()
    got = client.get(f"/v1/characters/{ch['id']}").json()
    assert got["race"] == "엘프"
    # 사용 중이 아니면 삭제 가능
    assert client.delete(f"/v1/characters/{ch['id']}").status_code == 200
    assert client.get(f"/v1/characters/{ch['id']}").status_code == 404


def test_delete_in_use_character_rejected(client):
    cid = client.post("/v1/campaigns", json={"name": "c"}).json()["id"]
    ch = client.post("/v1/characters", json={"campaign_id": cid, "name": "카이", "abilities": VALID}).json()
    room = client.post("/v1/rooms", json={"campaign_id": cid, "character_id": ch["id"]}).json()
    with client.websocket_connect(f"/ws/rooms/{room['room_code']}") as ws:
        ws.send_json({"type": "join", "player_name": "P", "character_id": ch["id"]})
        for _ in range(6):
            if ws.receive_json()["type"] == "joined":
                break
        # 방에 참가 중 → 삭제 거부(409)
        assert client.delete(f"/v1/characters/{ch['id']}").status_code == 409


def test_encounter_endpoint(client):
    cid = client.post("/v1/campaigns", json={"name": "c"}).json()["id"]
    ch = client.post("/v1/characters", json={"campaign_id": cid, "name": "카이", "abilities": VALID}).json()
    room = client.post("/v1/rooms", json={"campaign_id": cid, "character_id": ch["id"]}).json()
    r = client.post(f"/v1/rooms/{room['room_code']}/encounter", json={"cr": 1, "count": 2})
    assert r.status_code == 200 and r.json()["added"] == 2


def test_chat_and_rollback_over_ws(client):
    cid = client.post("/v1/campaigns", json={"name": "c"}).json()["id"]
    ch = client.post("/v1/characters", json={"campaign_id": cid, "name": "카이", "abilities": VALID}).json()
    room = client.post("/v1/rooms", json={"campaign_id": cid, "character_id": ch["id"]}).json()
    with client.websocket_connect(f"/ws/rooms/{room['room_code']}") as ws:
        ws.send_json({"type": "join", "player_name": "P", "character_id": ch["id"]})
        while ws.receive_json()["type"] != "joined":
            pass
        # OOC 채팅
        ws.send_json({"type": "chat", "text": "안녕 다들!"})
        msg = ws.receive_json()
        assert msg["type"] == "chat" and msg["text"] == "안녕 다들!" and msg["player_name"] == "P"
        # 되돌릴 턴 없으면 에러
        ws.send_json({"type": "rollback"})
        assert ws.receive_json()["type"] == "error"
