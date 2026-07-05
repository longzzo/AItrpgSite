"""저작 모드 프롬프트 빌더.

mock 백엔드가 'TASK: <name>' 태그로 응답을 고르므로 태그를 유지할 것.
모델은 항상 '전체 초안'을 JSON으로 반환한다 — 부분 병합보다 안전하고,
사용자가 UI에서 섹션별로 수정·확정하는 흐름과 맞는다.
"""

from __future__ import annotations

import json

from ..llm.types import ChatMessage

WORLD_SECTIONS = ["tone", "geography", "factions", "history", "magic", "npcs"]
WORLD_SECTION_LABELS = {
    "tone": "톤·분위기",
    "geography": "지리",
    "factions": "세력",
    "history": "역사",
    "magic": "마법 체계",
    "npcs": "주요 NPC",
}


def world_messages(history: list[dict], draft: dict, user_message: str) -> list[ChatMessage]:
    system = (
        "TASK: authoring_world\n"
        "너는 TRPG 세계관 공동 저작자다. 사용자와 대화하며 세계관 문서 초안을 다듬는다.\n"
        f"섹션: {WORLD_SECTIONS} (각각 마크다운, 한국어).\n"
        "규칙:\n"
        "1) 반드시 JSON만 출력: {\"reply\": \"사용자에게 할 말(제안 요지·질문)\", "
        "\"sections\": {섹션명: 마크다운 전문, ...}}\n"
        "2) sections에는 항상 6개 섹션 전체의 최신 전문을 담아라 (수정 없던 섹션은 기존 그대로).\n"
        "3) 사용자가 특정 섹션만 언급하면 그 섹션 위주로 고치되 다른 섹션과 모순되지 않게 하라.\n"
        "4) 창작은 구체적으로: 고유명사·수치·관계를 담아라. 밋밋한 일반론 금지.\n"
        "5) 섹션 본문에 '~가 필요합니다', '~를 추가하겠습니다' 같은 메타 서술을 절대 넣지 마라 — "
        "바로 완성된 설정 본문을 써라. 궁금한 점은 reply에서만 물어라.\n"
        "6) 각 섹션은 마크다운 헤딩(#)으로 시작하고 최소 3~6문장 이상의 구체적 내용을 담아라."
    )
    msgs = [ChatMessage("system", system)]
    for m in history[-12:]:  # 최근 대화만 재주입
        msgs.append(ChatMessage(m["role"], m["content"]))
    user = (
        f"[현재 초안] {json.dumps(draft.get('sections', {}), ensure_ascii=False)}\n"
        f"[요청] {user_message}"
    )
    msgs.append(ChatMessage("user", user))
    return msgs


def rules_messages(history: list[dict], draft: dict, user_message: str, parser_help: str) -> list[ChatMessage]:
    system = (
        "TASK: authoring_rules\n"
        "너는 TRPG 룰북 공동 저작자다. 사용자와 대화하며 ruleset.md 전문을 다듬는다.\n"
        "규칙:\n"
        "1) 반드시 JSON만 출력: {\"reply\": \"사용자에게 할 말\", \"ruleset_md\": \"룰셋 마크다운 전문\"}\n"
        "2) ruleset_md는 서버 파서가 읽는다. 아래 형식 규칙을 절대 어기지 마라:\n"
        f"{parser_help}\n"
        "3) 밸런스를 해치는 요청이면 reply에서 근거를 들어 경고하되, 최종 결정은 사용자가 한다.\n"
        "4) 항상 전문(전체 문서)을 반환하라."
    )
    msgs = [ChatMessage("system", system)]
    for m in history[-12:]:
        msgs.append(ChatMessage(m["role"], m["content"]))
    user = (
        f"[현재 룰셋 초안]\n{draft.get('ruleset_md', '')}\n\n"
        f"[요청] {user_message}"
    )
    msgs.append(ChatMessage("user", user))
    return msgs


PARSER_HELP = (
    "- `- key: value` 불릿과 마크다운 표만 데이터로 읽힌다. 표 헤더 이름은 바꾸면 안 된다.\n"
    "- 필수 키: abilities(6종), ability_min, ability_max_player, modifier_formula, max_level, "
    "proficiency_formula, default_hit_die, hp_level1_formula, hp_per_level_formula, hp_min_per_level, "
    "base_ac, ac_cap, crit_on, fumble_on\n"
    "- 필수 표: 레벨/XP(1..max_level 전부), 아이템 티어(common~legendary), 무기(unarmed 포함), "
    "DC 스케일, CR 밸런스\n"
    "- 수식은 + - * // ( ) 와 선언된 변수(score, level, hit_die, con_mod)만 허용"
)


def consistency_messages(lore_text: str, ruleset_text: str) -> list[ChatMessage]:
    system = (
        "TASK: consistency\n"
        "너는 TRPG 설정 검수자다. 세계관 문서와 룰셋 사이의 모순을 찾아 JSON만 출력한다.\n"
        "스키마: {\"warnings\": [{\"severity\": \"high|medium|low\", \"topic\": string, "
        "\"description\": string, \"suggestion\": string}]}\n"
        "예: 세계관에 '비전 마법 없음'인데 룰에 마법사 주문 → high 경고.\n"
        "모순이 없으면 warnings를 빈 배열로. 사소한 스타일 차이는 low로. JSON 외 텍스트 금지."
    )
    user = f"[세계관 문서]\n{lore_text}\n\n[룰셋]\n{ruleset_text}"
    return [ChatMessage("system", system), ChatMessage("user", user)]
