"""로그인/계정 서비스 (친구 서버용).

- 비밀번호: stdlib PBKDF2-HMAC-SHA256 해시 (새 의존성 없음). 평문 저장 안 함.
- 세션: 랜덤 토큰을 쿠키로, DB에는 sha256(token)만 저장.
- 가입: 초대 코드가 있으면 그 코드와 일치해야 가입 가능 (터널로 주소가 새도 아무나 가입 못 함).
"""

from __future__ import annotations

import hashlib
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from ..db.database import Database, utcnow

USERNAME_RE = re.compile(r"^[a-zA-Z0-9가-힣_-]{2,20}$")
PBKDF2_ITERS = 120_000
MAX_FAILED = 5           # 이 횟수 이상 연속 실패하면 잠금
LOCK_WINDOW_S = 300      # 잠금 유지 시간(초)


class AuthError(Exception):
    def __init__(self, message: str, *, status: int = 400):
        super().__init__(message)
        self.status = status


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERS)
    return f"pbkdf2_sha256${PBKDF2_ITERS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt_hex, hash_hex = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters))
        return secrets.compare_digest(dk.hex(), hash_hex)
    except (ValueError, AttributeError):
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AuthService:
    def __init__(self, db: Database, *, invite_code: Optional[str], session_ttl_hours: int):
        self.db = db
        self.invite_code = invite_code
        self.session_ttl = timedelta(hours=session_ttl_hours)
        self._fails: dict[str, list[float]] = {}  # username → 최근 실패 시각들 (무차별 대입 방지)

    # --- 계정 ---

    def user_count(self) -> int:
        return int(self.db.query_one("SELECT COUNT(*) AS n FROM users")["n"])

    def register(self, username: str, password: str, invite_code: str | None) -> dict[str, Any]:
        display = (username or "").strip()
        uname = display.lower()
        if not USERNAME_RE.match(display):
            raise AuthError("아이디는 2~20자, 한글/영문/숫자/_/- 만 가능")
        if len(password or "") < 4:
            raise AuthError("비밀번호는 4자 이상")
        if self.invite_code and (invite_code or "").strip() != self.invite_code:
            raise AuthError("초대 코드가 올바르지 않습니다")
        if self.db.query_one("SELECT 1 FROM users WHERE username=?", (uname,)):
            raise AuthError("이미 사용 중인 아이디입니다", status=409)
        is_admin = 1 if self.user_count() == 0 else 0  # 첫 사용자는 관리자
        cur = self.db.execute(
            "INSERT INTO users (username, display_name, password_hash, is_admin, created_at) VALUES (?,?,?,?,?)",
            (uname, display, hash_password(password), is_admin, utcnow()),
        )
        return {"id": int(cur.lastrowid), "username": uname, "display_name": display, "is_admin": bool(is_admin)}

    def login(self, username: str, password: str) -> dict[str, Any]:
        uname = (username or "").strip().lower()
        self._check_lock(uname)
        row = self.db.query_one("SELECT * FROM users WHERE username=?", (uname,))
        if not row or not verify_password(password or "", row["password_hash"]):
            self._record_fail(uname)
            raise AuthError("아이디 또는 비밀번호가 틀렸습니다", status=401)
        self._fails.pop(uname, None)  # 성공 시 실패 기록 초기화
        return self._public(row)

    def _check_lock(self, uname: str) -> None:
        now = time.monotonic()
        recent = [t for t in self._fails.get(uname, []) if now - t < LOCK_WINDOW_S]
        self._fails[uname] = recent
        if len(recent) >= MAX_FAILED:
            raise AuthError(
                f"로그인 시도가 너무 많습니다. {LOCK_WINDOW_S // 60}분 후 다시 시도하세요.", status=429
            )

    def _record_fail(self, uname: str) -> None:
        self._fails.setdefault(uname, []).append(time.monotonic())

    # --- 세션 ---

    def create_session(self, user_id: int) -> str:
        token = secrets.token_urlsafe(32)
        now = utcnow()
        self.db.execute(
            "INSERT INTO auth_sessions (token_hash, user_id, created_at, last_seen) VALUES (?,?,?,?)",
            (_token_hash(token), user_id, now, now),
        )
        return token

    def user_for_token(self, token: str | None) -> Optional[dict[str, Any]]:
        if not token:
            return None
        row = self.db.query_one(
            """SELECT u.* FROM auth_sessions s JOIN users u ON u.id = s.user_id
               WHERE s.token_hash=?""",
            (_token_hash(token),),
        )
        if not row:
            return None
        # 만료 확인
        sess = self.db.query_one("SELECT created_at FROM auth_sessions WHERE token_hash=?", (_token_hash(token),))
        if sess and self._expired(sess["created_at"]):
            self.delete_session(token)
            return None
        self.db.execute("UPDATE auth_sessions SET last_seen=? WHERE token_hash=?", (utcnow(), _token_hash(token)))
        return self._public(row)

    def delete_session(self, token: str | None) -> None:
        if token:
            self.db.execute("DELETE FROM auth_sessions WHERE token_hash=?", (_token_hash(token),))

    def _expired(self, created_at: str) -> bool:
        try:
            created = datetime.fromisoformat(created_at)
        except ValueError:
            return False
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - created > self.session_ttl

    @staticmethod
    def _public(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"], "username": row["username"],
            "display_name": row["display_name"], "is_admin": bool(row["is_admin"]),
        }
