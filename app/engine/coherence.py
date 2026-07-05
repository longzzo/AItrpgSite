"""개연성(coherence) 검증.

1) 규칙 기반 사전 검사 — LLM 없이 확정 가능한 위반(사망 상태, 미소지 아이템 등)
2) 유틸 LLM 판정 — 능력치·상태 대비 행동 실행 가능성 (yes / roll / no)
LLM이 죽어 있으면 보수적으로 '판정 필요(roll)'로 통과시킨다 — 게임이 멈추면 안 된다.
"""

from __future__ import annotations

import logging
import re

from ..llm.router import LLMRouter
from ..llm.types import extract_json
from .prompts import coherence_messages
from .schemas import CoherenceVerdict

logger = logging.getLogger(__name__)


def rule_based_check(player_input: str, character: dict) -> CoherenceVerdict | None:
    """LLM 없이 확정 가능한 차단 사유가 있으면 verdict 반환, 없으면 None."""
    if not character.get("alive", True) or character.get("hp", 1) <= 0:
        return CoherenceVerdict(feasible="no", reason="캐릭터가 행동 불능 상태(사망/기절)다.", requires_roll=False)

    # "X를 사용/장착" 패턴에서 명시적 아이템 사용 감지 → 인벤토리 대조
    # 명사는 non-greedy + 조사(을/를) 필수 — 조사가 명사에 붙어 캡처되는 것을 방지
    m = re.search(r"([\w가-힣]+?)(?:을|를)\s*(?:사용|장착|꺼내|마신|마셔)", player_input)
    if m:
        item_name = m.group(1)
        inventory_names = {str(i.get("name", "")) for i in character.get("inventory", [])}
        generic = {"무기", "검", "칼", "활", "방패", "물", "것", "힘"}
        if item_name not in generic and inventory_names and item_name not in inventory_names:
            partial = any(item_name in n or n in item_name for n in inventory_names)
            if not partial:
                return CoherenceVerdict(
                    feasible="no",
                    reason=f"'{item_name}'은(는) 인벤토리에 없다. 소지품: {sorted(inventory_names)}",
                    requires_roll=False,
                )
    return None


async def llm_check(
    router: LLMRouter, player_input: str, character: dict, scene: dict, rag_context: str = ""
) -> CoherenceVerdict:
    try:
        result = await router.chat(
            "util",
            coherence_messages(player_input, character, scene, rag_context),
            temperature=0.1,
            max_tokens=600,
        )
        data = extract_json(result.text)
        return CoherenceVerdict.model_validate(data)
    except Exception as e:
        logger.warning("개연성 LLM 판정 실패 → 'roll'로 폴백: %s", e)
        return CoherenceVerdict(feasible="roll", reason="판정 필요(검증기 응답 없음)", requires_roll=True)


async def check_coherence(
    router: LLMRouter, player_input: str, character: dict, scene: dict, rag_context: str = ""
) -> CoherenceVerdict:
    verdict = rule_based_check(player_input, character)
    if verdict is not None:
        return verdict
    return await llm_check(router, player_input, character, scene, rag_context)
