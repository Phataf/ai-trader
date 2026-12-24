"""Démarrage complet de la racine ``traderia.strategy_runtime`` sur PostgreSQL, sous ``tia_strategy``.

Garde de DEV-SIM, jeux M15 et D1 lus sur le disque, première intention, puis redémarrage. Deux faits de la garde sont
remplacés, et eux seuls : le nom de la base jetable, et le rôle de session, car le banc se connecte en administrateur
puis fait ``SET ROLE``. Le type, la révision et le rôle courant sont lus dans la base. Prouvé en CI seulement."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import Engine, text

from tests.pg_support import PgTestDatabase
from tests.strategy_start_support import SESSION, SteppingClock, run_until, small_configuration
from traderia.core.contracts import DataOrigin, TradeIntent
from traderia.storage.dataset_bars import DatasetBarsError
from traderia.storage.db.queues import PgQueue
from traderia.storage.db.records import ContractStore
from traderia.storage.db.settings import DatabaseSettings
from traderia.storage.db.simulation import (
    DEV_SIM,
    DatabaseFacts,
    SimulationDatabaseRefusedError,
    open_simulation_engine,
    read_database_facts,
)
from traderia.strategy_runtime import producer as root

pytestmark = pytest.mark.integration


@pytest.fixture
def base(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child() as database:
        yield database


def grant_revision(base: PgTestDatabase) -> None:
    """Droit posé sur DEV-SIM par son administrateur, qu'aucune migration ne donne."""
    with base.engine.begin() as connection:
        connection.execute(text("GRANT SELECT ON public.alembic_version TO tia_strategy"))


class Guarded:
    """``open_engine`` de la racine : la vraie garde, sur la base jetable."""

    def __init__(self, base: PgTestDatabase) -> None:
        self.base = base
        self.roles: list[str] = []

    def __call__(self, settings: DatabaseSettings, role: str) -> Engine:
        self.roles.append(role)

        def read(engine: Engine) -> DatabaseFacts:
            facts = read_database_facts(engine)
            assert facts.database == self.base.name
            return replace(facts, database=DEV_SIM.database, session_role=role)

        return open_simulation_engine(settings, role, connect=lambda _, name: self.base.as_role(name), read=read)


def stored(base: PgTestDatabase) -> int:
    with base.engine.connect() as connection:
        return int(connection.execute(text("SELECT count(*) FROM tia.trade_intents")).scalar_one())


def test_the_root_starts_publishes_and_starts_again_under_the_strategy_role(
    base: PgTestDatabase, tmp_path: Path
) -> None:
    grant_revision(base)
    config, clock, engine = small_configuration(tmp_path), SteppingClock(), Guarded(base)
    producer = root.open_producer(config, SESSION, clock, open_engine=engine)
    assert stored(base) == 0
    (first,) = run_until(producer, clock, bool)
    assert engine.roles == ["tia_strategy"]
    assert (first.data_origin, first.account_ref) == (DataOrigin.SIMULATED, SESSION.account_ref)

    control = base.as_role("tia_control")
    assert ContractStore(control).get(TradeIntent, intent_id=first.intent_id) == first
    (message,) = PgQueue(control, "control.intents", clock).claim("test-control")
    assert message.dedup_key == str(first.intent_id)

    again = root.open_producer(config, SESSION, clock, open_engine=engine)  # l'intention est encore valable
    assert first.expires_at > clock.now()
    assert again.step() == ()
    assert stored(base) == 1


def test_a_missing_daily_series_refuses_the_start_and_writes_nothing(base: PgTestDatabase, tmp_path: Path) -> None:
    grant_revision(base)
    config = small_configuration(tmp_path, daily=False)
    with pytest.raises(DatasetBarsError, match="aucun jeu pour l'unité D1"):
        root.open_producer(config, SESSION, SteppingClock(), open_engine=Guarded(base))
    assert stored(base) == 0


def test_an_unreadable_revision_refuses_the_start(base: PgTestDatabase, tmp_path: Path) -> None:
    with pytest.raises(SimulationDatabaseRefusedError, match="lecture impossible"):
        root.open_producer(small_configuration(tmp_path), SESSION, SteppingClock(), open_engine=Guarded(base))
    assert stored(base) == 0
