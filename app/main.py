"""FastAPI 앱: 코어 엔진의 최소 HTTP 인터페이스.

기동 순서: config 로드·검증 → 룰셋 파싱·검증 → DB 준비 → LLM 라우터 초기화.
어느 단계든 실패하면 서버는 뜨지 않는다 (fail-fast).
"""

from __future__ import annotations

import logging
import os
import secrets
import socket
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from fastapi.responses import JSONResponse

from .api.auth import router as auth_router
from .api.authoring import router as authoring_router
from .api.play import router as play_router
from .auth.service import AuthService
from .authoring.service import AuthoringService
from .config import AppConfig, load_config
from .db.database import Database
from .db.repo import Repos
from .engine.turn_loop import TurnEngine, TurnError, new_session_state
from .hooks import authoring as authoring_hook
from .hooks import imagegen as imagegen_hook
from .hooks import rag as rag_hook
from .imagegen.service import ImageService
from .llm.router import LLMRouter
from .logging_setup import setup_logging
from .multiplayer.rooms import RoomManager
from .rag.store import RagStore
from .rules.dice import DiceEngine
from .rules.engine import RuleViolation, RulesEngine

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def _lan_ip() -> str:
    """이 PC의 LAN IP를 알아낸다 (친구에게 공유할 주소). 실패 시 127.0.0.1."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))  # 실제 전송은 없음 — 라우팅 인터페이스만 확인
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def _log_share_urls(port: int) -> None:
    lan = _lan_ip()
    logger.info("─" * 52)
    logger.info("  이 PC에서:      http://localhost:%d", port)
    if lan != "127.0.0.1":
        logger.info("  같은 와이파이:  http://%s:%d   ← 친구에게 공유", lan, port)
    logger.info("  인터넷 공유는 터널 필요 (docs/DEPLOY.md 참고)")
    logger.info("─" * 52)

logger = logging.getLogger(__name__)


def create_app(config_path: str | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_logging()
        cfg: AppConfig = load_config(config_path or os.environ.get("TRPG_CONFIG"))
        rules = RulesEngine(cfg.rules.resolved_path())
        db = Database(cfg.database.resolved_path())
        router = LLMRouter(cfg.llm)
        await router.initialize()
        repos = Repos(db)
        app.state.cfg = cfg
        app.state.rules = rules
        app.state.db = db
        app.state.router = router
        app.state.repos = repos
        app.state.engine = TurnEngine(repos, rules, router, cfg.game, DiceEngine())

        # RAG (2단계): 색인 스토어 준비 + 시작 시 증분 sync (실패해도 서버는 뜬다)
        rag_store = RagStore(db, router, cfg.rag)
        rag_hook.set_store(rag_store)
        app.state.rag = rag_store
        try:
            await rag_store.sync()
        except Exception as e:
            logger.warning("RAG 초기 색인 실패 (기능은 비활성으로 계속): %s", e)

        # 저작 모드 (2단계): 룰셋 저장 시 런타임 핫스왑 콜백 포함
        def _swap_rules(new_rules: RulesEngine) -> None:
            app.state.rules = new_rules
            app.state.engine.rules = new_rules
            logger.info("룰 엔진 핫스왑 완료")

        authoring_svc = AuthoringService(
            repos, router,
            rules_path=cfg.rules.resolved_path(),
            lore_dir=cfg.authoring.resolved_lore_dir(),
            on_rules_saved=_swap_rules,
        )
        authoring_hook.set_service(authoring_svc)
        app.state.authoring = authoring_svc

        # 멀티플레이 (3단계): 방 관리자 — 코어 턴 루프를 WebSocket이 감싼다
        rooms = RoomManager(repos, app.state.engine, rules, cfg.game)
        app.state.rooms = rooms

        # 이미지 (3단계): 서사 확정 시 트리거 → 로컬 유틸로 프롬프트 → ComfyUI (병렬)
        image_svc = ImageService(repos, router, cfg.imagegen, broadcast=rooms.broadcast_to_session)
        imagegen_hook.set_service(image_svc)
        app.state.images = image_svc
        cfg.imagegen.resolved_output_dir().mkdir(parents=True, exist_ok=True)

        # 로그인 (친구 서버): 초대 코드가 환경변수에 없으면 시작 시 자동 생성해 콘솔에 표시
        app.state.auth = None
        if cfg.auth.enabled:
            invite = cfg.auth.invite_code or secrets.token_hex(3).upper()
            app.state.auth = AuthService(
                db, invite_code=invite, session_ttl_hours=cfg.auth.session_ttl_hours
            )
            app.state.invite_code = invite

        logger.info("코어+저작+플레이 기동 완료 (db=%s)", cfg.database.resolved_path())
        _log_share_urls(cfg.server.port)
        if app.state.auth is not None:
            src = "환경변수" if cfg.auth.invite_code else "자동 생성"
            logger.info("  로그인 켜짐 · 가입 초대 코드(%s): %s", src, app.state.invite_code)
            logger.info("─" * 52)
        try:
            yield
        finally:
            rag_hook.set_store(None)
            authoring_hook.set_service(None)
            imagegen_hook.set_service(None)
            await image_svc.close()
            await router.close()
            db.close()

    app = FastAPI(title="TRPG Core Engine", version="0.4.0", lifespan=lifespan)

    # 인증 가드: /v1/* 와 /ws/* 는 로그인 필요 (auth 엔드포인트·health 제외).
    # 정적 파일(HTML/CSS/JS)은 열려 있어 로그인 페이지가 로드된다.
    @app.middleware("http")
    async def auth_guard(request, call_next):
        svc: AuthService | None = getattr(request.app.state, "auth", None)
        if svc is not None:
            path = request.url.path
            guarded = path.startswith("/v1/") and not path.startswith("/v1/auth/")
            if guarded:
                token = request.cookies.get(request.app.state.cfg.auth.cookie_name)
                user = svc.user_for_token(token)
                if not user:
                    return JSONResponse({"detail": "로그인이 필요합니다"}, status_code=401)
                request.state.user = user
        return await call_next(request)

    _register_routes(app)
    app.include_router(auth_router)
    app.include_router(authoring_router)
    app.include_router(play_router)
    images_dir = Path(__file__).resolve().parent.parent / "data" / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/images", StaticFiles(directory=str(images_dir)), name="images")
    if WEB_DIR.exists():
        # 웹 앱 뼈대 (저작 + 플레이 화면). API 라우트가 우선 매칭된다.
        app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")
    return app


# --- 요청 스키마 ---

class CampaignIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field("", max_length=5000)


class ItemIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    tier: str = "common"
    type: str = "misc"
    dm_grant: bool = False


class CharacterIn(BaseModel):
    campaign_id: int
    name: str = Field(min_length=1, max_length=100)
    class_name: str = Field("fighter", max_length=50)
    race: str = Field("human", max_length=30)
    abilities: dict[str, int]
    inventory: list[ItemIn] = Field(default_factory=list)
    armor_bonus: int = Field(0, ge=0, le=10)


class SessionIn(BaseModel):
    campaign_id: int
    character_id: int
    title: str = Field("", max_length=200)


class TurnIn(BaseModel):
    input: str = Field(min_length=1)


def _register_routes(app: FastAPI) -> None:
    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.get("/v1/status")
    async def status():
        return {"llm": app.state.router.status(), "rules_loaded": True}

    @app.post("/v1/campaigns", status_code=201)
    async def create_campaign(body: CampaignIn):
        cid = app.state.repos.campaigns.create(body.name, body.description)
        return {"id": cid}

    @app.get("/v1/campaigns")
    async def list_campaigns():
        return app.state.repos.campaigns.list()

    @app.get("/v1/campaigns/{campaign_id}")
    async def get_campaign(campaign_id: int):
        row = app.state.repos.campaigns.get(campaign_id)
        if not row:
            raise HTTPException(404, "캠페인 없음")
        return row

    @app.post("/v1/characters", status_code=201)
    async def create_character(body: CharacterIn, request: Request):
        rules: RulesEngine = app.state.rules
        repos: Repos = app.state.repos
        if not repos.campaigns.get(body.campaign_id):
            raise HTTPException(404, "캠페인 없음")
        try:
            rules.validate_abilities(body.abilities)
            for item in body.inventory:
                rules.check_equip(item.tier, level=1, dm_grant=item.dm_grant)
        except RuleViolation as e:
            raise HTTPException(400, str(e))
        con_mod = rules.ability_modifier(body.abilities["CON"])
        dex_mod = rules.ability_modifier(body.abilities["DEX"])
        hp = rules.hp_at_level(1, con_mod)
        ac = rules.compute_ac(dex_mod, body.armor_bonus)
        user = getattr(request.state, "user", None)  # 로그인 시 소유자 기록
        char_id = repos.characters.create(
            body.campaign_id, body.name, body.class_name, body.abilities,
            hp=hp, max_hp=hp, ac=ac,
            inventory=[i.model_dump() for i in body.inventory],
            owner_user_id=user["id"] if user else None, race=body.race,
        )
        return {"id": char_id, "hp": hp, "ac": ac, "level": 1}

    @app.get("/v1/characters/{character_id}")
    async def get_character(character_id: int):
        row = app.state.repos.characters.get(character_id)
        if not row:
            raise HTTPException(404, "캐릭터 없음")
        return row

    @app.post("/v1/sessions", status_code=201)
    async def create_session(body: SessionIn):
        repos: Repos = app.state.repos
        if not repos.campaigns.get(body.campaign_id):
            raise HTTPException(404, "캠페인 없음")
        ch = repos.characters.get(body.character_id)
        if not ch or ch["campaign_id"] != body.campaign_id:
            raise HTTPException(404, "해당 캠페인의 캐릭터가 아님")
        state = new_session_state(app.state.rules)
        sid = repos.sessions.create(body.campaign_id, body.character_id, body.title, state)
        return {"id": sid, "state": state}

    @app.get("/v1/sessions/{session_id}")
    async def get_session(session_id: int):
        row = app.state.repos.sessions.get(session_id)
        if not row:
            raise HTTPException(404, "세션 없음")
        return row

    @app.post("/v1/sessions/{session_id}/turn")
    async def run_turn(session_id: int, body: TurnIn):
        engine: TurnEngine = app.state.engine
        try:
            result = await engine.run_turn(session_id, body.input)
        except TurnError as e:
            raise HTTPException(400, str(e))
        return result.model_dump()

    @app.get("/v1/sessions/{session_id}/log")
    async def get_log(session_id: int, limit: int = 20):
        if not app.state.repos.sessions.get(session_id):
            raise HTTPException(404, "세션 없음")
        return app.state.repos.turns.recent(session_id, max(1, min(limit, 200)))


app = create_app()
