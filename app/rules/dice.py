"""주사위 엔진. 모든 난수는 서버에서만 굴린다 — LLM은 숫자를 만들지 않는다."""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from typing import Literal, Optional

DICE_RE = re.compile(r"^\s*(\d+)d(\d+)\s*(?:([+-])\s*(\d+))?\s*$", re.IGNORECASE)

Advantage = Literal["none", "advantage", "disadvantage"]


@dataclass
class DiceRoll:
    notation: str
    rolls: list[int]
    modifier: int
    total: int


@dataclass
class D20Check:
    d20: int                    # 채택된 눈
    all_d20: list[int]          # 유리/불리로 굴린 모든 눈
    modifier: int
    total: int
    dc: Optional[int]
    success: Optional[bool]     # dc가 없으면 None
    critical: bool              # 자연 20
    fumble: bool                # 자연 1
    advantage: Advantage = "none"


class DiceEngine:
    def __init__(self, seed: int | None = None):
        self._rng = random.Random(seed)

    def roll(self, notation: str) -> DiceRoll:
        """'2d6+3' 형태를 굴린다. 잘못된 표기는 ValueError."""
        m = DICE_RE.match(notation)
        if not m:
            raise ValueError(f"잘못된 주사위 표기: {notation!r}")
        count, sides = int(m.group(1)), int(m.group(2))
        if not (1 <= count <= 100) or not (1 <= sides <= 1000):
            raise ValueError(f"주사위 범위 초과: {notation!r}")
        sign, num = m.group(3), m.group(4)
        modifier = (1 if sign != "-" else -1) * int(num) if num else 0
        rolls = [self._rng.randint(1, sides) for _ in range(count)]
        return DiceRoll(notation=notation, rolls=rolls, modifier=modifier, total=sum(rolls) + modifier)

    def d20_check(
        self,
        modifier: int = 0,
        dc: Optional[int] = None,
        advantage: Advantage = "none",
        crit_on: int = 20,
        fumble_on: int = 1,
    ) -> D20Check:
        """d20 판정. 유리=2개 중 최대, 불리=2개 중 최소. 크리/펌블은 자연눈 기준."""
        n = 2 if advantage in ("advantage", "disadvantage") else 1
        all_rolls = [self._rng.randint(1, 20) for _ in range(n)]
        picked = max(all_rolls) if advantage == "advantage" else min(all_rolls)
        total = picked + modifier
        critical = picked >= crit_on
        fumble = picked <= fumble_on
        success: Optional[bool] = None
        if dc is not None:
            # 자연 20은 항상 성공, 자연 1은 항상 실패 (d20 관례)
            success = True if critical else False if fumble else total >= dc
        return D20Check(
            d20=picked, all_d20=all_rolls, modifier=modifier, total=total,
            dc=dc, success=success, critical=critical, fumble=fumble, advantage=advantage,
        )

    def damage(self, notation: str, critical: bool = False) -> DiceRoll:
        """데미지 굴림. 크리티컬이면 주사위 개수 2배(수정치는 1배) — double_damage_dice 규칙."""
        m = DICE_RE.match(notation)
        if not m:
            raise ValueError(f"잘못된 주사위 표기: {notation!r}")
        if critical:
            doubled = f"{int(m.group(1)) * 2}d{m.group(2)}"
            if m.group(4):
                doubled += f"{m.group(3) or '+'}{m.group(4)}"
            notation = doubled
        roll = self.roll(notation)
        roll.total = max(1, roll.total)  # 데미지는 최소 1
        return roll
