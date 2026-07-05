"""턴 루프 내부/응답 스키마."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

ActionType = Literal["attack", "skill_check", "dialogue", "move", "item_use", "rest", "clarify", "other"]


class Intent(BaseModel):
    """유틸 LLM이 추출하는 행동 의도. 숫자는 힌트일 뿐, 확정은 서버가 한다."""

    action_type: ActionType = "other"
    target: Optional[str] = None
    ability: Optional[str] = None          # STR/DEX/... (없으면 서버가 기본값)
    weapon: Optional[str] = None
    needs_roll: bool = True
    difficulty: str = "medium"             # dc_label (trivial..nearly_impossible)
    clear: bool = True                     # 행동 의도가 명확한가 (아니면 되묻기)
    question: Optional[str] = None         # clear=false일 때 플레이어에게 되물을 질문


class CoherenceVerdict(BaseModel):
    feasible: Literal["yes", "no", "roll"] = "yes"
    reason: str = ""
    requires_roll: bool = True


class TurnResult(BaseModel):
    session_id: int
    turn_no: int
    player_input: str
    blocked: bool = False                  # 개연성 검증에서 차단됨
    clarify: bool = False                  # 의도가 모호해 되묻는 중 (상태 변화 없음)
    question: str = ""                     # 되묻는 질문
    intent: dict[str, Any] = Field(default_factory=dict)
    mechanics: dict[str, Any] = Field(default_factory=dict)
    narration: str = ""
    state_delta: dict[str, Any] = Field(default_factory=dict)
    character: dict[str, Any] = Field(default_factory=dict)   # 턴 종료 후 요약 상태
