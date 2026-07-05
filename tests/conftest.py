from __future__ import annotations

from pathlib import Path

import pytest

from app.config import LLMConfig, RoleConfig
from app.db.database import Database
from app.db.repo import Repos
from app.llm.router import LLMRouter
from app.rules.engine import RulesEngine

PROJECT = Path(__file__).resolve().parent.parent


@pytest.fixture
def rules() -> RulesEngine:
    return RulesEngine(PROJECT / "rules" / "ruleset.md")


@pytest.fixture
def db() -> Database:
    d = Database(":memory:")
    yield d
    d.close()


@pytest.fixture
def repos(db) -> Repos:
    return Repos(db)


@pytest.fixture
async def mock_router() -> LLMRouter:
    cfg = LLMConfig(
        mode="mock",
        roles={
            "narrative": RoleConfig(backend="nvidia", fallback="ollama"),
            "util": RoleConfig(backend="ollama", fallback="nvidia"),
            "authoring": RoleConfig(backend="nvidia", fallback="ollama"),
            "embedding": RoleConfig(backend="ollama"),
        },
    )
    r = LLMRouter(cfg)
    await r.initialize()
    yield r
    await r.close()


def make_character(repos: Repos, rules: RulesEngine, campaign_id: int | None = None, **overrides):
    """전사 캐릭터 한 명을 만들어 hydrate된 dict를 반환하는 테스트 헬퍼."""
    if campaign_id is None:
        campaign_id = repos.campaigns.create("테스트 캠페인")
    abilities = overrides.pop("abilities", {"STR": 16, "DEX": 14, "CON": 14, "INT": 10, "WIS": 12, "CHA": 8})
    rules.validate_abilities(abilities)
    con_mod = rules.ability_modifier(abilities["CON"])
    dex_mod = rules.ability_modifier(abilities["DEX"])
    hp = rules.hp_at_level(1, con_mod)
    inventory = overrides.pop(
        "inventory",
        [{"name": "longsword", "tier": "common", "type": "weapon"},
         {"name": "치유 물약", "tier": "common", "type": "consumable"}],
    )
    char_id = repos.characters.create(
        campaign_id, overrides.pop("name", "카이"), "fighter", abilities,
        hp=hp, max_hp=hp, ac=rules.compute_ac(dex_mod, armor_bonus=4), inventory=inventory,
    )
    return repos.characters.get(char_id)
