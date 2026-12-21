"""Garde de démarrage d'un processus de simulation (ADR 0044, amendement 1) : la seule base admise est celle de
DEV-SIM. Hôte, port, nom, mode TLS, type, rôle de session et révision sont exigés un par un ; une lecture impossible est
aussi un refus. Tout se joue ici avec des faux : aucun test n'ouvre de connexion."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.migrate import head_revision
from traderia.storage.db.settings import DatabaseSettings
from traderia.storage.db.simulation import (
    DEV_SIM,
    DatabaseFacts,
    SimulationDatabaseRefusedError,
    SimulationTarget,
    open_simulation_engine,
    simulation_refusals,
)

pytestmark = pytest.mark.unit

ROLE = "tia_strategy"
SETTINGS = DatabaseSettings(
    host="127.0.0.1",
    port=5436,
    database="traderia_sim",
    admin_role="traderia_sim_admin",
    sslmode="disable",
    container_name="traderia-sim-pg16",
)
FACTS = DatabaseFacts(
    database="traderia_sim",
    session_role=ROLE,
    current_role=ROLE,
    kind=EnvironmentKind.SIMULATION,
    revision=head_revision(),
)


def test_the_target_is_dev_sim_and_nothing_else() -> None:
    target = DEV_SIM
    assert (target.host, target.port, target.database) == ("127.0.0.1", 5436, "traderia_sim")
    assert isinstance(target, SimulationTarget)


def test_the_expected_database_is_accepted() -> None:
    assert simulation_refusals(SETTINGS, FACTS, ROLE) == ()


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"host": "127.0.0.2"}, "hôte"),
        ({"host": "localhost"}, "hôte"),
        ({"port": 5434}, "port"),  # la base du propriétaire
        ({"database": "traderia_dev"}, "base"),
        ({"sslmode": "prefer"}, "sslmode"),
    ],
)
def test_other_settings_are_refused_before_any_connection(change: dict[str, Any], named: str) -> None:
    settings = SETTINGS.model_copy(update=change)
    assert any(named in reason for reason in simulation_refusals(settings, FACTS, ROLE))

    def never(*_: object) -> Any:
        raise AssertionError("aucune connexion ne doit s'ouvrir")

    with pytest.raises(SimulationDatabaseRefusedError, match=named):
        open_simulation_engine(settings, ROLE, connect=never, read=never)


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"database": "traderia_dev"}, "base"),  # une autre base sur le même hôte et le même port
        ({"kind": EnvironmentKind.OPERATIONAL}, "SIMULATION"),
        ({"kind": None}, "SIMULATION"),
        ({"session_role": "traderia_sim_admin"}, "rôle"),
        ({"current_role": "tia_control"}, "rôle"),
        ({"revision": "0016"}, "révision"),
        ({"revision": None}, "révision"),
    ],
)
def test_each_fact_read_in_the_database_is_required(change: dict[str, Any], named: str) -> None:
    facts = replace(FACTS, **change)
    assert any(named in reason for reason in simulation_refusals(SETTINGS, facts, ROLE))
    engine: Any = FakeEngine()
    with pytest.raises(SimulationDatabaseRefusedError, match=named):
        open_simulation_engine(SETTINGS, ROLE, connect=lambda *_: engine, read=lambda _: facts)
    assert engine.disposed


class FakeEngine:
    def __init__(self) -> None:
        self.disposed = False

    def dispose(self) -> None:
        self.disposed = True


@pytest.mark.parametrize("error", [ConnectionError("injoignable"), PermissionError("lecture refusée")])
def test_an_impossible_read_is_a_refusal(error: Exception) -> None:
    engine: Any = FakeEngine()

    def failing(_: object) -> DatabaseFacts:
        raise error

    with pytest.raises(SimulationDatabaseRefusedError, match="lecture"):
        open_simulation_engine(SETTINGS, ROLE, connect=lambda *_: engine, read=failing)
    assert engine.disposed


def test_the_accepted_engine_is_the_one_that_was_checked() -> None:
    engine: Any = FakeEngine()
    asked: list[tuple[DatabaseSettings, str]] = []

    def connect(settings: DatabaseSettings, role: str) -> Any:
        asked.append((settings, role))
        return engine

    opened: Any = open_simulation_engine(SETTINGS, ROLE, connect=connect, read=lambda _: FACTS)
    assert opened is engine
    assert asked == [(SETTINGS, ROLE)] and not engine.disposed


@pytest.mark.parametrize("role", ["traderia_sim_admin", "tia_lab", "tia_ops", "postgres"])
def test_only_the_roles_opened_on_dev_sim_may_start(role: str) -> None:
    facts = replace(FACTS, session_role=role, current_role=role)
    assert any("rôle" in reason for reason in simulation_refusals(SETTINGS, facts, role))


def test_every_refusal_is_listed_and_no_value_of_the_database_leaks() -> None:
    facts = replace(FACTS, database="autre_base", kind=None, revision="0001")
    reasons = simulation_refusals(SETTINGS, facts, ROLE)
    assert len(reasons) == 3
    assert all("autre_base" not in reason for reason in reasons)
