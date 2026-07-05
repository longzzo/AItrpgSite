"""SQLite 연결과 스키마.

설계 노트(확장 대비):
- world_docs.embedding 은 BLOB — 2단계 RAG에서 벡터를 그대로 싣는다.
- sessions.room_id 는 멀티플레이 방 식별자 자리 (지금은 항상 NULL).
- rules 테이블은 저작 모드에서 캠페인별 커스텀 룰 문서를 저장할 자리.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS campaigns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    settings_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS characters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
    name TEXT NOT NULL,
    class_name TEXT NOT NULL DEFAULT 'fighter',
    level INTEGER NOT NULL DEFAULT 1,
    xp INTEGER NOT NULL DEFAULT 0,
    abilities_json TEXT NOT NULL,
    hp INTEGER NOT NULL,
    max_hp INTEGER NOT NULL,
    ac INTEGER NOT NULL,
    inventory_json TEXT NOT NULL DEFAULT '[]',
    conditions_json TEXT NOT NULL DEFAULT '[]',
    alive INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
    character_id INTEGER NOT NULL REFERENCES characters(id),
    title TEXT NOT NULL DEFAULT '',
    state_json TEXT NOT NULL DEFAULT '{}',
    room_id TEXT,                 -- 멀티플레이 확장 자리 (현재 미사용)
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS turn_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    turn_no INTEGER NOT NULL,
    player_input TEXT NOT NULL,
    intent_json TEXT NOT NULL DEFAULT '{}',
    mechanics_json TEXT NOT NULL DEFAULT '{}',
    narration TEXT NOT NULL DEFAULT '',
    state_delta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_turn_log_session ON turn_log(session_id, turn_no);

CREATE TABLE IF NOT EXISTS world_docs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER NOT NULL REFERENCES campaigns(id),
    doc_type TEXT NOT NULL DEFAULT 'lore',   -- lore | npc | location | rulebook ...
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    embedding BLOB,               -- RAG 확장 자리: 벡터 직렬화 저장
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id INTEGER REFERENCES campaigns(id),  -- NULL이면 전역 룰
    name TEXT NOT NULL,
    content TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

-- RAG 색인 (2단계): 파일 기반 문서를 청크 단위로 임베딩해 저장
CREATE TABLE IF NOT EXISTS rag_docs (
    source TEXT PRIMARY KEY,      -- 프로젝트 루트 기준 상대경로
    mtime REAL NOT NULL,
    embed_model TEXT NOT NULL,
    chunk_count INTEGER NOT NULL,
    indexed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rag_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL REFERENCES rag_docs(source) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    title TEXT NOT NULL,          -- "문서명 > 섹션" 표시용
    content TEXT NOT NULL,
    embedding BLOB NOT NULL,      -- float32 배열 직렬화
    campaign_id INTEGER           -- 캠페인 전용 lore면 그 id, 전역이면 NULL
);
CREATE INDEX IF NOT EXISTS idx_rag_chunks_source ON rag_chunks(source);

-- 저작 모드 세션 (2단계): AI와의 공동 저작 대화 + 현재 초안
CREATE TABLE IF NOT EXISTS authoring_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,           -- world | rules
    title TEXT NOT NULL DEFAULT '',
    messages_json TEXT NOT NULL DEFAULT '[]',
    draft_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'active',   -- active | saved
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 멀티플레이 파티 (3단계): 세션(방)에 참가한 플레이어↔캐릭터 바인딩
CREATE TABLE IF NOT EXISTS session_players (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    character_id INTEGER NOT NULL REFERENCES characters(id),
    player_name TEXT NOT NULL,
    client_token TEXT NOT NULL,   -- 재접속 복구용 (브라우저 localStorage 보관)
    joined_at TEXT NOT NULL,
    UNIQUE(session_id, character_id)
);
CREATE INDEX IF NOT EXISTS idx_session_players ON session_players(session_id);

-- 로그인 계정 (친구 서버): 비밀번호는 PBKDF2 해시로만 저장
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,        -- 소문자 정규화 저장
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

-- 로그인 세션: 쿠키에는 원본 토큰, DB에는 sha256 해시만 저장
CREATE TABLE IF NOT EXISTS auth_sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    last_seen TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id);

-- 삽화 (3단계): 턴별 이미지 생성 기록
CREATE TABLE IF NOT EXISTS turn_images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    turn_no INTEGER NOT NULL,
    trigger TEXT NOT NULL DEFAULT '',        -- scene|combat|kill|interval
    prompt TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',  -- pending|generating|done|failed|unavailable
    path TEXT,                               -- data/images/ 상대 경로
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_turn_images ON turn_images(session_id, turn_no);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    """단일 연결 + RLock 직렬화. 이 규모(단일 플레이어 턴제)에는 충분하다."""

    def __init__(self, path: str | Path):
        p = Path(path)
        if str(p) != ":memory:":
            p.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(p), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._lock = threading.RLock()
        with self._lock, self._conn:
            self._conn.executescript(SCHEMA)
            self._migrate()

    def _migrate(self) -> None:
        """기존 DB에 나중에 추가된 컬럼을 채운다 (CREATE TABLE IF NOT EXISTS는 컬럼 추가 안 함)."""
        adds = [
            ("characters", "owner_user_id", "INTEGER"),        # 캐릭터 소유자 (로그인 계정)
            ("characters", "race", "TEXT NOT NULL DEFAULT 'human'"),
            ("turn_log", "snapshot_json", "TEXT NOT NULL DEFAULT '{}'"),  # 롤백용 이전 상태
            ("rag_chunks", "campaign_id", "INTEGER"),          # 캠페인 전용 lore (NULL=전역)
        ]
        for table, col, decl in adds:
            cols = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            if col not in cols:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")

    def execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock, self._conn:
            return self._conn.execute(sql, params)

    def query_one(self, sql: str, params: tuple = ()) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    def query_all(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def loads(s: str | None, default: Any) -> Any:
    if not s:
        return default
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return default
