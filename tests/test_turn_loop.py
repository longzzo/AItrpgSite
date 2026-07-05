"""DM 턴 루프 완주 검증 (LLM은 mock) — 공격/차단/아이템/경험치/사망/컨텍스트 재주입."""

import json

import pytest

from app.config import GameConfig
from app.engine.turn_loop import TurnEngine, TurnError, new_session_state
from app.rules.dice import DiceEngine
from tests.conftest import make_character


@pytest.fixture
def setup(repos, rules, mock_router):
    """캠페인+캐릭터+세션+엔진 묶음."""
    character = make_character(repos, rules)
    state = new_session_state(rules)
    session_id = repos.sessions.create(character["campaign_id"], character["id"], "테스트", state)
    engine = TurnEngine(repos, rules, mock_router, GameConfig(), DiceEngine(seed=1234))
    return engine, repos, session_id, character


async def test_attack_turn_completes(setup):
    engine, repos, session_id, character = setup
    result = await engine.run_turn(session_id, "고블린을 공격한다")

    assert not result.blocked
    assert result.intent["action_type"] == "attack"
    assert result.mechanics["type"] == "attack"
    assert result.mechanics["rolls"], "주사위 기록이 있어야 함"
    assert result.narration  # DM 서사 존재
    # 턴 로그 저장 확인
    log = repos.turns.recent(session_id, 10)
    assert len(log) == 1 and log[0]["turn_no"] == 1
    assert log[0]["player_input"] == "고블린을 공격한다"
    # 상태 일관성: 명중이면 고블린 HP 감소, 아니면 유지
    session = repos.sessions.get(session_id)
    goblin = session["state"]["entities"][0]
    hit = result.mechanics["rolls"][0]["hit"]
    if hit:
        assert goblin["hp"] < goblin["max_hp"]
    else:
        assert goblin["hp"] == goblin["max_hp"]


async def test_impossible_action_blocked(setup):
    engine, repos, session_id, _ = setup
    result = await engine.run_turn(session_id, "하늘을 날아서 달까지 간다")
    assert result.blocked
    assert result.mechanics["type"] == "blocked"
    assert result.narration  # 차단 사유도 DM이 서술
    log = repos.turns.recent(session_id, 10)
    assert len(log) == 1 and log[0]["mechanics"]["type"] == "blocked"


async def test_input_validation(setup):
    engine, _, session_id, _ = setup
    with pytest.raises(TurnError):
        await engine.run_turn(session_id, "   ")
    with pytest.raises(TurnError):
        await engine.run_turn(session_id, "가" * 3000)
    with pytest.raises(TurnError):
        await engine.run_turn(99999, "존재하지 않는 세션")


async def test_item_use_heals_and_consumes(setup, mock_router):
    engine, repos, session_id, character = setup
    repos.characters.update_state(character["id"], hp=3)  # 다친 상태로 시작
    mock_router.mock.enqueue(json.dumps({"feasible": "yes", "reason": "", "requires_roll": False}))
    mock_router.mock.enqueue(json.dumps({
        "action_type": "item_use", "target": None, "ability": None,
        "weapon": None, "needs_roll": False, "difficulty": "easy",
    }))
    result = await engine.run_turn(session_id, "치유 물약을 마신다")
    after = repos.characters.get(character["id"])
    assert after["hp"] > 3, "물약으로 회복해야 함"
    assert all(i["name"] != "치유 물약" for i in after["inventory"]), "물약은 소모돼야 함"
    assert result.mechanics["type"] == "item_use"


async def test_kill_awards_xp(setup):
    engine, repos, session_id, character = setup
    # 반격 변수를 제거하고(비적대) 고블린을 빈사로 — 명중 즉시 처치되게
    session = repos.sessions.get(session_id)
    session["state"]["entities"][0].update(hp=1, hostile=False)
    repos.sessions.update_state(session_id, session["state"])

    killed = False
    for _ in range(20):  # 명중할 때까지 (mock 의도는 매 턴 attack)
        result = await engine.run_turn(session_id, "고블린을 공격한다")
        if result.state_delta.get("entity_damage", {}).get("killed"):
            killed = True
            break
    assert killed, "20턴 안에 처치돼야 함"
    after = repos.characters.get(character["id"])
    assert after["xp"] == 50  # CR 0.25 → XP 50
    session = repos.sessions.get(session_id)
    assert session["state"]["entities"][0]["alive"] is False


async def test_dead_character_cannot_act(setup):
    engine, repos, session_id, character = setup
    # 서버 계산 경로로 사망 처리
    char = repos.characters.get(character["id"])
    state = repos.sessions.get(session_id)["state"]
    engine._apply_delta(char, state, {"player_damage": {"damage": 999, "by": "goblin"}})
    after = repos.characters.get(character["id"])
    assert after["hp"] == 0 and after["alive"] is False
    # 죽은 캐릭터의 행동은 규칙 기반 개연성 검사에서 차단
    result = await engine.run_turn(session_id, "고블린을 공격한다")
    assert result.blocked


async def test_context_reinjection(setup, mock_router):
    """이전 턴 기록이 다음 턴 DM 프롬프트에 재주입되는지 (기억)."""
    engine, _, session_id, _ = setup
    await engine.run_turn(session_id, "주변을 조심스럽게 살핀다")
    mock_router.mock.calls.clear()
    await engine.run_turn(session_id, "고블린에게 말을 건다")
    narration_call = mock_router.mock.calls[-1]  # 마지막 호출이 서사
    joined = "\n".join(m.content for m in narration_call)
    assert "최근 진행" in joined and "주변을 조심스럽게 살핀다" in joined


async def test_levelup_via_xp(setup, rules):
    engine, repos, session_id, character = setup
    char = repos.characters.get(character["id"])
    state = repos.sessions.get(session_id)["state"]
    engine._apply_delta(char, state, {"xp_gain": 300})  # 레벨 2 문턱
    after = repos.characters.get(character["id"])
    assert after["level"] == 2
    assert after["max_hp"] == rules.hp_at_level(2, rules.ability_modifier(after["abilities"]["CON"]))
