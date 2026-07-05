# TRPG 룰셋 v1

이 파일은 사람이 직접 편집하는 룰 문서다. 서버가 시작할 때 파싱·검증한다.
형식 규칙:
- `- key: value` 형태의 불릿은 설정값으로 읽힌다 (숫자, 쉼표 목록, 수식 문자열).
- 마크다운 표는 표 데이터로 읽힌다. 헤더 이름을 바꾸면 안 된다 (행 추가/수정은 자유).
- 수식은 `+ - * // ( )` 와 선언된 변수만 허용된다.

## 능력치 (Abilities)

- abilities: STR, DEX, CON, INT, WIS, CHA
- ability_min: 3
- ability_max_player: 20
- point_buy_budget: 27
- standard_array: 15, 14, 13, 12, 10, 8

## 수정치 (Modifiers)

- modifier_formula: (score - 10) // 2

## 레벨과 경험치 (Leveling)

- max_level: 20
- proficiency_formula: 2 + (level - 1) // 4

| level | xp_required |
|-------|-------------|
| 1     | 0           |
| 2     | 300         |
| 3     | 900         |
| 4     | 2700        |
| 5     | 6500        |
| 6     | 14000       |
| 7     | 23000       |
| 8     | 34000       |
| 9     | 48000       |
| 10    | 64000       |
| 11    | 85000       |
| 12    | 100000      |
| 13    | 120000      |
| 14    | 140000      |
| 15    | 165000      |
| 16    | 195000      |
| 17    | 225000      |
| 18    | 265000      |
| 19    | 305000      |
| 20    | 355000      |

## 체력 (Hit Points)

- default_hit_die: 10
- hp_level1_formula: hit_die + con_mod
- hp_per_level_formula: hit_die // 2 + 1 + con_mod
- hp_min_per_level: 1

## 아이템 티어 (Item Tiers)

전설(legendary) 등급은 희귀도 게이팅: 최소 레벨 15 + DM 부여(dm_grant) 없이는 장착 불가.

| tier      | min_level | attack_bonus | damage_bonus | dm_grant_required |
|-----------|-----------|--------------|--------------|-------------------|
| common    | 1         | 0            | 0            | no                |
| uncommon  | 3         | 1            | 1            | no                |
| rare      | 7         | 2            | 2            | no                |
| epic      | 11        | 3            | 3            | no                |
| legendary | 15        | 4            | 4            | yes               |

## 무기 (Weapons)

| name       | damage_dice | ability | two_handed |
|------------|-------------|---------|------------|
| dagger     | 1d4         | DEX     | no         |
| shortsword | 1d6         | DEX     | no         |
| longsword  | 1d8         | STR     | no         |
| greatsword | 2d6         | STR     | yes        |
| battleaxe  | 1d8         | STR     | no         |
| shortbow   | 1d6         | DEX     | yes        |
| longbow    | 1d8         | DEX     | yes        |
| staff      | 1d6         | STR     | no         |
| unarmed    | 1d1         | STR     | no         |

## 전투와 판정 (Combat & Checks)

- base_ac: 10
- ac_cap: 25
- crit_on: 20
- fumble_on: 1
- crit_rule: double_damage_dice

난이도(DC) 스케일:

| dc_label          | dc |
|-------------------|----|
| trivial           | 5  |
| easy              | 10 |
| medium            | 15 |
| hard              | 20 |
| very_hard         | 25 |
| nearly_impossible | 30 |

## 몬스터 스케일링 (CR Balance)

CR별 기대 스탯. DM/생성 로직은 이 표를 벗어나는 몬스터를 만들면 안 된다.

| cr   | xp    | hp  | ac | attack_bonus | damage_per_round | save_dc |
|------|-------|-----|----|--------------|------------------|---------|
| 0    | 10    | 4   | 12 | 2            | 1                | 10      |
| 0.25 | 50    | 15  | 13 | 3            | 4                | 13      |
| 0.5  | 100   | 25  | 13 | 4            | 7                | 13      |
| 1    | 200   | 45  | 13 | 4            | 11               | 13      |
| 2    | 450   | 60  | 13 | 5            | 17               | 13      |
| 3    | 700   | 75  | 13 | 5            | 23               | 13      |
| 4    | 1100  | 90  | 14 | 6            | 29               | 14      |
| 5    | 1800  | 105 | 15 | 7            | 35               | 15      |
| 6    | 2300  | 120 | 15 | 7            | 41               | 15      |
| 7    | 2900  | 135 | 15 | 7            | 47               | 15      |
| 8    | 3900  | 150 | 16 | 8            | 53               | 16      |
| 9    | 5000  | 165 | 16 | 8            | 59               | 16      |
| 10   | 5900  | 180 | 17 | 9            | 65               | 16      |
| 12   | 8400  | 210 | 17 | 9            | 77               | 17      |
| 14   | 11500 | 240 | 18 | 10           | 89               | 18      |
| 16   | 15000 | 270 | 18 | 11           | 101              | 18      |
| 18   | 20000 | 300 | 19 | 12           | 113              | 19      |
| 20   | 25000 | 330 | 19 | 13           | 132              | 19      |
