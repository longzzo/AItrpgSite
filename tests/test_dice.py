import pytest

from app.rules.dice import DiceEngine


def test_roll_notation_and_range():
    d = DiceEngine(seed=1)
    for _ in range(200):
        r = d.roll("2d6+3")
        assert 5 <= r.total <= 15
        assert len(r.rolls) == 2
        assert all(1 <= x <= 6 for x in r.rolls)


def test_roll_negative_modifier():
    d = DiceEngine(seed=1)
    r = d.roll("1d4-2")
    assert r.modifier == -2
    assert r.total == r.rolls[0] - 2


@pytest.mark.parametrize("bad", ["", "d20", "2d", "abc", "0d6", "2d0", "101d6", "1d2000"])
def test_roll_invalid_notation(bad):
    d = DiceEngine(seed=1)
    with pytest.raises(ValueError):
        d.roll(bad)


def test_d20_check_success_and_bounds():
    d = DiceEngine(seed=7)
    for _ in range(300):
        c = d.d20_check(modifier=3, dc=12)
        assert 1 <= c.d20 <= 20
        assert c.total == c.d20 + 3
        if c.critical:
            assert c.success is True and c.d20 == 20
        elif c.fumble:
            assert c.success is False and c.d20 == 1
        else:
            assert c.success == (c.total >= 12)


def test_advantage_disadvantage_statistics():
    d = DiceEngine(seed=42)
    n = 2000
    adv = sum(d.d20_check(advantage="advantage").d20 for _ in range(n)) / n
    dis = sum(d.d20_check(advantage="disadvantage").d20 for _ in range(n)) / n
    normal = sum(d.d20_check().d20 for _ in range(n)) / n
    assert adv > normal > dis
    # 유리/불리는 두 개를 굴려 최댓값/최솟값 채택
    c = d.d20_check(advantage="advantage")
    assert len(c.all_d20) == 2 and c.d20 == max(c.all_d20)
    c = d.d20_check(advantage="disadvantage")
    assert len(c.all_d20) == 2 and c.d20 == min(c.all_d20)


def test_critical_damage_doubles_dice_not_modifier():
    d = DiceEngine(seed=3)
    normal = d.damage("2d6+3", critical=False)
    assert len(normal.rolls) == 2 and normal.modifier == 3
    crit = d.damage("2d6+3", critical=True)
    assert len(crit.rolls) == 4 and crit.modifier == 3  # 주사위만 2배, 수정치는 1배


def test_damage_minimum_one():
    d = DiceEngine(seed=5)
    for _ in range(100):
        assert d.damage("1d4-10").total >= 1


def test_seed_reproducibility():
    a = [DiceEngine(seed=99).roll("3d8+1").total for _ in range(1)]
    b = [DiceEngine(seed=99).roll("3d8+1").total for _ in range(1)]
    assert a == b
