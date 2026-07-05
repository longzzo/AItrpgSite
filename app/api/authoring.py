"""저작 모드 HTTP 인터페이스: /v1/authoring/*"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..authoring.service import AuthoringError, AuthoringService

router = APIRouter(prefix="/v1/authoring", tags=["authoring"])


def _svc(request: Request) -> AuthoringService:
    return request.app.state.authoring


class SessionIn(BaseModel):
    kind: str = Field(pattern="^(world|rules)$")
    brief: str = Field("", max_length=8000)
    title: str = Field("", max_length=200)


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=8000)


class DraftIn(BaseModel):
    draft: dict


class ImportIn(BaseModel):
    category: str = Field(min_length=1, max_length=40)
    content: str = Field(min_length=1)
    campaign_id: int | None = None   # 지정 시 그 캠페인 전용 lore


def _wrap(e: AuthoringError) -> HTTPException:
    return HTTPException(e.status, str(e))


@router.post("/sessions", status_code=201)
async def create_session(body: SessionIn, request: Request):
    try:
        return await _svc(request).create_session(body.kind, body.brief, body.title)
    except AuthoringError as e:
        raise _wrap(e)


@router.get("/sessions")
async def list_sessions(request: Request):
    return _svc(request).list_sessions()


@router.get("/sessions/{session_id}")
async def get_session(session_id: int, request: Request):
    try:
        return _svc(request).get_session(session_id)
    except AuthoringError as e:
        raise _wrap(e)


@router.post("/sessions/{session_id}/chat")
async def chat(session_id: int, body: ChatIn, request: Request):
    try:
        return await _svc(request).chat(session_id, body.message)
    except AuthoringError as e:
        raise _wrap(e)


@router.put("/sessions/{session_id}/draft")
async def update_draft(session_id: int, body: DraftIn, request: Request):
    try:
        return _svc(request).update_draft(session_id, body.draft)
    except AuthoringError as e:
        raise _wrap(e)


@router.post("/sessions/{session_id}/save")
async def save(session_id: int, request: Request):
    try:
        return await _svc(request).save(session_id)
    except AuthoringError as e:
        raise _wrap(e)


@router.post("/consistency")
async def consistency(request: Request, session_id: int | None = None):
    try:
        return await _svc(request).check_consistency(session_id)
    except AuthoringError as e:
        raise _wrap(e)


@router.post("/import")
async def import_document(body: ImportIn, request: Request):
    try:
        return await _svc(request).import_document(body.category, body.content, body.campaign_id)
    except AuthoringError as e:
        raise _wrap(e)


@router.post("/rag/sync")
async def rag_sync(request: Request):
    """수동 재색인 (파일을 밖에서 직접 고친 경우)."""
    from ..hooks import rag

    return await rag.resync()


@router.get("/rag/search")
async def rag_search(q: str, request: Request, top_k: int = 3):
    """색인 검색 미리보기 (디버그/저작 UI용)."""
    from ..hooks import rag

    store = rag.get_store()
    if store is None:
        return {"hits": []}
    hits = await store.search(q, max(1, min(top_k, 10)))
    return {
        "hits": [
            {"source": h.source, "title": h.title, "score": round(h.score, 3), "content": h.content[:400]}
            for h in hits
        ]
    }
