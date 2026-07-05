"""룰셋 엔진: 파싱된 ruleset.md를 검증하고 게임 규칙 연산을 제공한다.

- 능력치 검증(6종·상한), 수정치, 숙련 보너스
- XP → 레벨, 레벨업 HP
- 아이템 티어 게이팅 (legendary는 레벨 15 + dm_grant)
- 무기 표, DC 스케일, CR 밸런스 표
숫자 계산은 전부 여기서 — LLM은 결과만 서술한다.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .parser import find_table, parse_ruleset_md, safe_eval

REQUIRED_VALUES = [
    "abilities", "ability_min", "ability_max_player", "modifier_formula",
    "max_level", "proficiency_formula", "default_hit_die",
    "hp_level1_formula", "hp_per_level_formula", "hp_min_per_level",
    "base_ac", "ac_cap", "crit_on", "fumble_on",
]


class RuleViolation(Exception):
    """룰 위반(캐릭터 생성/장비 게이팅 등). API에서는 400으로 매핑."""


@dataclass
class ItemTier:
    tier: str
    min_level: int
    attack_bonus: int
    damage_bonus: int
    dm_grant_required: bool


@dataclass
class Weapon:
    name: str
    damage_dice: str
    ability: str
    two_handed: bool


@dataclass
class CRStats:
    cr: float
    xp: int
    hp: int
    ac: int
    attack_bonus: int
    damage_per_round: int
    save_dc: int


class RulesEngine:
    def __init__(self, ruleset_path: str | Path):
        parsed = parse_ruleset_md(ruleset_path)
        v = parsed["values"]
        missing = [k for k in REQUIRED_VALUES if k not in v]
        if missing:
            raise ValueError(f"ruleset.md에 필수 키 누락: {missing}")

        self.abilities: list[str] = [str(a).strip() for a in v["abilities"]]
        if len(self.abilities) != 6:
            raise ValueError(f"능력치는 6종이어야 함: {self.abilities}")
        self.ability_min = int(v["ability_min"])
        self.ability_max_player = int(v["ability_max_player"])
        self.point_buy_budget = int(v.get("point_buy_budget", 27))
        self.max_level = int(v["max_level"])
        self.default_hit_die = int(v["default_hit_die"])
        self.hp_min_per_level = int(v["hp_min_per_level"])
        self.base_ac = int(v["base_ac"])
        self.ac_cap = int(v["ac_cap"])
        self.crit_on = int(v["crit_on"])
        self.fumble_on = int(v["fumble_on"])

        self._modifier_formula = str(v["modifier_formula"])
        self._proficiency_formula = str(v["proficiency_formula"])
        self._hp_level1_formula = str(v["hp_level1_formula"])
        self._hp_per_level_formula = str(v["hp_per_level_formula"])
        # 수식 유효성은 시작 시점에 한 번 검증 (대표값 대입)
        self.ability_modifier(10)
        self.proficiency_bonus(1)
        self.hp_at_level(1, con_mod=0)

        xp_rows = find_table(parsed, {"level", "xp_required"})
        self.xp_table: dict[int, int] = {int(r["level"]): int(r["xp_required"]) for r in xp_rows}
        if set(self.xp_table) != set(range(1, self.max_level + 1)):
            raise ValueError("xp 표는 1..max_level 전 레벨을 포함해야 함")

        tier_rows = find_table(parsed, {"tier", "min_level", "attack_bonus", "damage_bonus", "dm_grant_required"})
        self.tiers: dict[str, ItemTier] = {
            str(r["tier"]): ItemTier(
                tier=str(r["tier"]),
                min_level=int(r["min_level"]),
                attack_bonus=int(r["attack_bonus"]),
                damage_bonus=int(r["damage_bonus"]),
                dm_grant_required=str(r["dm_grant_required"]).lower() in ("yes", "true", "1"),
            )
            for r in tier_rows
        }
        if "common" not in self.tiers or "legendary" not in self.tiers:
            raise ValueError("아이템 티어 표에 common/legendary가 있어야 함")

        weapon_rows = find_table(parsed, {"name", "damage_dice", "ability", "two_handed"})
        self.weapons: dict[str, Weapon] = {
            str(r["name"]): Weapon(
                name=str(r["name"]),
                damage_dice=str(r["damage_dice"]),
                ability=str(r["ability"]),
                two_handed=str(r["two_handed"]).lower() in ("yes", "true", "1"),
            )
            for r in weapon_rows
        }

        dc_rows = find_table(parsed, {"dc_label", "dc"})
        self.dc_scale: dict[str, int] = {str(r["dc_label"]): int(r["dc"]) for r in dc_rows}

        cr_rows = find_table(parsed, {"cr", "xp", "hp", "ac", "attack_bonus", "damage_per_round", "save_dc"})
        self.cr_table: list[CRStats] = sorted(
            (
                CRStats(
                    cr=float(r["cr"]), xp=int(r["xp"]), hp=int(r["hp"]), ac=int(r["ac"]),
                    attack_bonus=int(r["attack_bonus"]),
                    damage_per_round=int(r["damage_per_round"]), save_dc=int(r["save_dc"]),
                )
                for r in cr_rows
            ),
            key=lambda s: s.cr,
        )
        if not self.cr_table:
            raise ValueError("CR 표가 비어 있음")

    # --- 능력치/수정치 ---

    def validate_abilities(self, abilities: dict[str, int]) -> None:
        """캐릭터 생성 입력 검증: 6종 전부, 범위 준수. 위반 시 RuleViolation."""
        keys = set(abilities)
        expected = set(self.abilities)
        if keys != expected:
            raise RuleViolation(f"능력치는 정확히 {sorted(expected)}이어야 함 (받음: {sorted(keys)})")
        for name, score in abilities.items():
            if not isinstance(score, int):
                raise RuleViolation(f"{name} 능력치는 정수여야 함: {score!r}")
            if not (self.ability_min <= score <= self.ability_max_player):
                raise RuleViolation(
                    f"{name}={score} 은 허용 범위 [{self.ability_min}, {self.ability_max_player}] 밖"
                )

    def ability_modifier(self, score: int) -> int:
        return int(safe_eval(self._modifier_formula, {"score": score}))

    def proficiency_bonus(self, level: int) -> int:
        return int(safe_eval(self._proficiency_formula, {"level": level}))

    # --- 레벨/경험치/HP ---

    def level_for_xp(self, xp: int) -> int:
        level = 1
        for lvl in range(1, self.max_level + 1):
            if xp >= self.xp_table[lvl]:
                level = lvl
        return level

    def xp_for_level(self, level: int) -> int:
        if level not in self.xp_table:
            raise RuleViolation(f"레벨 범위 밖: {level}")
        return self.xp_table[level]

    def hp_at_level(self, level: int, con_mod: int, hit_die: int | None = None) -> int:
        hd = hit_die or self.default_hit_die
        hp = int(safe_eval(self._hp_level1_formula, {"hit_die": hd, "con_mod": con_mod}))
        for _ in range(2, level + 1):
            gain = int(safe_eval(self._hp_per_level_formula, {"hit_die": hd, "con_mod": con_mod}))
            hp += max(self.hp_min_per_level, gain)
        return max(1, hp)

    def apply_xp(self, current_xp: int, current_level: int, gained: int, con_mod: int) -> dict[str, Any]:
        """경험치 반영 → 레벨업 여부와 새 max_hp 계산."""
        new_xp = max(0, current_xp + gained)
        new_level = self.level_for_xp(new_xp)
        leveled = new_level > current_level
        return {
            "xp": new_xp,
            "level": new_level,
            "leveled_up": leveled,
            "new_max_hp": self.hp_at_level(new_level, con_mod) if leveled else None,
        }

    # --- 아이템/장비 게이팅 ---

    def check_equip(self, tier_name: str, level: int, dm_grant: bool = False) -> ItemTier:
        """티어 아이템 장착 가능성 검사. 불가하면 RuleViolation."""
        tier = self.tiers.get(tier_name)
        if tier is None:
            raise RuleViolation(f"알 수 없는 아이템 티어: {tier_name!r}")
        if level < tier.min_level:
            raise RuleViolation(f"{tier_name} 티어는 레벨 {tier.min_level} 이상 필요 (현재 {level})")
        if tier.dm_grant_required and not dm_grant:
            raise RuleViolation(f"{tier_name} 티어는 DM 부여(dm_grant) 없이는 장착 불가 — 희귀도 게이팅")
        return tier

    def get_weapon(self, name: str | None) -> Weapon:
        if name and name in self.weapons:
            return self.weapons[name]
        return self.weapons["unarmed"]

    # --- AC/DC/CR ---

    def compute_ac(self, dex_mod: int, armor_bonus: int = 0) -> int:
        return min(self.ac_cap, self.base_ac + dex_mod + armor_bonus)

    def dc_for(self, label: str) -> int:
        return self.dc_scale.get(label, self.dc_scale.get("medium", 15))

    def cr_stats(self, cr: float) -> CRStats:
        """요청 CR에 가장 가까운 표 행 반환 (표를 벗어나는 몬스터 생성 방지)."""
        return min(self.cr_table, key=lambda s: abs(s.cr - cr))

    def validate_monster(self, cr: float, hp: int, ac: int, damage_per_round: int) -> Optional[str]:
        """CR 밸런스 표 대비 과도한 스탯이면 사유 문자열 반환(허용 오차 ±50%)."""
        ref = self.cr_stats(cr)
        if hp > ref.hp * 1.5:
            return f"CR {cr} 기준 HP 과다 ({hp} > {ref.hp}*1.5)"
        if ac > ref.ac + 4:
            return f"CR {cr} 기준 AC 과다 ({ac} > {ref.ac}+4)"
        if damage_per_round > ref.damage_per_round * 1.5:
            return f"CR {cr} 기준 데미지 과다 ({damage_per_round} > {ref.damage_per_round}*1.5)"
        return None
