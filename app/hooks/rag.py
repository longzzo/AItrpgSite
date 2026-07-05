"""RAG 훅 (2단계에서 구현 완료).

부착 지점: app/engine/turn_loop.py 의 run_turn()이 개연성 검사·서사 직전에
retrieve_context()를 호출해 반환 문자열을 [세계관 참고자료]로 주입한다.
실제 구현은 app/rag/store.py 의 RagStore — main.py lifespan에서 set_store()로 주입된다.
스토어가 없으면(테스트 등) 빈 문자열을 반환해 코어 동작에 영향을 주지 않는다.
"""

from __future__ import annotations

from typing import Optional

from ..rag.store import RagStore

_store: Optional[RagStore] = None


def set_store(store: Optional[RagStore]) -> None:
    global _store
    _store = store


def get_store() -> Optional[RagStore]:
    return _store


async def retrieve_context(query: str, campaign_id: int, top_k: int | None = None) -> str:
    """관련 세계관/룰 문서 발췌를 반환. 색인이 없으면 ''.

    전역 lore(data/lore/*.md) + 해당 캠페인 전용 lore(data/lore/c<id>/*.md)를 함께 검색한다.
    """
    if _store is None:
        return ""
    return await _store.retrieve_context(query, top_k, campaign_id=campaign_id)


async def index_document(doc_id: int) -> None:
    """(하위호환) 문서 색인 트리거 — 현재는 파일 기반 전체 sync로 대체."""
    await resync()


async def resync() -> dict:
    """저작 저장/import 후 호출: 변경된 파일만 증분 재색인."""
    if _store is None:
        return {"enabled": False}
    return await _store.sync()
