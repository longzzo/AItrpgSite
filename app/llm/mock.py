"""Mock LLM 백엔드.

NVIDIA 키가 없거나 llm.mode=mock일 때 파이프라인 전체를 검증하기 위한 결정적 백엔드.
프롬프트 첫 줄의 'TASK: <name>' 태그를 보고 역할에 맞는 응답을 만든다.
테스트에서는 enqueue()로 원하는 응답을 직접 주입할 수도 있다.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import deque

from .types import ChatMessage, LLMResult

_ATTACK_WORDS = ("공격", "벤다", "베어", "찌른", "찌르", "쏜다", "쏘아", "내리친", "휘두른", "attack", "strike", "stab", "shoot")
_IMPOSSIBLE_WORDS = ("하늘을 날", "순간이동", "시간을 되돌", "달까지", "fly to the moon", "teleport")


class MockBackend:
    name = "mock"

    def __init__(self) -> None:
        self._scripted: deque[str] = deque()
        self.calls: list[list[ChatMessage]] = []

    def enqueue(self, text: str) -> None:
        self._scripted.append(text)

    async def chat(
        self,
        messages: list[ChatMessage],
        *,
        model: str = "mock-model",
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> LLMResult:
        self.calls.append(messages)
        if self._scripted:
            text = self._scripted.popleft()
        else:
            text = self._default_response(messages)
        return LLMResult(text=text, model="mock-model", backend=self.name)

    async def chat_stream(
        self, messages: list[ChatMessage], *, model: str = "mock-model",
        temperature: float = 0.7, max_tokens: int = 1024,
    ):
        """mock 스트리밍: 최종 텍스트를 몇 조각으로 나눠 순차 yield (프론트 스트리밍 경로 검증용)."""
        result = await self.chat(messages, model=model, temperature=temperature, max_tokens=max_tokens)
        text = result.text
        step = max(1, len(text) // 5)
        for i in range(0, len(text), step):
            yield text[i : i + step]

    async def list_models(self) -> list[str]:
        return ["mock-model"]

    async def embed(self, texts: list[str], *, model: str = "mock-model") -> list[list[float]]:
        """결정적 bag-of-words 해시 임베딩 — 공유 단어가 많을수록 코사인 유사도가 높다.

        전용 임베딩 모델이 없을 때의 폴백이자 테스트용. 실서비스 품질은 아니지만
        단어 겹침 기반 검색은 실제로 동작한다.
        """
        return [_hash_embedding(t) for t in texts]

    async def close(self) -> None:
        return None

    # --- 기본(휴리스틱) 응답: 스크립트가 없을 때 파이프라인이 굴러가게 한다 ---

    def _default_response(self, messages: list[ChatMessage]) -> str:
        joined = "\n".join(m.content for m in messages)
        m = re.search(r"TASK:\s*(\w+)", joined)
        task = m.group(1) if m else "narration"
        player_input = _last_user_line(messages)

        if task == "coherence":
            impossible = any(w in player_input for w in _IMPOSSIBLE_WORDS)
            return json.dumps(
                {
                    "feasible": "no" if impossible else "yes",
                    "reason": "현재 능력과 장비로는 물리적으로 불가능한 행동" if impossible else "가능한 행동",
                    "requires_roll": not impossible,
                },
                ensure_ascii=False,
            )
        if task == "authoring_world":
            return json.dumps(
                {
                    "reply": "[MOCK] 저마법 세계 '재의 왕국' 초안을 제안합니다. 마음에 안 드는 섹션을 말씀해 주세요.",
                    "sections": {
                        "tone": "# 톤\n어둡고 재가 내려앉은 저마법(low-magic) 세계. 생존과 신뢰가 화폐다.",
                        "geography": "# 지리\n화산재 평원 '회색들'과 유일한 항구도시 '몰락항'이 있다.",
                        "factions": "# 세력\n- 잿빛 상단: 소금과 물을 독점\n- 부서진 탑 수도회: 옛 지식을 지킨다",
                        "history": "# 역사\n대분화 이후 300년. 옛 제국은 재 아래 묻혔다.",
                        "magic": "# 마법 체계\n비전 마법은 존재하지 않는다. 극소수의 성유물만이 기적을 일으킨다.",
                        "npcs": "# 주요 NPC\n- 세라 몰락항의 항만장. 냉정하지만 공정하다.",
                    },
                },
                ensure_ascii=False,
            )
        if task == "authoring_rules":
            return json.dumps(
                {
                    "reply": "[MOCK] 현재 룰셋을 유지한 채 사소한 명칭만 다듬은 초안입니다.",
                    "ruleset_md": MINIMAL_VALID_RULESET,
                },
                ensure_ascii=False,
            )
        if task == "consistency":
            # system 프롬프트의 예시 문구에 속지 않도록 사용자 메시지의 구간만 검사
            lore_part, _, rules_part = player_input.partition("[룰셋]")
            no_magic = ("비전 마법은 존재하지 않" in lore_part) or ("no arcane magic" in lore_part.casefold())
            has_magic_rules = (
                any(w in rules_part for w in ("마법사", "주문", "스펠")) or "spell" in rules_part.casefold()
            )
            warnings = []
            if no_magic and has_magic_rules:
                warnings.append(
                    {
                        "severity": "high",
                        "topic": "마법 체계 모순",
                        "description": "세계관은 '비전 마법 없음'인데 룰에 마법사/주문 요소가 있다.",
                        "suggestion": "마법 클래스를 제거하거나 세계관의 마법 설정을 완화하라.",
                    }
                )
            return json.dumps({"warnings": warnings}, ensure_ascii=False)
        if task == "image_prompt":
            return "a goblin ambush in mossy ash-covered ruins, broken stone arch, fantasy illustration, dramatic lighting"
        if task == "intent":
            is_attack = any(w in player_input for w in _ATTACK_WORDS)
            return json.dumps(
                {
                    "action_type": "attack" if is_attack else "skill_check",
                    "target": "goblin" if is_attack else None,
                    "ability": "STR" if is_attack else "DEX",
                    "weapon": "longsword" if is_attack else None,
                    "needs_roll": True,
                    "difficulty": "medium",
                },
                ensure_ascii=False,
            )
        # narration (기본)
        return "[MOCK 서사] 행동의 결과가 장면에 반영된다. 먼지가 가라앉고, 다음 선택이 당신을 기다린다."


def _last_user_line(messages: list[ChatMessage]) -> str:
    for m in reversed(messages):
        if m.role == "user":
            return m.content
    return ""


_EMB_DIM = 256
_TOKEN_RE = re.compile(r"[a-zA-Z가-힣0-9]+")


def _hash_embedding(text: str) -> list[float]:
    vec = [0.0] * _EMB_DIM
    for tok in _TOKEN_RE.findall(text.casefold()):
        features = [tok]
        # 한글 조사("통행세를"↔"통행세") 대응: 문자 바이그램도 피처로 추가
        if len(tok) >= 2:
            features.extend(tok[i : i + 2] for i in range(len(tok) - 1))
        for f in features:
            h = int.from_bytes(hashlib.md5(f.encode()).digest()[:4], "little")
            vec[h % _EMB_DIM] += 1.0
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


# mock 저작 룰북 응답: 파서 검증(필수 키·표)을 통과하는 최소 유효 룰셋.
# 테스트에서도 재사용한다.
MINIMAL_VALID_RULESET = """# TRPG 룰셋 (mock 저작 초안)

## 능력치
- abilities: STR, DEX, CON, INT, WIS, CHA
- ability_min: 3
- ability_max_player: 20
- point_buy_budget: 27

## 수정치
- modifier_formula: (score - 10) // 2

## 레벨
- max_level: 20
- proficiency_formula: 2 + (level - 1) // 4

| level | xp_required |
|---|---|
| 1 | 0 |
| 2 | 300 |
| 3 | 900 |
| 4 | 2700 |
| 5 | 6500 |
| 6 | 14000 |
| 7 | 23000 |
| 8 | 34000 |
| 9 | 48000 |
| 10 | 64000 |
| 11 | 85000 |
| 12 | 100000 |
| 13 | 120000 |
| 14 | 140000 |
| 15 | 165000 |
| 16 | 195000 |
| 17 | 225000 |
| 18 | 265000 |
| 19 | 305000 |
| 20 | 355000 |

## 체력
- default_hit_die: 10
- hp_level1_formula: hit_die + con_mod
- hp_per_level_formula: hit_die // 2 + 1 + con_mod
- hp_min_per_level: 1

## 아이템 티어
| tier | min_level | attack_bonus | damage_bonus | dm_grant_required |
|---|---|---|---|---|
| common | 1 | 0 | 0 | no |
| uncommon | 3 | 1 | 1 | no |
| rare | 7 | 2 | 2 | no |
| epic | 11 | 3 | 3 | no |
| legendary | 15 | 4 | 4 | yes |

## 무기
| name | damage_dice | ability | two_handed |
|---|---|---|---|
| longsword | 1d8 | STR | no |
| unarmed | 1d1 | STR | no |

## 전투
- base_ac: 10
- ac_cap: 25
- crit_on: 20
- fumble_on: 1
- crit_rule: double_damage_dice

| dc_label | dc |
|---|---|
| trivial | 5 |
| easy | 10 |
| medium | 15 |
| hard | 20 |
| very_hard | 25 |
| nearly_impossible | 30 |

## CR
| cr | xp | hp | ac | attack_bonus | damage_per_round | save_dc |
|---|---|---|---|---|---|---|
| 0.25 | 50 | 15 | 13 | 3 | 4 | 13 |
| 1 | 200 | 45 | 13 | 4 | 11 | 13 |
| 5 | 1800 | 105 | 15 | 7 | 35 | 15 |
"""
