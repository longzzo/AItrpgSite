"""FastAPI 통합 테스트 — mock 모드로 서버 기동부터 턴 실행까지 전 구간."""

import pytest
import yaml
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import PROJECT


@pytest.fixture
def client(tmp_path):
    raw = yaml.safe_load((PROJECT / "config.yaml").read_text(encoding="utf-8"))
    raw["llm"]["mode"] = "mock"
    raw["database"]["path"] = str(tmp_path / "test.db")
    raw["rules"]["path"] = str(PROJECT / "rules" / "ruleset.md")
    raw["auth"] = {"enabled": False}
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    with TestClient(create_app(str(cfg_path))) as c:
        yield c


VALID_ABILITIES = {"STR": 16, "DEX": 14, "CON": 14, "INT": 10, "WIS": 12, "CHA": 8}


def test_health_and_status(client):
    assert client.get("/health").json() == {"status": "ok"}
    status = client.get("/v1/status").json()
    assert status["llm"]["mode"] == "mock"
    assert status["llm"]["roles"]["narrative"]["backend"] == "mock"


def test_full_game_flow(client):
    camp = client.post("/v1/campaigns", json={"name": "폐허의 왕", "description": "테스트"})
    assert camp.status_code == 201
    cid = camp.json()["id"]

    char = client.post("/v1/characters", json={
        "campaign_id": cid, "name": "카이", "class_name": "fighter",
        "abilities": VALID_ABILITIES,
        "inventory": [{"name": "longsword", "tier": "common", "type": "weapon"}],
        "armor_bonus": 4,
    })
    assert char.status_code == 201
    body = char.json()
    assert body["hp"] == 12 and body["ac"] == 16  # 룰 계산: 10+2(CON) , 10+2(DEX)+4

    sess = client.post("/v1/sessions", json={"campaign_id": cid, "character_id": body["id"]})
    assert sess.status_code == 201
    sid = sess.json()["id"]
    assert sess.json()["state"]["entities"][0]["name"] == "goblin"

    turn = client.post(f"/v1/sessions/{sid}/turn", json={"input": "고블린을 공격한다"})
    assert turn.status_code == 200
    result = turn.json()
    assert result["narration"] and result["turn_no"] == 1
    assert result["mechanics"]["type"] in ("attack", "skill_check")

    blocked = client.post(f"/v1/sessions/{sid}/turn", json={"input": "하늘을 날아서 달까지 간다"})
    assert blocked.status_code == 200 and blocked.json()["blocked"] is True

    log = client.get(f"/v1/sessions/{sid}/log").json()
    assert len(log) == 2


def test_character_validation_errors(client):
    cid = client.post("/v1/campaigns", json={"name": "c"}).json()["id"]
    # 능력치 상한(20) 초과 → 400
    r = client.post("/v1/characters", json={
        "campaign_id": cid, "name": "치터", "abilities": {**VALID_ABILITIES, "STR": 22},
    })
    assert r.status_code == 400 and "STR" in r.json()["detail"]
    # 1레벨 전설 무기 → 400 (티어 게이팅)
    r = client.post("/v1/characters", json={
        "campaign_id": cid, "name": "도둑", "abilities": VALID_ABILITIES,
        "inventory": [{"name": "excalibur", "tier": "legendary", "type": "weapon"}],
    })
    assert r.status_code == 400 and "legendary" in r.json()["detail"]
    # 능력치 누락 → 400
    r = client.post("/v1/characters", json={
        "campaign_id": cid, "name": "누락", "abilities": {"STR": 10},
    })
    assert r.status_code == 400


def test_not_found_and_bad_input(client):
    assert client.get("/v1/campaigns/999").status_code == 404
    assert client.get("/v1/sessions/999").status_code == 404
    assert client.post("/v1/sessions/999/turn", json={"input": "안녕"}).status_code == 400
    cid = client.post("/v1/campaigns", json={"name": "c"}).json()["id"]
    # 다른 캠페인 캐릭터로 세션 생성 → 404
    assert client.post("/v1/sessions", json={"campaign_id": cid, "character_id": 999}).status_code == 404
    # 빈 입력 → 422 (스키마), 공백만 → 400 (엔진)
    ch = client.post("/v1/characters", json={"campaign_id": cid, "name": "a", "abilities": VALID_ABILITIES}).json()
    sid = client.post("/v1/sessions", json={"campaign_id": cid, "character_id": ch["id"]}).json()["id"]
    assert client.post(f"/v1/sessions/{sid}/turn", json={"input": ""}).status_code == 422
    assert client.post(f"/v1/sessions/{sid}/turn", json={"input": "   "}).status_code == 400
