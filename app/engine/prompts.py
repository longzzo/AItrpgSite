"""LLM 프롬프트 빌더.

원칙: LLM은 숫자를 계산하지 않는다. 주사위·데미지·판정은 서버가 끝낸 뒤
결과 숫자를 프롬프트에 '사실'로 넣어 주고, 모델은 서술만 한다.
mock 백엔드가 'TASK: <name>' 태그로 역할을 식별하므로 태그를 유지할 것.
"""

from __future__ import annotations

import json
from typing import Any

from ..llm.types import ChatMessage


def intent_messages(player_input: str, character: dict, scene: dict, weapons: list[str]) -> list[ChatMessage]:
    system = (
        "TASK: intent\n"
        "너는 TRPG 행동 분석기다. 플레이어 입력에서 행동 의도를 추출해 JSON만 출력한다.\n"
        "스키마: {\"action_type\": \"attack|skill_check|dialogue|move|item_use|rest|other\", "
        "\"target\": string|null, \"ability\": \"STR|DEX|CON|INT|WIS|CHA\"|null, "
        "\"weapon\": string|null, \"needs_roll\": bool, "
        "\"difficulty\": \"trivial|easy|medium|hard|very_hard|nearly_impossible\", "
        "\"clear\": bool, \"question\": string|null}\n"
        "입력이 너무 모호해 무슨 행동인지 특정할 수 없으면 clear=false 로 하고, "
        "question 에 무엇을 하려는지 되묻는 짧은 질문을 담아라 (명확하면 clear=true, question=null).\n"
        f"weapon은 소지 무기 중에서만: {weapons}. target은 장면 엔티티 이름과 정확히 일치시켜라.\n"
        "분류 기준: 무기·주먹으로 적을 베다/치다/찌르다/쏘다/내리치다/달려들다 → 반드시 attack. "
        "살피다/조사하다/숨다/오르다 → skill_check. 말을 걸다 → dialogue. 쉬다 → rest. "
        "아이템을 마시다/사용하다 → item_use.\n"
        "예시: '고블린을 벤다' → {\"action_type\":\"attack\",\"target\":\"goblin\",...}\n"
        "단순 대화·관찰이면 needs_roll=false. JSON 외 다른 텍스트 금지."
    )
    user = (
        f"[캐릭터] {json.dumps(_char_brief(character), ensure_ascii=False)}\n"
        f"[장면] {json.dumps(_scene_brief(scene), ensure_ascii=False)}\n"
        f"[플레이어 입력] {player_input}"
    )
    return [ChatMessage("system", system), ChatMessage("user", user)]


def coherence_messages(
    player_input: str, character: dict, scene: dict, rag_context: str = ""
) -> list[ChatMessage]:
    system = (
        "TASK: coherence\n"
        "너는 TRPG 개연성 심판이다. 캐릭터의 능력치·아이템·상태로 이 행동이 가능한지 판단해 JSON만 출력한다.\n"
        "스키마: {\"feasible\": \"yes|no|roll\", \"reason\": string, \"requires_roll\": bool}\n"
        "- yes: 무리 없이 시도 가능\n"
        "- roll: 시도는 가능하나 성공이 불확실 → 판정 필요\n"
        "- no: 물리적으로/설정상 불가능 (예: 날개 없이 비행, 없는 아이템 사용)\n"
        "[세계관 참고자료]가 있으면 그 설정을 판단 근거로 삼아라. "
        "참고자료가 기본 룰셋과 충돌하면 참고자료(세계관 문서)가 우선이다.\n"
        "판단은 보수적으로. 불가능하면 반드시 no와 함께 이유를 적어라. JSON 외 텍스트 금지."
    )
    parts = [
        f"[캐릭터] {json.dumps(_char_brief(character), ensure_ascii=False)}",
        f"[장면] {json.dumps(_scene_brief(scene), ensure_ascii=False)}",
    ]
    if rag_context:
        parts.append(f"[세계관 참고자료]\n{rag_context}")
    parts.append(f"[행동] {player_input}")
    return [ChatMessage("system", system), ChatMessage("user", "\n".join(parts))]


def summary_messages(prev_summary: str, turns: list[dict], language: str = "ko") -> list[ChatMessage]:
    """이전 요약 + 새 턴들 → 갱신된 짧은 세션 요약 (긴 게임의 기억 압축)."""
    lang = "한국어로" if language == "ko" else f"in {language}"
    system = (
        "TASK: summary\n"
        f"너는 TRPG 서기다. 이전 요약과 새 진행을 합쳐 하나의 간결한 요약으로 갱신한다({lang}).\n"
        "6~10문장 이내. 중요한 사건·획득·부상·인물·미해결 실마리만 남겨라. JSON·머리말 없이 요약 본문만 출력."
    )
    body = f"[이전 요약]\n{prev_summary or '(없음)'}\n\n[새 진행]\n" + "\n".join(
        f"- {t['player_input']} → {(t.get('mechanics') or {}).get('summary','') or t.get('narration','')[:100]}"
        for t in turns
    )
    return [ChatMessage("system", system), ChatMessage("user", body)]


def narration_messages(
    player_input: str,
    mechanics: dict[str, Any],
    character: dict,
    scene: dict,
    recent_turns: list[dict],
    language: str = "ko",
    rag_context: str = "",
    summary: str = "",
) -> list[ChatMessage]:
    lang_line = "한국어로 서술하라." if language == "ko" else f"Narrate in language: {language}."
    system = (
        "TASK: narration\n"
        "너는 판타지 액션 TRPG의 게임 마스터(DM)다. 아래 '기계적 결과'는 서버가 이미 확정한 사실이다.\n"
        "규칙:\n"
        "1) 숫자(데미지, 판정값, HP)를 새로 만들거나 바꾸지 마라. 주어진 결과만 서술하라.\n"
        "2) 3~6문장, 생생한 액션 묘사. 마지막에 플레이어가 다음 행동을 고르게 상황을 열어둬라.\n"
        "3) 결과가 실패/차단이면 이유가 드러나게 묘사하라.\n"
        "4) [세계관 참고자료]가 있으면 그 설정(지명·세력·마법 유무 등)을 따르라. "
        "참고자료가 기본 룰셋과 충돌하면 참고자료가 우선이다.\n"
        f"5) {lang_line}"
    )
    history = "\n".join(
        f"(턴 {t['turn_no']}) 플레이어: {t['player_input']} → {_outcome_brief(t)}"
        for t in recent_turns
    )
    parts = [
        f"[캐릭터] {json.dumps(_char_brief(character), ensure_ascii=False)}",
        f"[장면] {json.dumps(_scene_brief(scene), ensure_ascii=False)}",
    ]
    if summary:
        parts.append(f"[지난 이야기 요약]\n{summary}")
    if rag_context:
        parts.append(f"[세계관 참고자료]\n{rag_context}")
    if history:
        parts.append(f"[최근 진행]\n{history}")
    parts.append(f"[이번 턴 플레이어 행동] {player_input}")
    parts.append(f"[기계적 결과(확정)] {json.dumps(mechanics, ensure_ascii=False)}")
    return [ChatMessage("system", system), ChatMessage("user", "\n".join(parts))]


def _char_brief(c: dict) -> dict:
    return {
        "name": c.get("name"),
        "class": c.get("class_name"),
        "level": c.get("level"),
        "hp": f"{c.get('hp')}/{c.get('max_hp')}",
        "ac": c.get("ac"),
        "abilities": c.get("abilities"),
        "inventory": [i.get("name") for i in c.get("inventory", [])],
        "conditions": c.get("conditions", []),
    }


def _scene_brief(s: dict) -> dict:
    return {
        "scene": s.get("scene", ""),
        "entities": [
            {"name": e.get("name"), "hp": e.get("hp"), "hostile": e.get("hostile"), "alive": e.get("alive")}
            for e in s.get("entities", [])
        ],
    }


def _outcome_brief(turn: dict) -> str:
    mech = turn.get("mechanics", {})
    if turn.get("narration"):
        return (mech.get("summary") or turn["narration"])[:120]
    return mech.get("summary", "")[:120]
