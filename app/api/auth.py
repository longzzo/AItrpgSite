"""로그인 HTTP 인터페이스: /v1/auth/*"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..auth.service import AuthError, AuthService

router = APIRouter(prefix="/v1/auth", tags=["auth"])


def _svc(request: Request) -> AuthService | None:
    return getattr(request.app.state, "auth", None)


class RegisterIn(BaseModel):
    username: str = Field(min_length=1, max_length=20)
    password: str = Field(min_length=1, max_length=200)
    invite_code: str = Field("", max_length=100)


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=20)
    password: str = Field(min_length=1, max_length=200)


def _set_cookie(request: Request, response: Response, token: str) -> None:
    cfg = request.app.state.cfg.auth
    # secure=False: LAN(http)에서도 쿠키가 설정되게. samesite=lax는 동일 출처라 충분.
    response.set_cookie(
        cfg.cookie_name, token, httponly=True, samesite="lax",
        max_age=cfg.session_ttl_hours * 3600, path="/",
    )


@router.get("/config")
async def auth_config(request: Request):
    """로그인 UI가 필요로 하는 정보 (인증 켜짐 여부, 초대코드 요구 여부, 첫 사용자 여부)."""
    svc = _svc(request)
    if svc is None:
        return {"enabled": False}
    return {"enabled": True, "invite_required": svc.invite_code is not None, "needs_first_user": svc.user_count() == 0}


@router.post("/register", status_code=201)
async def register(body: RegisterIn, request: Request, response: Response):
    svc = _svc(request)
    if svc is None:
        raise HTTPException(400, "인증이 비활성화되어 있습니다")
    try:
        user = svc.register(body.username, body.password, body.invite_code)
        token = svc.create_session(user["id"])
    except AuthError as e:
        raise HTTPException(e.status, str(e))
    _set_cookie(request, response, token)
    return user


@router.post("/login")
async def login(body: LoginIn, request: Request, response: Response):
    svc = _svc(request)
    if svc is None:
        raise HTTPException(400, "인증이 비활성화되어 있습니다")
    try:
        user = svc.login(body.username, body.password)
        token = svc.create_session(user["id"])
    except AuthError as e:
        raise HTTPException(e.status, str(e))
    _set_cookie(request, response, token)
    return user


@router.post("/logout")
async def logout(request: Request, response: Response):
    svc = _svc(request)
    if svc is not None:
        token = request.cookies.get(request.app.state.cfg.auth.cookie_name)
        svc.delete_session(token)
    response.delete_cookie(request.app.state.cfg.auth.cookie_name, path="/")
    return {"ok": True}


@router.get("/me")
async def me(request: Request):
    svc = _svc(request)
    if svc is None:
        return {"enabled": False, "user": None}
    token = request.cookies.get(request.app.state.cfg.auth.cookie_name)
    user = svc.user_for_token(token)
    if not user:
        raise HTTPException(401, "로그인이 필요합니다")
    return {"enabled": True, "user": user}
