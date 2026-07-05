"""저작 모드 서비스: 세계 빌더·룰북 빌더·정합성 체크·저장.

흐름: 세션 생성(기존 문서에서 초안 로드) → AI와 대화(전체 초안 갱신)
     → 사용자가 직접 편집(update_draft) → 저장(save).
저장 안전장치:
- 룰북은 저장 전 RulesEngine으로 파싱 검증 — 깨진 룰셋은 저장 거부.
- 기존 ruleset.md는 타임스탬프 백업 후 교체, 런타임 룰 엔진도 핫스왑.
- 저장/import 후 RAG 증분 재색인.
"""

from __future__ import annotations

import logging
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Optional

from ..db.repo import Repos
from ..hooks import rag
from ..llm.router import LLMRouter
from ..llm.types import extract_json
from ..rules.engine import RulesEngine
from .prompts import (
    PARSER_HELP,
    WORLD_SECTIONS,
    consistency_messages,
    rules_messages,
    world_messages,
)

logger = logging.getLogger(__name__)

CATEGORY_RE = re.compile(r"^[a-z0-9_-]{1,40}$")


class AuthoringError(Exception):
    """저작 흐름의 사용자-가시적 오류. API에서 4xx/5xx로 매핑."""

    def __init__(self, message: str, *, status: int = 400):
        super().__init__(message)
        self.status = status


class AuthoringService:
    def __init__(
        self,
        repos: Repos,
        router: LLMRouter,
        rules_path: Path,
        lore_dir: Path,
        on_rules_saved: Optional[Callable[[RulesEngine], None]] = None,
    ):
        self.repos = repos
        self.router = router
        self.rules_path = Path(rules_path)
        self.lore_dir = Path(lore_dir)
        self.on_rules_saved = on_rules_saved

    # --- 세션 수명 ---

    async def create_session(self, kind: str, brief: str = "", title: str = "") -> dict[str, Any]:
        if kind not in ("world", "rules"):
            raise AuthoringError(f"kind는 world|rules 중 하나여야 함: {kind!r}")
        draft = self._initial_draft(kind)
        session_id = self.repos.authoring.create(kind, title or f"{kind} 저작", draft)
        first_message = brief.strip() or (
            "기존 초안을 바탕으로 첫 제안을 만들어줘. 비어 있으면 새로 제안해줘."
        )
        reply = await self._chat_internal(session_id, first_message)
        return {"id": session_id, **reply}

    def _initial_draft(self, kind: str) -> dict:
        """기존 산출물에서 초안을 로드 — 'import 후 확장' 흐름의 기본형."""
        if kind == "world":
            sections = {}
            for name in WORLD_SECTIONS:
                p = self.lore_dir / f"{name}.md"
                sections[name] = p.read_text(encoding="utf-8-sig") if p.exists() else ""
            return {"sections": sections}
        return {"ruleset_md": self.rules_path.read_text(encoding="utf-8-sig")}

    def get_session(self, session_id: int) -> dict[str, Any]:
        row = self.repos.authoring.get(session_id)
        if not row:
            raise AuthoringError(f"저작 세션 없음: {session_id}", status=404)
        return row

    def list_sessions(self) -> list[dict[str, Any]]:
        return self.repos.authoring.list()

    # --- 대화(AI 제안) ---

    async def chat(self, session_id: int, message: str) -> dict[str, Any]:
        message = (message or "").strip()
        if not message:
            raise AuthoringError("메시지가 비어 있음")
        if len(message) > 8000:
            raise AuthoringError("메시지가 너무 김 (최대 8000자)")
        return await self._chat_internal(session_id, message)

    async def _chat_internal(self, session_id: int, message: str) -> dict[str, Any]:
        session = self.get_session(session_id)
        draft, history = session["draft"], session["messages"]

        if session["kind"] == "world":
            msgs = world_messages(history, draft, message)
        else:
            msgs = rules_messages(history, draft, message, PARSER_HELP)
        try:
            result = await self.router.chat("authoring", msgs, temperature=0.7, max_tokens=4096)
            data = extract_json(result.text)
        except Exception as e:
            logger.error("저작 LLM 호출/파싱 실패: %s", e)
            raise AuthoringError(f"AI 제안 생성 실패 — 다시 시도해줘: {e}", status=503)

        reply = str(data.get("reply", "")).strip() or "(응답 없음)"
        new_draft = self._merge_draft(session["kind"], draft, data)

        history = history + [
            {"role": "user", "content": message},
            {"role": "assistant", "content": reply},
        ]
        self.repos.authoring.update(session_id, messages=history, draft=new_draft)
        return {"reply": reply, "draft": new_draft, "kind": session["kind"]}

    def _merge_draft(self, kind: str, old: dict, data: dict) -> dict:
        """모델 응답에서 초안을 갱신. 형식이 어긋난 부분은 기존 값을 유지한다."""
        if kind == "world":
            sections = dict(old.get("sections", {}))
            incoming = data.get("sections")
            if isinstance(incoming, dict):
                for name in WORLD_SECTIONS:
                    v = incoming.get(name)
                    if isinstance(v, str) and v.strip():
                        sections[name] = v
            return {"sections": sections}
        md = data.get("ruleset_md")
        if isinstance(md, str) and md.strip():
            return {"ruleset_md": md}
        return dict(old)

    # --- 직접 편집 ---

    def update_draft(self, session_id: int, draft: dict) -> dict[str, Any]:
        session = self.get_session(session_id)
        if session["kind"] == "world":
            sections = draft.get("sections")
            if not isinstance(sections, dict):
                raise AuthoringError("world 초안은 {sections: {...}} 형식이어야 함")
            unknown = set(sections) - set(WORLD_SECTIONS)
            if unknown:
                raise AuthoringError(f"알 수 없는 섹션: {sorted(unknown)} (허용: {WORLD_SECTIONS})")
            merged = dict(session["draft"].get("sections", {}))
            merged.update({k: str(v) for k, v in sections.items()})
            new_draft = {"sections": merged}
        else:
            md = draft.get("ruleset_md")
            if not isinstance(md, str) or not md.strip():
                raise AuthoringError("rules 초안은 {ruleset_md: string} 형식이어야 함")
            new_draft = {"ruleset_md": md}
        self.repos.authoring.update(session_id, draft=new_draft)
        return new_draft

    # --- 저장 (확정) ---

    async def save(self, session_id: int) -> dict[str, Any]:
        session = self.get_session(session_id)
        if session["kind"] == "world":
            result = self._save_world(session["draft"])
        else:
            result = self._save_rules(session["draft"])
        self.repos.authoring.update(session_id, status="saved")
        result["rag"] = await rag.resync()
        return result

    def _save_world(self, draft: dict) -> dict[str, Any]:
        sections = draft.get("sections", {})
        written: list[str] = []
        self.lore_dir.mkdir(parents=True, exist_ok=True)
        for name in WORLD_SECTIONS:
            content = (sections.get(name) or "").strip()
            if not content:
                continue
            path = self.lore_dir / f"{name}.md"
            path.write_text(content + "\n", encoding="utf-8")
            written.append(str(path))
        if not written:
            raise AuthoringError("저장할 섹션이 없음 — 초안이 비어 있다")
        logger.info("세계관 저장: %d개 파일 (%s)", len(written), self.lore_dir)
        return {"saved": "world", "files": written}

    def _save_rules(self, draft: dict) -> dict[str, Any]:
        md = (draft.get("ruleset_md") or "").strip()
        if not md:
            raise AuthoringError("룰셋 초안이 비어 있음")
        # 1) 임시 파일로 파싱 검증 — 실패하면 저장 자체를 거부
        with tempfile.NamedTemporaryFile(
            "w", suffix=".md", delete=False, encoding="utf-8"
        ) as tmp:
            tmp.write(md + "\n")
            tmp_path = Path(tmp.name)
        try:
            new_engine = RulesEngine(tmp_path)
        except Exception as e:
            raise AuthoringError(f"룰셋 검증 실패 — 저장 거부: {e}") from e
        finally:
            tmp_path.unlink(missing_ok=True)
        # 2) 백업 후 교체
        backup = None
        if self.rules_path.exists():
            backup = self.rules_path.with_suffix(f".md.bak-{time.strftime('%Y%m%d-%H%M%S')}")
            shutil.copy2(self.rules_path, backup)
        self.rules_path.write_text(md + "\n", encoding="utf-8")
        # 3) 런타임 룰 엔진 핫스왑 (재시작 불필요)
        new_engine = RulesEngine(self.rules_path)
        if self.on_rules_saved:
            self.on_rules_saved(new_engine)
        logger.info("룰셋 저장·핫스왑 완료 (백업: %s)", backup)
        return {"saved": "rules", "path": str(self.rules_path), "backup": str(backup) if backup else None}

    # --- 정합성 체크 ---

    async def check_consistency(self, session_id: int | None = None) -> dict[str, Any]:
        """세계관 문서(세션 초안 우선) ↔ 룰셋(세션 초안 우선) 모순 검사."""
        lore_text = ""
        ruleset_text = ""
        if session_id is not None:
            session = self.get_session(session_id)
            if session["kind"] == "world":
                lore_text = self._sections_to_text(session["draft"].get("sections", {}))
            else:
                ruleset_text = session["draft"].get("ruleset_md", "")
        if not lore_text:
            lore_text = self._load_saved_lore() or "(세계관 문서 없음)"
        if not ruleset_text:
            ruleset_text = (
                self.rules_path.read_text(encoding="utf-8-sig")
                if self.rules_path.exists() else "(룰셋 없음)"
            )
        try:
            # 입력을 줄여 첫 토큰 지연 완화 (무료 티어 70B 혼잡 대비), 출력은 JSON 목록뿐
            result = await self.router.chat(
                "authoring",
                consistency_messages(lore_text[:6000], ruleset_text[:6000]),
                temperature=0.2,
                max_tokens=1024,
            )
            data = extract_json(result.text)
        except Exception as e:
            logger.error("정합성 검사 실패: %s", e)
            raise AuthoringError(f"정합성 검사 실패 — 다시 시도해줘: {e}", status=503)
        warnings = data.get("warnings")
        if not isinstance(warnings, list):
            warnings = []
        return {"warnings": warnings}

    def _sections_to_text(self, sections: dict) -> str:
        return "\n\n".join(v for v in sections.values() if isinstance(v, str) and v.strip())

    def _load_saved_lore(self) -> str:
        if not self.lore_dir.exists():
            return ""
        parts = []
        for p in sorted(self.lore_dir.glob("*.md")):
            parts.append(f"<!-- {p.name} -->\n{p.read_text(encoding='utf-8-sig')}")
        return "\n\n".join(parts)

    # --- 기존 문서 import ---

    async def import_document(self, category: str, content: str, campaign_id: int | None = None) -> dict[str, Any]:
        """외부 마크다운을 data/lore/<category>.md 로 들여와 색인한다.

        campaign_id를 주면 data/lore/c<id>/<category>.md 로 저장돼 그 캠페인에서만 검색된다.
        """
        category = (category or "").strip().lower()
        if not CATEGORY_RE.match(category):
            raise AuthoringError(f"카테고리는 소문자/숫자/_/- 1~40자: {category!r}")
        content = (content or "").strip()
        if not content:
            raise AuthoringError("내용이 비어 있음")
        if len(content) > 200_000:
            raise AuthoringError("문서가 너무 큼 (200KB 제한)")
        target_dir = self.lore_dir / f"c{campaign_id}" if campaign_id else self.lore_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / f"{category}.md"
        path.write_text(content + "\n", encoding="utf-8")
        stats = await rag.resync()
        return {"imported": str(path), "campaign_id": campaign_id, "rag": stats}
