"""개연성 검증 — 규칙 기반 차단 + LLM 판정(mock) + 실패 폴백."""

import json

from app.engine.coherence import check_coherence, rule_based_check


def _char(**over):
    base = {
        "alive": True, "hp": 10, "max_hp": 10,
        "abilities": {"STR": 14, "DEX": 12, "CON": 12, "INT": 10, "WIS": 10, "CHA": 8},
        "inventory": [{"name": "longsword"}, {"name": "치유 물약"}],
        "conditions": [],
    }
    base.update(over)
    return base


def test_dead_character_blocked():
    v = rule_based_check("검을 휘두른다", _char(alive=False, hp=0))
    assert v is not None and v.feasible == "no"


def test_missing_item_blocked():
    v = rule_based_check("성검을 사용해서 문을 부순다", _char())
    assert v is not None and v.feasible == "no"
    assert "성검" in v.reason


def test_owned_item_allowed():
    # 부분 일치("물약" ⊂ "치유 물약")는 통과해야 한다
    assert rule_based_check("물약을 사용한다", _char()) is None
    assert rule_based_check("고블린을 공격한다", _char()) is None


async def test_llm_verdict_no_blocks(mock_router):
    mock_router.mock.enqueue(json.dumps(
        {"feasible": "no", "reason": "날개가 없어 비행 불가", "requires_roll": False}, ensure_ascii=False
    ))
    v = await check_coherence(mock_router, "하늘을 난다", _char(), {"scene": "", "entities": []})
    assert v.feasible == "no" and "비행" in v.reason


async def test_llm_default_heuristic_blocks_impossible(mock_router):
    # 스크립트 없이 mock 기본 휴리스틱: '하늘을 날' 포함 → no
    v = await check_coherence(mock_router, "하늘을 날아서 달까지 간다", _char(), {"scene": "", "entities": []})
    assert v.feasible == "no"


async def test_llm_garbage_falls_back_to_roll(mock_router):
    mock_router.mock.enqueue("JSON이 아닌 아무 말")
    v = await check_coherence(mock_router, "바위를 들어올린다", _char(), {"scene": "", "entities": []})
    assert v.feasible == "roll" and v.requires_roll  # 검증기 죽어도 게임은 계속
