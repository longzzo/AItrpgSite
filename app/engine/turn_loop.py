"""DM 턴 루프 오케스트레이터 (단일 플레이어).

흐름: 입력 검증 → 개연성 검증 → 의도 추출(유틸 LLM) → 서버가 주사위·룰 적용
     → DM LLM 서사화 → 상태 갱신 → turn_log 저장.
설계 원칙:
- 숫자는 전부 서버 계산. LLM에는 확정된 결과만 준다.
- run_turn()은 순수 async 함수 인터페이스 — 나중에 WebSocket 핸들러가 그대로 감싼다(멀티 훅).
"""

from __future__ import annotations

import copy
import logging
from typing import Any, Awaitable, Callable, Optional

from ..config import GameConfig
from ..db.repo import Repos
from ..hooks import imagegen, multiplayer, rag
from ..llm.router import LLMRouter
from ..llm.types import extract_json, strip_thinking
from ..rules.dice import DiceEngine
from ..rules.engine import RulesEngine
from .coherence import check_coherence
from .prompts import intent_messages, narration_messages, summary_messages
from .schemas import Intent, TurnResult

logger = logging.getLogger(__name__)


class TurnError(Exception):
    """플레이어 입력/세션 상태 문제. API에서 4xx로 매핑."""


def _make_entity(rules: RulesEngine, name: str, cr: float, damage_dice: str) -> dict[str, Any]:
    """CR 밸런스 표 안에서만 엔티티를 만든다 (표 밖 몬스터 생성 방지)."""
    ref = rules.cr_stats(cr)
    return {
        "name": name, "cr": ref.cr, "hp": ref.hp, "max_hp": ref.hp, "ac": ref.ac,
        "attack_bonus": ref.attack_bonus, "damage_dice": damage_dice,
        "hostile": True, "alive": True,
    }


_MONSTER_NAMES = {
    0.25: ("goblin", "1d6+1"), 0.5: ("orc", "1d8+2"), 1: ("dire wolf", "2d6+2"),
    2: ("ogre", "2d8+4"), 3: ("young wyvern", "2d10+3"), 5: ("troll", "3d6+4"),
}


def build_encounter(rules: RulesEngine, cr: float, count: int = 1) -> list[dict[str, Any]]:
    """CR 표 범위 안에서 적 count마리를 생성. 표를 벗어나면 가장 가까운 CR로 클램프."""
    ref = rules.cr_stats(cr)
    base_name, dmg = _MONSTER_NAMES.get(ref.cr, (f"cr{ref.cr}-beast", "1d8+2"))
    count = max(1, min(int(count), 8))
    enemies = []
    for i in range(1, count + 1):
        name = base_name if count == 1 else f"{base_name}-{i}"
        ent = _make_entity(rules, name, ref.cr, dmg)
        # CR 밸런스 표를 실제로 검증 (설계 불변식)
        assert rules.validate_monster(ref.cr, ent["hp"], ent["ac"], ref.damage_per_round) is None
        enemies.append(ent)
    return enemies


def new_session_state(rules: RulesEngine) -> dict[str, Any]:
    """새 세션(단일 플레이)의 기본 장면."""
    return {
        "scene": "이끼 낀 폐허 입구. 무너진 아치 아래 고블린 하나가 녹슨 단검을 만지작거리며 길을 막고 있다.",
        "entities": [_make_entity(rules, "goblin", 0.25, "1d6+1")],
        "flags": {},
    }


def new_room_state(rules: RulesEngine, party_size: int = 2) -> dict[str, Any]:
    """멀티 방의 기본 장면 — 파티 규모에 맞춰 적 수를 늘린다 (다중 적 지원)."""
    enemies = [_make_entity(rules, "goblin", 0.25, "1d6+1")]
    for i in range(2, max(2, party_size) + 1):
        enemies.append(_make_entity(rules, f"goblin-{i}", 0.25, "1d6+1"))
    return {
        "scene": (
            "재가 흩날리는 폐허 입구. 무너진 아치 아래 고블린 무리가 녹슨 무기를 들고 길을 막고 있다. "
            f"(적 {len(enemies)}마리)"
        ),
        "entities": enemies,
        "flags": {},
        "combat": {"active": False, "round": 0, "order": [], "turn_idx": 0},
    }


class TurnEngine:
    def __init__(
        self,
        repos: Repos,
        rules: RulesEngine,
        router: LLMRouter,
        game_cfg: GameConfig,
        dice: DiceEngine | None = None,
    ):
        self.repos = repos
        self.rules = rules
        self.router = router
        self.cfg = game_cfg
        self.dice = dice or DiceEngine()

    async def run_turn(
        self,
        session_id: int,
        player_input: str,
        character_id: int | None = None,
        progress: Optional[Callable[[str], Awaitable[None]]] = None,
        on_token: Optional[Callable[[str], Awaitable[None]]] = None,
    ) -> TurnResult:
        """한 턴 실행. character_id로 행동 주체를 지정하면 멀티플레이 파티원이 행동한다.

        progress(stage) 콜백: coherence → intent → resolving → narrating 순으로 호출
        (프론트가 긴 LLM 대기 동안 진행 상태를 표시할 수 있게).
        """
        player_input = (player_input or "").strip()
        if not player_input:
            raise TurnError("행동 입력이 비어 있음")
        if len(player_input) > self.cfg.max_input_chars:
            raise TurnError(f"입력이 너무 김 (최대 {self.cfg.max_input_chars}자)")

        session = self.repos.sessions.get(session_id)
        if not session:
            raise TurnError(f"세션 없음: {session_id}")
        if session["status"] != "active":
            raise TurnError(f"세션이 활성 상태가 아님: {session['status']}")
        acting_id = character_id or session["character_id"]
        character = self.repos.characters.get(acting_id)
        if not character:
            raise TurnError(f"캐릭터 없음: {acting_id}")
        if character["campaign_id"] != session["campaign_id"]:
            raise TurnError("이 캠페인의 캐릭터가 아님")

        state = session["state"] or {}
        summary = state.get("summary", "")
        turn_no = self.repos.turns.next_turn_no(session_id)
        recent = self.repos.turns.recent(session_id, self.cfg.context_turns)
        # 롤백용 스냅샷: 이 턴이 바꾸기 전의 캐릭터·장면 상태 (깊은 복사)
        snapshot = {"character": self._rollback_char(character), "state": copy.deepcopy(state)}

        async def _report(stage: str) -> None:
            if progress:
                try:
                    await progress(stage)
                except Exception:
                    pass  # 진행 알림 실패가 턴을 깨면 안 된다

        # 0) RAG: 세계관/룰 문서 발췌 — 개연성 판단과 서사 양쪽에 주입 (한 번만 검색)
        rag_context = await rag.retrieve_context(player_input, session["campaign_id"])

        # 1) 개연성 검증 — 불가능한 행동은 여기서 차단하고 DM이 이유를 서술
        await _report("coherence")
        verdict = await check_coherence(self.router, player_input, character, state, rag_context)
        if verdict.feasible == "no":
            mechanics = {"type": "blocked", "reason": verdict.reason, "summary": f"행동 차단: {verdict.reason}"}
            await _report("narrating")
            narration = await self._narrate(player_input, mechanics, character, state, recent, rag_context, summary, on_token)
            self.repos.turns.append(session_id, turn_no, player_input, {}, mechanics, narration, {}, snapshot)
            result = TurnResult(
                session_id=session_id, turn_no=turn_no, player_input=player_input,
                blocked=True, mechanics=mechanics, narration=narration,
                character=self._char_summary(character),
            )
            await multiplayer.broadcast_turn_result(session_id, result.model_dump())
            return result

        # 2) 의도 추출 (유틸 LLM) — 실패해도 게임은 계속: 보수적 기본 의도
        await _report("intent")
        intent = await self._extract_intent(player_input, character, state)

        # 2.5) 되묻기: 의도가 모호하면 상태를 바꾸지 않고 DM이 되묻는다
        if intent.action_type == "clarify" or not intent.clear:
            question = intent.question or "무엇을 하려는지 조금 더 구체적으로 말해줄래?"
            result = TurnResult(
                session_id=session_id, turn_no=turn_no, player_input=player_input,
                clarify=True, question=question, narration=f"[DM] {question}",
                character=self._char_summary(character),
            )
            await multiplayer.broadcast_turn_result(session_id, result.model_dump())
            return result

        if verdict.feasible == "roll":
            intent.needs_roll = True

        # 3) 서버가 주사위·룰 적용 (LLM은 숫자 계산 금지)
        await _report("resolving")
        mechanics, state_delta = self._resolve(intent, character, state)

        # 4) 캐릭터/세션 상태 갱신 (DB 반영은 서사 이전 — 서사는 실패해도 상태는 확정)
        self._apply_delta(character, state, state_delta)

        # 5) DM 서사화 (위에서 검색한 RAG 컨텍스트·요약 재사용, 토큰 스트리밍 지원)
        await _report("narrating")
        narration = await self._narrate(player_input, mechanics, character, state, recent, rag_context, summary, on_token)

        # 6) 기록 + 확장 훅
        self.repos.turns.append(session_id, turn_no, player_input, intent.model_dump(), mechanics, narration, state_delta, snapshot)
        # 긴 게임 대비: 주기적으로 지난 진행을 요약해 state에 접어둔다 (컨텍스트 압축)
        await self._maybe_update_summary(session_id, state, summary, turn_no)
        self.repos.sessions.update_state(session_id, state)
        # 이미지 훅: 트리거 판정에 필요한 컨텍스트를 함께 전달
        await imagegen.on_narration(session_id, turn_no, narration, mechanics=mechanics, state=state)

        result = TurnResult(
            session_id=session_id, turn_no=turn_no, player_input=player_input,
            intent=intent.model_dump(), mechanics=mechanics, narration=narration,
            state_delta=state_delta, character=self._char_summary(character),
        )
        await multiplayer.broadcast_turn_result(session_id, result.model_dump())
        return result

    @staticmethod
    def _rollback_char(c: dict) -> dict:
        return {
            "id": c["id"], "hp": c["hp"], "max_hp": c["max_hp"], "xp": c["xp"],
            "level": c["level"], "alive": c["alive"],
            "inventory": copy.deepcopy(c.get("inventory", [])),
            "conditions": copy.deepcopy(c.get("conditions", [])),
        }

    async def _maybe_update_summary(self, session_id: int, state: dict, prev_summary: str, turn_no: int) -> None:
        """context_turns 마다 지난 진행을 요약해 state['summary']에 저장."""
        window = self.cfg.context_turns
        if turn_no <= window or turn_no % window != 0:
            return
        # 이번 요약 대상: 방금까지의 최근 window개 (요약 + 최근으로 기억 유지)
        turns = self.repos.turns.recent(session_id, window)
        try:
            result = await self.router.chat(
                "util", summary_messages(prev_summary, turns, self.cfg.language),
                temperature=0.2, max_tokens=500,
            )
            text = strip_thinking(result.text).strip()
            if text:
                state["summary"] = text[:2000]
        except Exception as e:
            logger.warning("세션 요약 실패(무시): %s", e)

    def rollback_last_turn(self, session_id: int) -> Optional[dict]:
        """마지막 턴을 취소하고 그 직전 상태로 되돌린다. 되돌린 턴 번호 반환(없으면 None)."""
        last = self.repos.turns.last(session_id)
        if not last:
            return None
        snap = last.get("snapshot") or {}
        char_snap = snap.get("character")
        if char_snap and char_snap.get("id"):
            self.repos.characters.restore(char_snap["id"], char_snap)
        if "state" in snap:
            self.repos.sessions.update_state(session_id, snap["state"])
        self.repos.turns.delete(last["id"])
        return {"turn_no": last["turn_no"]}

    # --- 내부 단계 ---

    async def _extract_intent(self, player_input: str, character: dict, state: dict) -> Intent:
        weapon_names = [
            i.get("name") for i in character.get("inventory", [])
            if i.get("name") in self.rules.weapons
        ]
        try:
            result = await self.router.chat(
                "util",
                intent_messages(player_input, character, state, weapon_names),
                temperature=0.1,
                max_tokens=600,
            )
            return Intent.model_validate(extract_json(result.text))
        except Exception as e:
            logger.warning("의도 추출 실패 → 기본 의도(skill_check)로 폴백: %s", e)
            return Intent(action_type="skill_check", ability="DEX", needs_roll=True, difficulty="medium")

    def _resolve(self, intent: Intent, character: dict, state: dict) -> tuple[dict, dict]:
        """의도 → 주사위/룰 적용. (mechanics, state_delta) 반환. 순수 서버 계산."""
        if intent.action_type == "attack":
            target = self._find_entity(state, intent.target)
            if target is None or not target.get("alive", True):
                intent.action_type = "skill_check"
            else:
                return self._resolve_attack(intent, character, target)
        if intent.action_type == "rest":
            return self._resolve_rest(character)
        if intent.action_type == "item_use":
            return self._resolve_item_use(intent, character)
        if not intent.needs_roll or intent.action_type == "dialogue":
            return {"type": intent.action_type, "rolls": [], "summary": "판정 불필요 — 서사로 진행"}, {}
        return self._resolve_skill_check(intent, character)

    def _resolve_attack(self, intent: Intent, character: dict, target: dict) -> tuple[dict, dict]:
        weapon = self._pick_weapon(intent, character)
        tier = self.rules.tiers.get(self._weapon_tier(character, weapon.name), self.rules.tiers["common"])
        ability_mod = self.rules.ability_modifier(character["abilities"].get(weapon.ability, 10))
        prof = self.rules.proficiency_bonus(character["level"])
        atk_mod = ability_mod + prof + tier.attack_bonus

        check = self.dice.d20_check(
            modifier=atk_mod, dc=target["ac"],
            crit_on=self.rules.crit_on, fumble_on=self.rules.fumble_on,
        )
        rolls: list[dict] = [{
            "kind": "attack", "d20": check.d20, "all_d20": check.all_d20,
            "modifier": atk_mod, "total": check.total, "vs_ac": target["ac"],
            "hit": check.success, "critical": check.critical, "fumble": check.fumble,
        }]
        delta: dict[str, Any] = {}
        summary_parts = [
            f"{weapon.name}(으)로 {target['name']} 공격: d20={check.d20}+{atk_mod}={check.total} vs AC {target['ac']}"
        ]

        if check.success:
            bonus = ability_mod + tier.damage_bonus
            notation = f"{weapon.damage_dice}{'+' if bonus >= 0 else ''}{bonus}" if bonus else weapon.damage_dice
            dmg = self.dice.damage(notation, critical=check.critical)
            rolls.append({"kind": "damage", "notation": dmg.notation, "rolls": dmg.rolls, "total": dmg.total})
            new_hp = max(0, target["hp"] - dmg.total)
            killed = new_hp <= 0
            delta["entity_damage"] = {"name": target["name"], "damage": dmg.total, "hp_after": new_hp, "killed": killed}
            summary_parts.append(f"명중{'(크리티컬)' if check.critical else ''}, 데미지 {dmg.total}")
            if killed:
                xp = self.rules.cr_stats(float(target.get("cr", 0))).xp
                delta["xp_gain"] = xp
                summary_parts.append(f"{target['name']} 처치, XP +{xp}")
            elif target.get("hostile"):
                delta.update(self._counterattack(target, character))
                if "player_damage" in delta:
                    summary_parts.append(f"반격 피해 {delta['player_damage']['damage']}")
        else:
            summary_parts.append("빗나감" + ("(펌블)" if check.fumble else ""))
            if target.get("hostile"):
                delta.update(self._counterattack(target, character))
                if "player_damage" in delta:
                    summary_parts.append(f"반격 피해 {delta['player_damage']['damage']}")

        mechanics = {"type": "attack", "weapon": weapon.name, "target": target["name"],
                     "rolls": rolls, "summary": ", ".join(summary_parts)}
        if "counter_roll" in delta:
            mechanics["rolls"].append(delta.pop("counter_roll"))
        return mechanics, delta

    def _counterattack(self, entity: dict, character: dict) -> dict:
        """생존한 적대 엔티티의 반격. 엔티티 스탯은 CR 표 범위 안에서만 존재한다."""
        check = self.dice.d20_check(
            modifier=int(entity.get("attack_bonus", 2)), dc=character["ac"],
            crit_on=self.rules.crit_on, fumble_on=self.rules.fumble_on,
        )
        roll_info = {
            "kind": "counterattack", "by": entity["name"], "d20": check.d20,
            "modifier": check.modifier, "total": check.total, "vs_ac": character["ac"],
            "hit": check.success, "critical": check.critical,
        }
        if not check.success:
            return {"counter_roll": roll_info}
        dmg = self.dice.damage(entity.get("damage_dice", "1d6"), critical=check.critical)
        roll_info["damage"] = dmg.total
        return {
            "counter_roll": roll_info,
            "player_damage": {"damage": dmg.total, "by": entity["name"]},
        }

    def _resolve_skill_check(self, intent: Intent, character: dict) -> tuple[dict, dict]:
        ability = intent.ability if intent.ability in self.rules.abilities else "DEX"
        mod = self.rules.ability_modifier(character["abilities"].get(ability, 10))
        dc = self.rules.dc_for(intent.difficulty)
        check = self.dice.d20_check(
            modifier=mod, dc=dc, crit_on=self.rules.crit_on, fumble_on=self.rules.fumble_on
        )
        mechanics = {
            "type": "skill_check", "ability": ability,
            "rolls": [{
                "kind": "skill_check", "d20": check.d20, "modifier": mod,
                "total": check.total, "vs_dc": dc, "success": check.success,
                "critical": check.critical, "fumble": check.fumble,
            }],
            "summary": f"{ability} 판정 d20={check.d20}+{mod}={check.total} vs DC {dc} → {'성공' if check.success else '실패'}",
        }
        return mechanics, {}

    def _resolve_rest(self, character: dict) -> tuple[dict, dict]:
        con_mod = self.rules.ability_modifier(character["abilities"].get("CON", 10))
        heal_roll = self.dice.roll(f"1d{self.rules.default_hit_die}")
        heal = max(1, heal_roll.total + con_mod)
        healed_to = min(character["max_hp"], character["hp"] + heal)
        actual = healed_to - character["hp"]
        mechanics = {
            "type": "rest",
            "rolls": [{"kind": "heal", "notation": heal_roll.notation, "rolls": heal_roll.rolls, "total": heal}],
            "summary": f"휴식으로 HP {actual} 회복 ({character['hp']}→{healed_to})",
        }
        return mechanics, {"player_heal": actual}

    def _resolve_item_use(self, intent: Intent, character: dict) -> tuple[dict, dict]:
        inventory = character.get("inventory", [])
        potion = next(
            (i for i in inventory if "물약" in str(i.get("name", "")) or "potion" in str(i.get("name", "")).lower()),
            None,
        )
        if potion:
            heal_roll = self.dice.roll("2d4+2")
            healed_to = min(character["max_hp"], character["hp"] + heal_roll.total)
            actual = healed_to - character["hp"]
            mechanics = {
                "type": "item_use", "item": potion["name"],
                "rolls": [{"kind": "heal", "notation": "2d4+2", "rolls": heal_roll.rolls, "total": heal_roll.total}],
                "summary": f"{potion['name']} 사용, HP {actual} 회복",
            }
            return mechanics, {"player_heal": actual, "consume_item": potion["name"]}
        return self._resolve_skill_check(intent, character)

    def _apply_delta(self, character: dict, state: dict, delta: dict) -> None:
        """state_delta를 캐릭터 dict/장면 state에 반영하고 DB에 저장."""
        if not delta:
            return
        ed = delta.get("entity_damage")
        if ed:
            for e in state.get("entities", []):
                if e["name"] == ed["name"]:
                    e["hp"] = ed["hp_after"]
                    if ed["killed"]:
                        e["alive"] = False
        hp = character["hp"]
        if "player_heal" in delta:
            hp = min(character["max_hp"], hp + delta["player_heal"])
        pd = delta.get("player_damage")
        if pd:
            hp = max(0, hp - pd["damage"])
        alive = hp > 0
        if not alive:
            delta["player_down"] = True

        updates: dict[str, Any] = {}
        if "consume_item" in delta:
            inv = [i for i in character.get("inventory", []) if i.get("name") != delta["consume_item"]]
            character["inventory"] = inv
            updates["inventory"] = inv
        xp_gain = delta.get("xp_gain", 0)
        if xp_gain:
            con_mod = self.rules.ability_modifier(character["abilities"].get("CON", 10))
            lv = self.rules.apply_xp(character["xp"], character["level"], xp_gain, con_mod)
            character["xp"] = lv["xp"]
            character["level"] = lv["level"]
            updates.update(xp=lv["xp"], level=lv["level"])
            if lv["leveled_up"]:
                gained = lv["new_max_hp"] - character["max_hp"]
                character["max_hp"] = lv["new_max_hp"]
                hp = min(lv["new_max_hp"], hp + max(0, gained))
                updates["max_hp"] = lv["new_max_hp"]
                delta["level_up"] = {"level": lv["level"], "new_max_hp": lv["new_max_hp"]}

        character["hp"] = hp
        character["alive"] = alive
        updates.update(hp=hp, alive=alive)
        self.repos.characters.update_state(character["id"], **updates)

    async def _narrate(
        self, player_input: str, mechanics: dict, character: dict, state: dict,
        recent: list[dict], rag_context: str = "", summary: str = "",
        on_token: Optional[Callable[[str], Awaitable[None]]] = None,
    ) -> str:
        messages = narration_messages(
            player_input, mechanics, character, state, recent,
            language=self.cfg.language, rag_context=rag_context, summary=summary,
        )
        try:
            if on_token is not None:
                # 스트리밍: 토큰이 도착하는 대로 콜백으로 흘려보낸다 (대기 UX 개선)
                parts: list[str] = []
                async for piece in self.router.chat_stream(
                    "narrative", messages, temperature=0.8, max_tokens=1024
                ):
                    parts.append(piece)
                    try:
                        await on_token(piece)
                    except Exception:
                        pass
                text = strip_thinking("".join(parts))
                if text.strip():
                    return text
                # 스트림이 빈 경우 비스트림으로 한 번 더
            result = await self.router.chat(
                "narrative", messages, temperature=0.8, max_tokens=1024
            )
            return strip_thinking(result.text)
        except Exception as e:
            logger.error("서사 생성 실패 → 기계적 요약으로 대체: %s", e)
            return f"[DM] {mechanics.get('summary', '결과가 장면에 반영되었다.')}"

    # --- 헬퍼 ---

    def _find_entity(self, state: dict, name: Optional[str]) -> Optional[dict]:
        entities = state.get("entities", [])
        if not entities:
            return None
        if name:
            low = name.casefold()
            for e in entities:
                en = str(e.get("name", "")).casefold()
                if en == low or low in en or en in low:
                    return e
        # 이름 매치 실패 시: 살아있는 첫 적대 엔티티로 간주 (다중 적 씬 지원)
        hostile = [e for e in entities if e.get("hostile") and e.get("alive", True)]
        return hostile[0] if hostile else None

    def _pick_weapon(self, intent: Intent, character: dict):
        inv_names = [str(i.get("name")) for i in character.get("inventory", [])]
        if intent.weapon and intent.weapon in inv_names and intent.weapon in self.rules.weapons:
            return self.rules.weapons[intent.weapon]
        for n in inv_names:
            if n in self.rules.weapons:
                return self.rules.weapons[n]
        return self.rules.get_weapon(None)  # unarmed

    def _weapon_tier(self, character: dict, weapon_name: str) -> str:
        for i in character.get("inventory", []):
            if i.get("name") == weapon_name:
                return str(i.get("tier", "common"))
        return "common"

    @staticmethod
    def _char_summary(c: dict) -> dict:
        return {
            "id": c["id"], "name": c["name"], "level": c["level"], "xp": c["xp"],
            "hp": c["hp"], "max_hp": c["max_hp"], "ac": c["ac"], "alive": c["alive"],
        }
