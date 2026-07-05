"""RAG 벡터 스토어.

- 색인: config rag.sources의 .md 파일들을 청킹 → embedding 역할(로컬 Ollama
  전용 임베딩 모델, 없으면 해시 임베딩 폴백)로 임베딩 → rag_chunks(BLOB) 저장.
  mtime 기반 증분 색인(변경된 파일만 재색인, 삭제된 파일은 정리).
- 검색: 질의 임베딩 → 순수 파이썬 코사인 top-k. 문서 수백 개 규모에는 충분하며
  외부 벡터 DB 의존성이 없다. (규모가 커지면 sqlite-vec으로 교체할 자리)
"""

from __future__ import annotations

import logging
import math
import re
import struct
from dataclasses import dataclass
from pathlib import Path

from ..config import PROJECT_ROOT, RagConfig
from ..db.database import Database, utcnow
from ..llm.router import LLMRouter
from .chunker import chunk_markdown

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[a-zA-Z가-힣0-9]+")


def _lexical_features(text: str) -> set[str]:
    """토큰 + 한글 바이그램 피처 — 조사 변형("무기"↔"무기를")에 강한 어휘 매칭."""
    feats: set[str] = set()
    for tok in _TOKEN_RE.findall(text.casefold()):
        feats.add(tok)
        if len(tok) >= 2:
            feats.update(tok[i : i + 2] for i in range(len(tok) - 1))
    return feats


def lexical_overlap(query_feats: set[str], text: str) -> float:
    """질의 피처가 본문에 얼마나 덮이는지 (0~1, overlap coefficient)."""
    if not query_feats:
        return 0.0
    doc_feats = _lexical_features(text)
    return len(query_feats & doc_feats) / len(query_feats)


def pack_vector(vec: list[float]) -> bytes:
    return struct.pack(f"{len(vec)}f", *vec)


def unpack_vector(blob: bytes) -> list[float]:
    n = len(blob) // 4
    return list(struct.unpack(f"{n}f", blob))


def cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


@dataclass
class Hit:
    source: str
    title: str
    content: str
    score: float


class RagStore:
    def __init__(self, db: Database, router: LLMRouter, cfg: RagConfig):
        self.db = db
        self.router = router
        self.cfg = cfg

    @property
    def _uses_nomic_prefix(self) -> bool:
        r = self.router.resolved.get("embedding")
        return bool(r and "nomic" in r.model.lower())

    @property
    def embed_model(self) -> str:
        r = self.router.resolved.get("embedding")
        if not r:
            return "none"
        # 프리픽스 스킴이 바뀌면 재색인되도록 식별자에 포함
        suffix = "#p1" if self._uses_nomic_prefix else ""
        return f"{r.backend_name}/{r.model}{suffix}"

    async def _embed_docs(self, texts: list[str]) -> list[list[float]]:
        if self._uses_nomic_prefix:
            texts = [f"search_document: {t}" for t in texts]
        return await self.router.embed(texts)

    async def _embed_query(self, text: str) -> list[float]:
        if self._uses_nomic_prefix:
            text = f"search_query: {text}"
        return (await self.router.embed([text]))[0]

    # --- 색인 ---

    def _discover_files(self) -> list[Path]:
        files: list[Path] = []
        for src in self.cfg.resolved_sources():
            if src.is_dir():
                files.extend(sorted(src.glob("**/*.md")))
            elif src.is_file() and src.suffix == ".md":
                files.append(src)
        return files

    async def sync(self) -> dict:
        """변경분만 재색인. 반환: 통계(색인/유지/삭제 수)."""
        if not self.cfg.enabled:
            return {"enabled": False}
        files = self._discover_files()
        seen: set[str] = set()
        indexed = kept = 0
        for path in files:
            source = self._source_key(path)
            seen.add(source)
            mtime = path.stat().st_mtime
            row = self.db.query_one(
                "SELECT mtime, embed_model FROM rag_docs WHERE source=?", (source,)
            )
            if row and abs(row["mtime"] - mtime) < 1e-6 and row["embed_model"] == self.embed_model:
                kept += 1
                continue
            await self._index_file(path, source, mtime)
            indexed += 1

        # 사라진 파일 정리
        removed = 0
        for row in self.db.query_all("SELECT source FROM rag_docs"):
            if row["source"] not in seen:
                self.db.execute("DELETE FROM rag_chunks WHERE source=?", (row["source"],))
                self.db.execute("DELETE FROM rag_docs WHERE source=?", (row["source"],))
                removed += 1

        total = self.db.query_one("SELECT COUNT(*) AS n FROM rag_chunks")["n"]
        stats = {
            "enabled": True, "files": len(files), "indexed": indexed,
            "kept": kept, "removed": removed, "chunks": total, "embed_model": self.embed_model,
        }
        logger.info("RAG sync: %s", stats)
        return stats

    async def _index_file(self, path: Path, source: str, mtime: float) -> None:
        text = path.read_text(encoding="utf-8-sig")
        chunks = chunk_markdown(text, doc_title=path.stem, max_chars=self.cfg.chunk_chars)
        vectors = await self._embed_docs([f"{c.title}\n{c.content}" for c in chunks]) if chunks else []
        # FK(rag_chunks→rag_docs) 순서: 문서 행 먼저. OR REPLACE는 기존 청크를 CASCADE로 정리한다.
        self.db.execute(
            "INSERT OR REPLACE INTO rag_docs (source, mtime, embed_model, chunk_count, indexed_at) VALUES (?,?,?,?,?)",
            (source, mtime, self.embed_model, len(chunks), utcnow()),
        )
        campaign_id = self._campaign_of(source)  # data/lore/c<id>/... → 캠페인 전용
        self.db.execute("DELETE FROM rag_chunks WHERE source=?", (source,))
        for i, (chunk, vec) in enumerate(zip(chunks, vectors)):
            self.db.execute(
                "INSERT INTO rag_chunks (source, chunk_index, title, content, embedding, campaign_id) VALUES (?,?,?,?,?,?)",
                (source, i, chunk.title, chunk.content, pack_vector(vec), campaign_id),
            )
        logger.info("RAG 색인: %s (%d청크)", source, len(chunks))

    @staticmethod
    def _source_key(path: Path) -> str:
        try:
            return path.resolve().relative_to(PROJECT_ROOT).as_posix()
        except ValueError:
            return path.resolve().as_posix()

    @staticmethod
    def _campaign_of(source: str) -> int | None:
        """경로에 /c<id>/ 세그먼트가 있으면 그 캠페인 전용, 아니면 전역(None)."""
        for seg in source.split("/"):
            if re.fullmatch(r"c\d+", seg):
                return int(seg[1:])
        return None

    # --- 검색 ---

    async def search(self, query: str, top_k: int | None = None, campaign_id: int | None = None) -> list[Hit]:
        if not self.cfg.enabled or not query.strip():
            return []
        k = top_k or self.cfg.top_k
        try:
            qvec = await self._embed_query(query)
        except Exception as e:
            logger.warning("질의 임베딩 실패 → RAG 생략: %s", e)
            return []
        qfeats = _lexical_features(query)
        w = self.cfg.lexical_weight
        # 전역 문서 + (지정 시) 해당 캠페인 전용 문서만
        if campaign_id is None:
            rows = self.db.query_all(
                "SELECT source, title, content, embedding FROM rag_chunks WHERE campaign_id IS NULL"
            )
        else:
            rows = self.db.query_all(
                "SELECT source, title, content, embedding FROM rag_chunks WHERE campaign_id IS NULL OR campaign_id=?",
                (campaign_id,),
            )
        scored = [
            Hit(
                source=r["source"], title=r["title"], content=r["content"],
                score=(1 - w) * cosine(qvec, unpack_vector(r["embedding"]))
                + w * lexical_overlap(qfeats, f"{r['title']}\n{r['content']}"),
            )
            for r in rows
        ]
        scored.sort(key=lambda h: h.score, reverse=True)
        return [h for h in scored[:k] if h.score >= self.cfg.min_score]

    async def retrieve_context(self, query: str, top_k: int | None = None, campaign_id: int | None = None) -> str:
        """턴 루프/저작에 주입할 참고자료 문자열. 없으면 ''."""
        hits = await self.search(query, top_k, campaign_id)
        if not hits:
            return ""
        parts = [f"[{h.title}] (관련도 {h.score:.2f})\n{h.content}" for h in hits]
        return "\n---\n".join(parts)
