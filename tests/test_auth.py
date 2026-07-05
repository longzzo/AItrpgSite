"""로그인 검증 — 해시, 가입/로그인/세션, 초대코드 게이팅, 라우트·WS 보호, 무인증 모드."""

import pytest
import yaml
from fastapi.testclient import TestClient

from app.auth.service import AuthService, hash_password, verify_password
from app.db.database import Database
from app.main import create_app
from tests.conftest import PROJECT

VALID_ABILITIES = {"STR": 16, "DEX": 14, "CON": 14, "INT": 10, "WIS": 12, "CHA": 8}


def test_password_hash_roundtrip():
    h = hash_password("hunter2")
    assert h != "hunter2" and h.startswith("pbkdf2_sha256$")
    assert verify_password("hunter2", h)
    assert not verify_password("wrong", h)
    # 같은 비밀번호도 salt가 달라 해시가 다름
    assert hash_password("hunter2") != h


def test_service_register_login_session():
    db = Database(":memory:")
    svc = AuthService(db, invite_code="LETMEIN", session_ttl_hours=24)
    # 초대코드 틀리면 거부
    with pytest.raises(Exception):
        svc.register("bob", "pass1234", "WRONG")
    user = svc.register("Bob", "pass1234", "LETMEIN")
    assert user["is_admin"] is True  # 첫 사용자 = 관리자
    assert user["username"] == "bob"  # 소문자 정규화
    # 중복 아이디(대소문자 무시)
    with pytest.raises(Exception):
        svc.register("BOB", "other123", "LETMEIN")
    # 두 번째 사용자는 관리자 아님
    u2 = svc.register("alice", "pass1234", "LETMEIN")
    assert u2["is_admin"] is False
    # 로그인
    assert svc.login("bob", "pass1234")["id"] == user["id"]
    with pytest.raises(Exception):
        svc.login("bob", "nope")
    # 세션 토큰
    token = svc.create_session(user["id"])
    assert svc.user_for_token(token)["username"] == "bob"
    assert svc.user_for_token("garbage") is None
    svc.delete_session(token)
    assert svc.user_for_token(token) is None
    db.close()


@pytest.fixture
def auth_client(tmp_path):
    raw = yaml.safe_load((PROJECT / "config.yaml").read_text(encoding="utf-8"))
    raw["llm"]["mode"] = "mock"
    raw["database"]["path"] = str(tmp_path / "test.db")
    raw["rules"]["path"] = str(PROJECT / "rules" / "ruleset.md")
    raw["rag"]["enabled"] = False
    raw["imagegen"]["enabled"] = False
    raw["authoring"] = {"lore_dir": str(tmp_path / "lore")}
    raw["auth"] = {"enabled": True, "session_ttl_hours": 24}
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    import os
    os.environ["TRPG_INVITE_CODE"] = "FRIENDS"
    try:
        with TestClient(create_app(str(cfg_path))) as c:
            yield c
    finally:
        os.environ.pop("TRPG_INVITE_CODE", None)


def test_protected_routes_require_login(auth_client):
    # 로그인 전에는 /v1/* 401
    assert auth_client.get("/v1/campaigns").status_code == 401
    assert auth_client.post("/v1/campaigns", json={"name": "x"}).status_code == 401
    # auth 엔드포인트와 정적 파일은 열려 있음
    assert auth_client.get("/v1/auth/me").status_code == 401  # 로그인 안 됨(그러나 라우트는 접근됨)
    assert auth_client.get("/v1/auth/config").status_code == 200
    assert auth_client.get("/login.html").status_code == 200


def test_register_gate_and_full_flow(auth_client):
    # 초대코드 없이 가입 거부
    r = auth_client.post("/v1/auth/register", json={"username": "kai", "password": "pass1234", "invite_code": "x"})
    assert r.status_code == 400
    # 올바른 초대코드로 가입 → 쿠키 설정 + 이후 보호 라우트 접근 가능
    r = auth_client.post("/v1/auth/register", json={"username": "kai", "password": "pass1234", "invite_code": "FRIENDS"})
    assert r.status_code == 201
    assert r.json()["is_admin"] is True
    assert auth_client.get("/v1/campaigns").status_code == 200  # 쿠키가 클라이언트에 유지됨
    me = auth_client.get("/v1/auth/me").json()
    assert me["user"]["username"] == "kai"
    # 로그아웃 → 다시 401
    assert auth_client.post("/v1/auth/logout").status_code == 200
    assert auth_client.get("/v1/campaigns").status_code == 401
    # 재로그인
    assert auth_client.post("/v1/auth/login", json={"username": "kai", "password": "pass1234"}).status_code == 200
    assert auth_client.get("/v1/campaigns").status_code == 200


def test_websocket_requires_login(auth_client):
    # 로그인 없이 WS 접속 시도 → 거부(연결 즉시 닫힘)
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with auth_client.websocket_connect("/ws/rooms/ABC123") as ws:
            ws.receive_json()


def test_authed_can_play(auth_client):
    auth_client.post("/v1/auth/register", json={"username": "kai", "password": "pass1234", "invite_code": "FRIENDS"})
    cid = auth_client.post("/v1/campaigns", json={"name": "파티"}).json()["id"]
    ch = auth_client.post("/v1/characters", json={"campaign_id": cid, "name": "카이", "abilities": VALID_ABILITIES}).json()
    room = auth_client.post("/v1/rooms", json={"campaign_id": cid, "character_id": ch["id"]}).json()
    with auth_client.websocket_connect(f"/ws/rooms/{room['room_code']}") as ws:
        ws.send_json({"type": "join", "player_name": "무시됨", "character_id": ch["id"]})
        for _ in range(6):
            msg = ws.receive_json()
            if msg["type"] == "joined":
                # 로그인 이름으로 강제됨 (클라이언트가 보낸 "무시됨"이 아니라 계정명 "kai")
                assert msg["you"]["player_name"] == "kai"
                break
        else:
            raise AssertionError("joined 없음")


def test_auto_generated_invite_code(tmp_path, monkeypatch):
    """초대 코드를 환경변수로 안 주면 시작 시 자동 생성되고, 그 코드로 가입돼야 한다."""
    monkeypatch.delenv("TRPG_INVITE_CODE", raising=False)
    raw = yaml.safe_load((PROJECT / "config.yaml").read_text(encoding="utf-8"))
    raw["llm"]["mode"] = "mock"
    raw["database"]["path"] = str(tmp_path / "t.db")
    raw["rules"]["path"] = str(PROJECT / "rules" / "ruleset.md")
    raw["rag"]["enabled"] = False
    raw["auth"] = {"enabled": True}
    cfg_path = tmp_path / "c.yaml"
    cfg_path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    app = create_app(str(cfg_path))
    with TestClient(app) as c:
        code = app.state.invite_code  # 자동 생성된 코드
        assert code and len(code) >= 4
        assert c.post("/v1/auth/register", json={"username": "kai", "password": "pass1234", "invite_code": "nope"}).status_code == 400
        assert c.post("/v1/auth/register", json={"username": "kai", "password": "pass1234", "invite_code": code}).status_code == 201


def test_auth_disabled_mode(tmp_path):
    raw = yaml.safe_load((PROJECT / "config.yaml").read_text(encoding="utf-8"))
    raw["llm"]["mode"] = "mock"
    raw["database"]["path"] = str(tmp_path / "t.db")
    raw["rules"]["path"] = str(PROJECT / "rules" / "ruleset.md")
    raw["rag"]["enabled"] = False
    raw["auth"] = {"enabled": False}
    cfg_path = tmp_path / "c.yaml"
    cfg_path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    with TestClient(create_app(str(cfg_path))) as c:
        # 무인증: 바로 접근 가능, /me는 enabled=false
        assert c.get("/v1/campaigns").status_code == 200
        assert c.get("/v1/auth/me").json() == {"enabled": False, "user": None}
