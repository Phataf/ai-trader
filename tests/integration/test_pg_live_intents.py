"""Livre prudent du producteur sur PostgreSQL : ``ContractStore.live_intents``, lue sous ``tia_strategy``.

Le rôle de la stratégie ne lit pas les commandes (migration 0014) : la relecture du producteur ne touche que
``tia.trade_intents``. Elle rend les intentions du compte encore valables à ``now``, dans l'ordre de création ; une
ligne altérée lève ``RecordIntegrityError``. Prouvé en CI seulement, sur une base jetable.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from tests.factories import NOW, intent
from tests.lab_backtest_support import bar
from tests.pg_support import PgTestDatabase
from tests.strategy_start_support import SESSION
from traderia.config.strategy_sim import load_strategy_sim_config
from traderia.core.contracts import Bar, DataOrigin, TradeIntent
from traderia.core.contracts.market import Timeframe
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.storage.db.records import ContractStore, RecordIntegrityError
from traderia.storage.db.settings import DatabaseSettings
from traderia.strategy_runtime import producer as root

pytestmark = pytest.mark.integration

STRATEGY = Path(__file__).resolve().parents[2] / "config" / "ops" / "strategy-sim.yaml"
HOUR = timedelta(hours=1)


def account() -> str:
    return f"sim-live{uuid4().hex[:10]}"


def put(store: ContractStore, account_ref: str, **over: Any) -> TradeIntent:
    the_intent = intent(account_ref=account_ref, **over)
    store.put(the_intent)
    return the_intent


def test_the_strategy_role_cannot_read_the_commands(pg_db: PgTestDatabase) -> None:
    """Pourquoi la lecture du contrôle (``intent_history``) ne convient pas au producteur."""
    with pytest.raises(DBAPIError), pg_db.as_role("tia_strategy").connect() as connection:
        connection.execute(text("SELECT count(*) FROM tia.order_commands"))


def test_only_the_intents_still_alive_of_the_account_under_the_strategy_role(pg_db: PgTestDatabase) -> None:
    strategy = ContractStore(pg_db.as_role("tia_strategy"))
    ref, other = account(), account()
    first = put(strategy, ref, created_at=NOW - timedelta(minutes=10), expires_at=NOW + timedelta(seconds=1))
    second = put(strategy, ref, created_at=NOW - timedelta(minutes=5), expires_at=NOW + timedelta(minutes=10))
    put(strategy, ref, created_at=NOW - timedelta(minutes=20), expires_at=NOW)  # échue à now
    put(strategy, other, created_at=NOW - timedelta(minutes=5), expires_at=NOW + timedelta(minutes=10))
    assert strategy.live_intents(ref, now=NOW) == (first, second)
    assert strategy.live_intents(account(), now=NOW) == ()


def test_an_altered_row_is_refused(pg_db: PgTestDatabase) -> None:
    strategy = ContractStore(pg_db.as_role("tia_strategy"))
    ref = account()
    item = put(strategy, ref, expires_at=NOW + timedelta(minutes=10))
    with pg_db.engine.begin() as connection:
        connection.execute(text("ALTER TABLE tia.trade_intents DISABLE TRIGGER USER"))
        connection.execute(
            text("UPDATE tia.trade_intents SET payload_sha256 = :s WHERE intent_id = :i"),
            {"s": "0" * 64, "i": item.intent_id},
        )
        connection.execute(text("ALTER TABLE tia.trade_intents ENABLE TRIGGER USER"))
    with pytest.raises(RecordIntegrityError):
        strategy.live_intents(ref, now=NOW)


# --- par la racine elle-même : le test du producteur sur PostgreSQL ne passait pas par elle ------------------------


class OneClosedBar:
    """Une barre close par série et par unité : la racine contrôle chaque série lue par la stratégie."""

    data_origin = DataOrigin.SIMULATED

    def closed_bars(self, symbol: str, timeframe: Timeframe, *, until: datetime, count: int) -> tuple[Bar, ...]:
        return (bar(until - timedelta(days=1), "1.1", "1.2", "1.0", "1.1", symbol=symbol, timeframe=timeframe),)


def test_the_root_opens_the_producer_under_the_strategy_role(pg_db: PgTestDatabase) -> None:
    config = load_strategy_sim_config(STRATEGY)
    strategy = ContractStore(pg_db.as_role("tia_strategy"))
    put(strategy, SESSION.account_ref, intent_id=uuid7(), data_origin=DataOrigin.SIMULATED, expires_at=NOW + HOUR)
    opened: list[str] = []

    def engine(_: DatabaseSettings, role: str) -> Engine:
        opened.append(role)
        return pg_db.as_role(role)

    root.open_producer(config, SESSION, FixedClock(NOW), open_engine=engine, open_bars=lambda *_: OneClosedBar())
    assert opened == ["tia_strategy"]
