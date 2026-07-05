"""멀티플레이 검증 — 방 생성/접속, 2인 동시 접속·브로드캐스트, 이니셔티브 턴 순서,
재접속 복구, 전투 상태 기계. WebSocket은 TestClient의 websocket_connect로 실제 왕복."""

import json

import pytest
import yaml
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import PROJECT

VALID_ABILITIES = {"STR": 16, "DEX": 14, "CON": 14, "INT": 10, "WIS": 12, "CHA": 8}
FAST_DEX = {"STR": 12, "DEX": 18, "CON": 14, "INT": 10, "WIS": 12, "CHA": 8}


@pytest.fixture
def client(tmp_path):
    raw = yaml.safe_load((PROJECT / "config.yaml").read_text(encoding="utf-8"))
    raw["llm"]["mode"] = "mock"
    raw["database"]["path"] = str(tmp_path / "test.db")
    raw["rules"]["path"] = str(PROJECT / "rules" / "ruleset.md")
    raw["rag"]["enabled"] = False
    raw["imagegen"]["enabled"] = False  # 멀티 테스트에서는 이미지 파이프라인 끔
    raw["authoring"] = {"lore_dir": str(tmp_path / "lore")}
    raw["auth"] = {"enabled": False}
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    with TestClient(create_app(str(cfg_path))) as c:
        yield c


def _make_campaign_with_chars(client, chars):
    cid = client.post("/v1/campaigns", json={"name": "파티 모험"}).json()["id"]
    ids = []
    for name, ab in chars:
        r = client.post("/v1/characters", json={"campaign_id": cid, "name": name, "abilities": ab})
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    return cid, ids


def _recv_until(ws, mtype, limit=40):
    # 스트리밍 서사(narration_token) 등 중간 메시지가 많아 한도를 넉넉히 둔다
    for _ in range(limit):
        msg = ws.receive_json()
        if msg["type"] == mtype:
            return msg
    raise AssertionError(f"'{mtype}' 메시지를 받지 못함")


def test_create_room_and_info(client):
    cid, [c1] = _make_campaign_with_chars(client, [("카이", VALID_ABILITIES)])
    r = client.post("/v1/rooms", json={"campaign_id": cid, "character_id": c1, "title": "테스트 방"})
    assert r.status_code == 201, r.text
    room = r.json()
    assert len(room["room_code"]) == 6
    info = client.get(f"/v1/rooms/{room['room_code']}").json()
    assert info["campaign_id"] == cid and info["status"] == "active"


def test_room_not_found(client):
    assert client.get("/v1/rooms/ZZZZZZ").status_code == 404
    assert client.post("/v1/rooms", json={"campaign_id": 999, "character_id": 1}).status_code == 404


def test_two_players_join_and_broadcast(client):
    cid, [c1, c2] = _make_campaign_with_chars(client, [("카이", VALID_ABILITIES), ("라라", FAST_DEX)])
    code = client.post("/v1/rooms", json={"campaign_id": cid, "character_id": c1}).json()["room_code"]

    with client.websocket_connect(f"/ws/rooms/{code}") as ws1:
        ws1.send_json({"type": "join", "player_name": "P1", "character_id": c1})
        joined1 = _recv_until(ws1, "joined")
        assert joined1["you"]["character_id"] == c1
        token1 = joined1["you"]["client_token"]

        with client.websocket_connect(f"/ws/rooms/{code}") as ws2:
            ws2.send_json({"type": "join", "player_name": "P2", "character_id": c2})
            joined2 = _recv_until(ws2, "joined")
            assert joined2["you"]["character_id"] == c2
            assert len(joined2["party"]) == 2
            # P1은 P2 접속으로 party_update를 받아야 한다
            upd = _recv_until(ws1, "party_update")
            names = {p["character_id"] for p in upd["party"]}
            assert names == {c1, c2}


def test_action_broadcasts_to_all(client):
    cid, [c1, c2] = _make_campaign_with_chars(client, [("카이", VALID_ABILITIES), ("라라", FAST_DEX)])
    code = client.post("/v1/rooms", json={"campaign_id": cid, "character_id": c1}).json()["room_code"]
    with client.websocket_connect(f"/ws/rooms/{code}") as ws1, \
         client.websocket_connect(f"/ws/rooms/{code}") as ws2:
        ws1.send_json({"type": "join", "player_name": "P1", "character_id": c1})
        _recv_until(ws1, "joined")
        ws2.send_json({"type": "join", "player_name": "P2", "character_id": c2})
        _recv_until(ws2, "joined")
        _recv_until(ws1, "party_update")

        # 비전투 행동(대화)을 c1이 수행 → 양쪽 모두 turn_result 수신
        ws1.send_json({"type": "action", "input": "주변을 조심스럽게 둘러본다"})
        r1 = _recv_until(ws1, "turn_result")
        r2 = _recv_until(ws2, "turn_result")
        assert r1["turn_no"] == 1 and r2["turn_no"] == 1
        assert r1["narration"]
        # turn_started와 progress도 흘렀는지 (관전자 ws2 기준)
        # (turn_result를 받았다는 것은 그 앞 이벤트들이 지나갔다는 의미)


def test_initiative_turn_order_enforced(client):
    """전투 시작 후, 이니셔티브 순서가 아닌 캐릭터의 행동은 거부된다."""
    cid, [c1, c2] = _make_campaign_with_chars(client, [("카이", VALID_ABILITIES), ("라라", FAST_DEX)])
    code = client.post("/v1/rooms", json={"campaign_id": cid, "character_id": c1}).json()["room_code"]
    with client.websocket_connect(f"/ws/rooms/{code}") as ws1, \
         client.websocket_connect(f"/ws/rooms/{code}") as ws2:
        ws1.send_json({"type": "join", "player_name": "P1", "character_id": c1})
        _recv_until(ws1, "joined")
        ws2.send_json({"type": "join", "player_name": "P2", "character_id": c2})
        _recv_until(ws2, "joined")
        _recv_until(ws1, "party_update")

        # c1이 공격 → 전투 시작, 이니셔티브 순서 확정
        ws1.send_json({"type": "action", "input": "고블린을 공격한다"})
        combat_msg = _recv_until(ws1, "combat_state")
        order = combat_msg["combat"]["order"]
        assert combat_msg["combat"]["active"] and len(order) == 2
        current_cid = order[combat_msg["combat"]["turn_idx"]]["character_id"]
        wrong_cid = c2 if current_cid == c1 else c1

        # 순서가 아닌 캐릭터가 행동 → error
        wrong_ws = ws1 if wrong_cid == c1 else ws2
        # 상대 소켓의 밀린 메시지 비우기
        wrong_ws.send_json({"type": "action", "input": "고블린을 공격한다"})
        err = _recv_until(wrong_ws, "error")
        assert "차례" in err["message"]


def test_reconnect_restores_session(client):
    cid, [c1] = _make_campaign_with_chars(client, [("카이", VALID_ABILITIES)])
    code = client.post("/v1/rooms", json={"campaign_id": cid, "character_id": c1}).json()["room_code"]
    # 최초 접속 + 행동 1회
    with client.websocket_connect(f"/ws/rooms/{code}") as ws:
        ws.send_json({"type": "join", "player_name": "P1", "character_id": c1})
        joined = _recv_until(ws, "joined")
        token = joined["you"]["client_token"]
        ws.send_json({"type": "action", "input": "낡은 비석의 글귀를 읽어본다"})
        _recv_until(ws, "turn_result")
    # 토큰으로 재접속 → 캐릭터 복구 + 최근 로그 재전송
    with client.websocket_connect(f"/ws/rooms/{code}") as ws2:
        ws2.send_json({"type": "join", "player_name": "P1", "client_token": token})
        joined2 = _recv_until(ws2, "joined")
        assert joined2["you"]["character_id"] == c1
        assert len(joined2["recent"]) >= 1
        assert joined2["recent"][-1]["player_input"] == "낡은 비석의 글귀를 읽어본다"


def test_room_full_rejected(client):
    chars = [(f"P{i}", VALID_ABILITIES) for i in range(6)]
    cid, ids = _make_campaign_with_chars(client, chars)
    code = client.post("/v1/rooms", json={"campaign_id": cid, "character_id": ids[0]}).json()["room_code"]
    # max_players=5 → 6번째 접속 거부
    sockets = []
    try:
        for i in range(5):
            ws = client.websocket_connect(f"/ws/rooms/{code}").__enter__()
            ws.send_json({"type": "join", "player_name": f"P{i}", "character_id": ids[i]})
            _recv_until(ws, "joined")
            sockets.append(ws)
        ws6 = client.websocket_connect(f"/ws/rooms/{code}").__enter__()
        ws6.send_json({"type": "join", "player_name": "P6", "character_id": ids[5]})
        err = _recv_until(ws6, "error")
        assert "가득" in err["message"]
        ws6.__exit__(None, None, None)
    finally:
        for ws in sockets:
            ws.__exit__(None, None, None)


def test_campaign_characters_endpoint(client):
    cid, ids = _make_campaign_with_chars(client, [("카이", VALID_ABILITIES), ("라라", FAST_DEX)])
    chars = client.get(f"/v1/campaigns/{cid}/characters").json()
    assert len(chars) == 2 and {c["name"] for c in chars} == {"카이", "라라"}
