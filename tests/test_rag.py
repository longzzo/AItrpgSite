"""RAG 검증 — 청킹, 벡터 직렬화/코사인, 증분 색인, 검색 순위, 턴 루프 주입."""

import pytest

from app.config import GameConfig, RagConfig
from app.engine.turn_loop import TurnEngine, new_session_state
from app.hooks import rag as rag_hook
from app.rag.chunker import chunk_markdown
from app.rag.store import RagStore, cosine, pack_vector, unpack_vector
from app.rules.dice import DiceEngine
from tests.conftest import make_character

GOBLIN_DOC = """# 고블린 부족

## 잿니 부족
고블린 잿니 부족은 폐허 북쪽 동굴에 산다. 족장은 '이빨 셋'이며 녹슨 단검을 신물로 섬긴다.

## 전투 방식
고블린은 매복을 좋아하고 정면 전투를 피한다.
"""

HARBOR_DOC = """# 몰락항

## 항구
몰락항은 재의 왕국 유일의 항구도시다. 항만장 세라가 통행세를 걷는다.

## 소금 상단
잿빛 상단이 소금과 물을 독점한다.
"""


def test_chunker_splits_by_heading():
    chunks = chunk_markdown(GOBLIN_DOC, "goblins", max_chars=1200)
    titles = [c.title for c in chunks]
    assert any("잿니 부족" in t for t in titles)
    assert any("전투 방식" in t for t in titles)
    assert all(c.content.strip() for c in chunks)


def test_chunker_splits_long_sections():
    long_doc = "# 제목\n\n" + "\n\n".join(f"문단 {i} " + "가나다 " * 50 for i in range(20))
    chunks = chunk_markdown(long_doc, "long", max_chars=500)
    assert len(chunks) > 3
    assert all(len(c.content) <= 500 for c in chunks)


def test_vector_roundtrip_and_cosine():
    v = [0.1, -0.5, 2.0, 0.0]
    restored = unpack_vector(pack_vector(v))
    assert restored == pytest.approx(v, abs=1e-6)
    assert cosine([1, 0], [1, 0]) == pytest.approx(1.0)
    assert cosine([1, 0], [0, 1]) == pytest.approx(0.0)
    assert cosine([1, 0], [-1, 0]) == pytest.approx(-1.0)
    assert cosine([], []) == 0.0


@pytest.fixture
async def store(tmp_path, db, mock_router):
    lore = tmp_path / "lore"
    lore.mkdir()
    (lore / "goblins.md").write_text(GOBLIN_DOC, encoding="utf-8")
    (lore / "harbor.md").write_text(HARBOR_DOC, encoding="utf-8")
    cfg = RagConfig(sources=[str(lore)], min_score=0.05, top_k=3)
    s = RagStore(db, mock_router, cfg)
    await s.sync()
    return s


async def test_sync_and_search_ranking(store):
    hits = await store.search("고블린 족장은 누구지?")
    assert hits, "검색 결과가 있어야 함"
    assert "goblins" in hits[0].source, f"고블린 문서가 1위여야 함: {hits[0].source}"

    hits = await store.search("항구도시 통행세")
    assert hits and "harbor" in hits[0].source


async def test_incremental_sync(store, tmp_path):
    # 변경 없으면 재색인 없음
    stats = await store.sync()
    assert stats["indexed"] == 0 and stats["kept"] == 2
    # 파일 수정 → 그 파일만 재색인
    import os, time
    p = tmp_path / "lore" / "goblins.md"
    p.write_text(GOBLIN_DOC + "\n## 추가\n고블린은 버섯을 먹는다.\n", encoding="utf-8")
    os.utime(p, (time.time() + 2, time.time() + 2))
    stats = await store.sync()
    assert stats["indexed"] == 1 and stats["kept"] == 1
    # 파일 삭제 → 색인 정리
    p.unlink()
    stats = await store.sync()
    assert stats["removed"] == 1
    hits = await store.search("고블린 족장")
    assert all("goblins" not in h.source for h in hits)


async def test_retrieve_context_format(store):
    ctx = await store.retrieve_context("몰락항 항만장")
    assert "[harbor" in ctx and "세라" in ctx
    assert await store.retrieve_context("") == ""


async def test_min_score_filters(db, mock_router, tmp_path):
    lore = tmp_path / "lore2"
    lore.mkdir()
    (lore / "goblins.md").write_text(GOBLIN_DOC, encoding="utf-8")
    cfg = RagConfig(sources=[str(lore)], min_score=0.99, top_k=3)  # 사실상 전부 컷
    s = RagStore(db, mock_router, cfg)
    await s.sync()
    assert await s.search("전혀 관계 없는 질의 xyz") == []


async def test_turn_loop_injects_rag_context(repos, rules, mock_router, store):
    """저장된 세계관 문서가 턴 루프의 개연성·서사 프롬프트에 실제로 주입되는지."""
    rag_hook.set_store(store)
    try:
        character = make_character(repos, rules)
        state = new_session_state(rules)
        session_id = repos.sessions.create(character["campaign_id"], character["id"], "t", state)
        engine = TurnEngine(repos, rules, mock_router, GameConfig(), DiceEngine(seed=7))
        mock_router.mock.calls.clear()
        await engine.run_turn(session_id, "고블린 족장에 대해 아는 것을 떠올린다")
        joined_all = [
            "\n".join(m.content for m in call) for call in mock_router.mock.calls
        ]
        with_rag = [j for j in joined_all if "[세계관 참고자료]" in j]
        assert with_rag, "프롬프트에 참고자료 블록이 주입돼야 함"
        assert any("잿니 부족" in j or "이빨 셋" in j for j in with_rag)
        # 개연성(coherence)과 서사(narration) 양쪽 모두 주입
        tasks_with_rag = {j.split("TASK:")[1].split()[0] for j in with_rag if "TASK:" in j}
        assert "coherence" in tasks_with_rag and "narration" in tasks_with_rag
    finally:
        rag_hook.set_store(None)


async def test_campaign_scoped_lore(db, mock_router, tmp_path):
    """전역 lore는 모두에게, c<id> 폴더 lore는 그 캠페인에서만 검색된다."""
    lore = tmp_path / "lore"
    (lore / "c7").mkdir(parents=True)
    (lore / "global.md").write_text("# 공용\n## 대륙\n에테르 대륙은 모두가 아는 땅이다.", encoding="utf-8")
    (lore / "c7" / "secret.md").write_text("# 비밀\n## 숨은 금고\n7번 캠페인에만 있는 비밀 금고.", encoding="utf-8")
    cfg = RagConfig(sources=[str(lore)], min_score=0.02, top_k=5)
    s = RagStore(db, mock_router, cfg)
    await s.sync()
    # 전역 검색(campaign None): 전역만
    hits = await s.search("비밀 금고", campaign_id=None)
    assert all("c7" not in h.source for h in hits)
    # 캠페인 7: 전역 + c7
    hits7 = await s.search("비밀 금고", campaign_id=7)
    assert any("c7" in h.source for h in hits7)
    # 다른 캠페인 3: c7 문서 안 보임
    hits3 = await s.search("비밀 금고", campaign_id=3)
    assert all("c7" not in h.source for h in hits3)


async def test_no_store_returns_empty():
    rag_hook.set_store(None)
    assert await rag_hook.retrieve_context("질의", 1) == ""
    assert (await rag_hook.resync())["enabled"] is False
