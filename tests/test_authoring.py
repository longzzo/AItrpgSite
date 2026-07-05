"""저작 모드 통합 검증 — 세계/룰북 생성→수정→저장, 검증 거부, 정합성 경고, import."""

import json
import shutil

import pytest
import yaml
from fastapi.testclient import TestClient

from app.llm.mock import MINIMAL_VALID_RULESET
from app.main import create_app
from tests.conftest import PROJECT


@pytest.fixture
def env(tmp_path):
    """격리 환경: 룰셋 사본 + tmp lore 디렉토리 + mock LLM. 실제 파일은 건드리지 않는다."""
    rules_path = tmp_path / "ruleset.md"
    shutil.copy2(PROJECT / "rules" / "ruleset.md", rules_path)
    lore_dir = tmp_path / "lore"

    raw = yaml.safe_load((PROJECT / "config.yaml").read_text(encoding="utf-8"))
    raw["llm"]["mode"] = "mock"
    raw["database"]["path"] = str(tmp_path / "test.db")
    raw["rules"]["path"] = str(rules_path)
    raw["authoring"] = {"lore_dir": str(lore_dir)}
    raw["auth"] = {"enabled": False}
    raw["rag"] = {
        "enabled": True, "top_k": 3, "min_score": 0.05, "chunk_chars": 1200,
        "sources": [str(lore_dir), str(rules_path)],
    }
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")

    app = create_app(str(cfg_path))
    with TestClient(app) as client:
        yield client, app, tmp_path


def test_world_create_chat_edit_save_flow(env):
    client, app, tmp_path = env
    # 1) 세션 생성 → mock이 '재의 왕국' 초안 제안
    r = client.post("/v1/authoring/sessions", json={"kind": "world", "brief": "저마법 잿빛 세계"})
    assert r.status_code == 201, r.text
    body = r.json()
    sid = body["id"]
    assert "재의 왕국" in body["reply"] or body["reply"]
    assert "비전 마법은 존재하지 않는다" in body["draft"]["sections"]["magic"]

    # 2) 채팅으로 AI 수정 제안 (스크립트 주입: geography만 갱신)
    new_geo = "# 지리\n수정된 지리: 유리사막이 추가되었다."
    app.state.router.mock.enqueue(json.dumps(
        {"reply": "지리를 고쳤습니다.", "sections": {"geography": new_geo}}, ensure_ascii=False
    ))
    r = client.post(f"/v1/authoring/sessions/{sid}/chat", json={"message": "지리에 유리사막 추가해줘"})
    assert r.status_code == 200
    draft = r.json()["draft"]
    assert "유리사막" in draft["sections"]["geography"]
    assert "비전 마법은 존재하지 않는다" in draft["sections"]["magic"], "언급 없는 섹션은 유지"

    # 3) 사용자 직접 편집 (항목별 수정)
    r = client.put(f"/v1/authoring/sessions/{sid}/draft", json={
        "draft": {"sections": {"npcs": "# 주요 NPC\n- 카론: 유리사막의 안내인"}},
    })
    assert r.status_code == 200
    assert "카론" in r.json()["sections"]["npcs"]

    # 4) 저장 → data/lore/*.md 생성 + RAG 색인
    r = client.post(f"/v1/authoring/sessions/{sid}/save")
    assert r.status_code == 200, r.text
    saved = r.json()
    lore_dir = tmp_path / "lore"
    assert (lore_dir / "magic.md").exists() and (lore_dir / "npcs.md").exists()
    assert "카론" in (lore_dir / "npcs.md").read_text(encoding="utf-8")
    assert saved["rag"]["chunks"] > 0, "저장 후 색인돼야 함"

    # 5) 저장된 문서를 RAG가 검색
    r = client.get("/v1/authoring/rag/search", params={"q": "유리사막 안내인은 누구?"})
    hits = r.json()["hits"]
    assert hits and any("카론" in h["content"] or "npcs" in h["source"] for h in hits)

    # 6) 세션 조회 (대화 이력 보존)
    r = client.get(f"/v1/authoring/sessions/{sid}")
    assert r.status_code == 200
    assert len(r.json()["messages"]) == 4  # (초기 제안 + 채팅) × (user, assistant)
    assert r.json()["status"] == "saved"


def test_rules_edit_validate_and_hot_swap(env):
    client, app, tmp_path = env
    r = client.post("/v1/authoring/sessions", json={"kind": "rules", "brief": "룰 다듬기"})
    assert r.status_code == 201
    sid = r.json()["id"]
    # 초안은 현재 룰셋에서 출발
    assert "ability_max_player" in r.json()["draft"]["ruleset_md"]

    # 1) 깨진 룰셋 → 저장 거부 (파싱 검증)
    r = client.put(f"/v1/authoring/sessions/{sid}/draft", json={
        "draft": {"ruleset_md": "# 깨진 룰셋\n- ability_min: 3\n(필수 키·표 없음)"},
    })
    assert r.status_code == 200  # 초안 수정 자체는 허용
    r = client.post(f"/v1/authoring/sessions/{sid}/save")
    assert r.status_code == 400 and "검증 실패" in r.json()["detail"]

    # 2) 유효한 룰셋 → 저장 + 백업 + 런타임 핫스왑
    r = client.put(f"/v1/authoring/sessions/{sid}/draft", json={
        "draft": {"ruleset_md": MINIMAL_VALID_RULESET},
    })
    assert r.status_code == 200
    r = client.post(f"/v1/authoring/sessions/{sid}/save")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["backup"] and "bak" in body["backup"]
    # 파일이 실제로 교체됨
    assert "mock 저작 초안" in (tmp_path / "ruleset.md").read_text(encoding="utf-8")
    # 런타임 룰 엔진 핫스왑: 최소 룰셋에는 무기 2종뿐
    assert set(app.state.rules.weapons) == {"longsword", "unarmed"}
    assert app.state.engine.rules is app.state.rules


def test_consistency_warning(env):
    client, app, tmp_path = env
    # 세계관 저장: '비전 마법 없음'
    r = client.post("/v1/authoring/sessions", json={"kind": "world"})
    sid_world = r.json()["id"]
    client.post(f"/v1/authoring/sessions/{sid_world}/save")

    # 룰북 세션에 마법사 클래스 추가 시도 → 정합성 경고
    r = client.post("/v1/authoring/sessions", json={"kind": "rules"})
    sid_rules = r.json()["id"]
    md = MINIMAL_VALID_RULESET + "\n## 클래스\n- 마법사: 주문 시전 가능\n"
    client.put(f"/v1/authoring/sessions/{sid_rules}/draft", json={"draft": {"ruleset_md": md}})
    r = client.post("/v1/authoring/consistency", params={"session_id": sid_rules})
    assert r.status_code == 200, r.text
    warnings = r.json()["warnings"]
    assert len(warnings) == 1 and warnings[0]["severity"] == "high"
    assert "마법" in warnings[0]["topic"] or "마법" in warnings[0]["description"]

    # 모순 없는 조합이면 경고 없음 (마법사 언급 제거)
    client.put(f"/v1/authoring/sessions/{sid_rules}/draft", json={
        "draft": {"ruleset_md": MINIMAL_VALID_RULESET},
    })
    r = client.post("/v1/authoring/consistency", params={"session_id": sid_rules})
    assert r.json()["warnings"] == []


def test_import_document(env):
    client, app, tmp_path = env
    content = "# 몬스터 도감\n\n## 잿늑대\n재를 뒤집어쓴 늑대. 무리 사냥을 한다."
    r = client.post("/v1/authoring/import", json={"category": "bestiary", "content": content})
    assert r.status_code == 200, r.text
    assert (tmp_path / "lore" / "bestiary.md").exists()
    # import 직후 검색 가능
    r = client.get("/v1/authoring/rag/search", params={"q": "잿늑대 무리 사냥"})
    assert any("bestiary" in h["source"] for h in r.json()["hits"])
    # 잘못된 카테고리
    r = client.post("/v1/authoring/import", json={"category": "../evil", "content": "x"})
    assert r.status_code == 400


def test_authoring_input_validation(env):
    client, app, tmp_path = env
    assert client.post("/v1/authoring/sessions", json={"kind": "poetry"}).status_code == 422
    assert client.get("/v1/authoring/sessions/999").status_code == 404
    assert client.post("/v1/authoring/sessions/999/chat", json={"message": "hi"}).status_code == 404
    r = client.post("/v1/authoring/sessions", json={"kind": "world"})
    sid = r.json()["id"]
    assert client.post(f"/v1/authoring/sessions/{sid}/chat", json={"message": ""}).status_code == 422
    # world 세션에 rules 형식 초안 → 400
    assert client.put(
        f"/v1/authoring/sessions/{sid}/draft", json={"draft": {"ruleset_md": "x"}}
    ).status_code == 400


def test_llm_failure_returns_503(env):
    client, app, tmp_path = env
    r = client.post("/v1/authoring/sessions", json={"kind": "world"})
    sid = r.json()["id"]
    app.state.router.mock.enqueue("JSON이 아닌 응답")  # 파싱 실패 유도
    r = client.post(f"/v1/authoring/sessions/{sid}/chat", json={"message": "계속"})
    assert r.status_code == 503
