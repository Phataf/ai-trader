"""Le service simulé demande, sous ``tia_exec``, la même limite d'inactivité que le service XM.

Aucune connexion ne s'ouvre ici. L'effet sur le serveur se prouve dans ``tests/integration/test_pg_idle_limit.py``.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from sqlalchemy import Engine

from tests.factories import NOW
from tests.simulated_service_support import ROOT
from traderia.config.simulation_market import SimulationMarket
from traderia.core.ports import Clock, FixedClock
from traderia.runtime import entry_point
from traderia.runtime.simulated_service import SimulatedWorld
from traderia.runtime.simulated_stores import CONTROL_ROLE, EXECUTION_ROLE
from traderia.storage.db.settings import DatabaseSettings

pytestmark = pytest.mark.unit


def test_only_the_execution_connection_is_limited_and_before_its_first_use(monkeypatch: pytest.MonkeyPatch) -> None:
    """La garde lit la base aussitôt, et sa connexion reste en service : la limite se pose donc avant elle."""
    monkeypatch.chdir(ROOT)
    done: list[tuple[str, str]] = []

    def capped(engine: Engine, role: str) -> Engine:
        done.append(("limite", role))
        return engine

    def guarded(settings: DatabaseSettings, role: str, *, connect: Callable[[DatabaseSettings, str], Engine]) -> Engine:
        engine = connect(settings, role)
        done.append(("première lecture", role))
        return engine

    def no_market(market: SimulationMarket, clock: Clock) -> SimulatedWorld:
        raise AssertionError("aucun marché ne s'ouvre ici")

    monkeypatch.setattr(entry_point, "cap_idle_transactions", capped)
    monkeypatch.setattr(entry_point, "open_simulation_engine", guarded)
    with entry_point.opened_service(FixedClock(NOW), open_market=no_market):
        assert done == [
            ("première lecture", CONTROL_ROLE),
            ("limite", EXECUTION_ROLE),
            ("première lecture", EXECUTION_ROLE),
        ]
