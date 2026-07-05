import pytest

from app.rules.engine import RuleViolation
from app.rules.parser import safe_eval


def test_safe_eval_whitelist():
    assert safe_eval("(score - 10) // 2", {"score": 15}) == 2
    assert safe_eval("(score - 10) // 2", {"score": 8}) == -1
    with pytest.raises(ValueError):
        safe_eval("__import__('os')", {})
    with pytest.raises(ValueError):
        safe_eval("score ** 2", {"score": 3})
    with pytest.raises(ValueError):
        safe_eval("unknown_var + 1", {})


def test_modifier_formula(rules):
    assert rules.ability_modifier(10) == 0
    assert rules.ability_modifier(20) == 5
    assert rules.ability_modifier(3) == -4
    assert rules.ability_modifier(15) == 2


def test_ability_validation_cap(rules):
    ok = {"STR": 15, "DEX": 14, "CON": 13, "INT": 12, "WIS": 10, "CHA": 8}
    rules.validate_abilities(ok)  # 통과
    with pytest.raises(RuleViolation):  # 상한 20 초과
        rules.validate_abilities({**ok, "STR": 22})
    with pytest.raises(RuleViolation):  # 하한 3 미만
        rules.validate_abilities({**ok, "CHA": 2})
    with pytest.raises(RuleViolation):  # 능력치 누락
        rules.validate_abilities({k: v for k, v in ok.items() if k != "WIS"})
    with pytest.raises(RuleViolation):  # 정수 아님
        rules.validate_abilities({**ok, "STR": 15.5})


def test_proficiency_and_levels(rules):
    assert rules.proficiency_bonus(1) == 2
    assert rules.proficiency_bonus(5) == 3
    assert rules.proficiency_bonus(20) == 6
    assert rules.level_for_xp(0) == 1
    assert rules.level_for_xp(299) == 1
    assert rules.level_for_xp(300) == 2
    assert rules.level_for_xp(355000) == 20
    assert rules.level_for_xp(999999) == 20


def test_apply_xp_levelup_and_hp(rules):
    # con_mod +2, hit_die 10 → 1레벨 12, 레벨당 +8
    assert rules.hp_at_level(1, con_mod=2) == 12
    assert rules.hp_at_level(2, con_mod=2) == 20
    r = rules.apply_xp(current_xp=250, current_level=1, gained=100, con_mod=2)
    assert r["level"] == 2 and r["leveled_up"] and r["new_max_hp"] == 20
    r = rules.apply_xp(current_xp=0, current_level=1, gained=50, con_mod=2)
    assert r["level"] == 1 and not r["leveled_up"]


def test_item_tier_gating(rules):
    rules.check_equip("common", level=1)
    rules.check_equip("rare", level=7)
    with pytest.raises(RuleViolation):  # 레벨 미달
        rules.check_equip("rare", level=6)
    with pytest.raises(RuleViolation):  # 전설: 레벨 미달
        rules.check_equip("legendary", level=10, dm_grant=True)
    with pytest.raises(RuleViolation):  # 전설: 레벨은 되지만 DM 부여 없음 (희귀도 게이팅)
        rules.check_equip("legendary", level=15, dm_grant=False)
    tier = rules.check_equip("legendary", level=15, dm_grant=True)
    assert tier.attack_bonus == 4 and tier.damage_bonus == 4
    with pytest.raises(RuleViolation):
        rules.check_equip("mythic", level=20)  # 존재하지 않는 티어


def test_ac_computation_and_cap(rules):
    assert rules.compute_ac(dex_mod=2, armor_bonus=4) == 16
    assert rules.compute_ac(dex_mod=5, armor_bonus=20) == 25  # ac_cap


def test_dc_scale(rules):
    assert rules.dc_for("easy") == 10
    assert rules.dc_for("medium") == 15
    assert rules.dc_for("nearly_impossible") == 30
    assert rules.dc_for("없는_라벨") == 15  # medium 폴백


def test_cr_table_and_monster_validation(rules):
    g = rules.cr_stats(0.25)
    assert g.xp == 50 and g.ac == 13
    assert rules.cr_stats(11).cr in (10, 12)  # 가장 가까운 행
    assert rules.validate_monster(1, hp=45, ac=13, damage_per_round=11) is None
    assert "HP 과다" in rules.validate_monster(1, hp=200, ac=13, damage_per_round=11)
    assert "AC 과다" in rules.validate_monster(1, hp=45, ac=19, damage_per_round=11)


def test_weapons_loaded(rules):
    assert rules.weapons["longsword"].damage_dice == "1d8"
    assert rules.weapons["greatsword"].two_handed
    assert rules.get_weapon("없는무기").name == "unarmed"
