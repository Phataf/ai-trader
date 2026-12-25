"""Limites d'attente du service simulé : un verrou au plus cinq secondes, une instruction au plus dix.

Elles se donnent à la connexion, sur les deux moteurs du service et sur eux seuls. Posées par requête, elles
tomberaient avec la transaction ; posées dans la fabrique commune, elles toucheraient tous les autres programmes.
Aucune connexion ne s'ouvre ici : les arguments remis au pilote suffisent. L'effet sur le serveur se prouve dans
``tests/integration/test_pg_service_limits.py``.
"""

from __future__ import annotations

import ast
import re
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import Engine

from tests.factories import NOW
from tests.simulated_service_support import ROOT
from traderia.config.simulation_market import SimulationMarket
from traderia.config.strategy_sim import load_strategy_sim_config
from traderia.control import exit_store_pg
from traderia.core.ports import Clock, FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.runtime import entry_point
from traderia.runtime.simulated_service import SimulatedWorld
from traderia.runtime.simulated_stores import CONTROL_ROLE, EXECUTION_ROLE
from traderia.storage.db import command_journal
from traderia.storage.db.migrate import head_revision
from traderia.storage.db.settings import DatabaseSettings, make_engine
from traderia.storage.db.simulation import SIMULATION_ROLES, DatabaseFacts, open_simulation_engine

pytestmark = pytest.mark.unit

DATABASE = load_strategy_sim_config(ROOT / "config/ops/strategy-sim.yaml").database
LIMITS = {"lock_timeout": "5s", "statement_timeout": "10s"}


def given(engine: Engine) -> dict[str, str]:
    """Réglages de session remis au serveur à la connexion."""
    _, arguments = engine.dialect.create_connect_args(engine.url)
    return dict(re.findall(r"-c (\w+)=(\S+)", arguments.get("options", "")))


def accepted(settings: DatabaseSettings, role: str, **over: Any) -> Engine:
    facts = DatabaseFacts(settings.database, role, role, EnvironmentKind.SIMULATION, head_revision())
    return open_simulation_engine(settings, role, read=lambda _: facts, **over)


def test_both_engines_of_the_service_carry_the_two_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    opened: dict[str, dict[str, str]] = {}

    def noted(settings: DatabaseSettings, role: str, **over: Any) -> Engine:
        engine = accepted(settings, role, **over)
        opened[role] = given(engine)
        return engine

    def no_market(market: SimulationMarket, clock: Clock) -> SimulatedWorld:
        raise AssertionError("aucun marché ne s'ouvre ici")

    monkeypatch.setattr(entry_point, "open_simulation_engine", noted)
    with entry_point.opened_service(FixedClock(NOW), open_market=no_market):
        assert opened == {CONTROL_ROLE: LIMITS, EXECUTION_ROLE: LIMITS}


@pytest.mark.parametrize("role", sorted(SIMULATION_ROLES))
def test_no_other_caller_of_the_factory_receives_them(role: str) -> None:
    """Producteur, API et arrêt d'urgence passent par la garde sans rien demander ; les autres, par la fabrique."""
    assert given(accepted(DATABASE, role)) == {}
    assert given(make_engine(DATABASE, role, None)) == {}


def test_only_the_entry_point_of_the_service_asks_for_them() -> None:
    names = {"SERVICE_LIMITS", "connect_with_limits"}
    source = ROOT / "src/traderia"
    users = {
        path.relative_to(source).as_posix()
        for path in source.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if (isinstance(node, ast.Name) and node.id in names)
        or (isinstance(node, ast.alias) and node.name in names)
        or (isinstance(node, ast.Attribute) and node.attr in names)
    }
    assert users == {"runtime/entry_point.py", "runtime/xm_stores.py", "storage/db/simulation.py"}


@pytest.mark.parametrize("store", [command_journal, exit_store_pg])
def test_the_limits_of_a_store_stay_the_shorter_ones(store: Any) -> None:
    """Un journal pose les siennes dans sa transaction : elles l'emportent, et ne doivent jamais rallonger l'attente."""
    assert timedelta() < store.DEFAULT_LOCK_TIMEOUT < timedelta(seconds=5)
    assert timedelta() < store.DEFAULT_STATEMENT_TIMEOUT < timedelta(seconds=10)
