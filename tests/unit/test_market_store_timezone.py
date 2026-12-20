"""Sessions DuckDB du magasin de marché en UTC, quel que soit le fuseau de la machine.

DuckDB rend les ``TIMESTAMPTZ`` dans le fuseau de sa session, qui vaut par défaut celui de la machine. Ces tests
simulent une machine à décalage non nul (``Europe/Paris``, fuseau fictif de test) : chaque connexion ouverte reçoit ce
fuseau avant que le magasin ne s'en serve. Données fictives, ``data_origin = SIMULATED``.
"""

from __future__ import annotations

import ast
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import TracebackType
from typing import Any

import duckdb
import pytest

from traderia.core.contracts import DataOrigin
from traderia.core.contracts.market import Bar, Tick
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.storage import market as market_module
from traderia.storage.market import MarketStore, initialize_root

DAY = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)  # hiver : Paris à UTC + 1 h
SUMMER = datetime(2026, 7, 6, 9, 0, tzinfo=UTC)  # été : Paris à UTC + 2 h
SIM = DataOrigin.SIMULATED
TEST_ZONE = "Europe/Paris"
SOURCE = Path(market_module.__file__)
HELPER = "_utc_connection"
"""Seule fonction du magasin autorisée à ouvrir une connexion DuckDB."""


class Session:
    """Connexion enveloppée : note le fuseau de la session à sa fermeture."""

    def __init__(self, connection: duckdb.DuckDBPyConnection, zones: list[str]) -> None:
        self._connection = connection
        self._zones = zones

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)

    def __enter__(self) -> Session:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, traceback: TracebackType | None
    ) -> None:
        self.close()

    def close(self) -> None:
        row = self._connection.execute("SELECT current_setting('TimeZone')").fetchone()
        assert row is not None
        self._zones.append(str(row[0]))
        self._connection.close()


@pytest.fixture
def zones(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Fuseaux des sessions fermées ; chaque connexion part dans le fuseau fictif de test."""
    seen: list[str] = []
    original = duckdb.connect

    def connect(*args: Any, **kwargs: Any) -> Session:
        connection = original(*args, **kwargs)
        connection.execute(f"SET TimeZone = '{TEST_ZONE}'")
        return Session(connection, seen)

    monkeypatch.setattr(duckdb, "connect", connect)  # le magasin lit `duckdb.connect` à chaque appel
    return seen


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(DAY + timedelta(hours=1))


@pytest.fixture
def store(tmp_path: Path, clock: FixedClock) -> MarketStore:
    initialize_root(tmp_path / "market", EnvironmentKind.SIMULATION, clock)
    return MarketStore(tmp_path / "market", clock, kind=EnvironmentKind.SIMULATION)


def bar(opened: datetime) -> Bar:
    return Bar(
        account_ref="sim-a",
        symbol="XAUUSD",
        timeframe="M5",
        open_time_utc=opened,
        open=Decimal("2650.1"),
        high=Decimal("2652.3"),
        low=Decimal("2649.9"),
        close=Decimal("2651.0"),
        tick_volume=120,
        spread_points=18,
        data_origin=SIM,
    )


def tick(ms: int) -> Tick:
    return Tick(
        account_ref="sim-a",
        symbol="XAUUSD",
        time_msc=1_796_000_000_000 + ms,
        time_utc=DAY + timedelta(milliseconds=ms),
        bid=Decimal("2650.10"),
        ask=Decimal("2650.35"),
        flags=6,
        data_origin=SIM,
    )


def test_a_store_session_runs_in_utc_whatever_the_machine_zone(store: MarketStore, zones: list[str]) -> None:
    with store.connect() as connection:
        row = connection.execute("SELECT current_setting('TimeZone')").fetchone()
    assert row is not None and row[0] == "UTC"
    assert zones == ["UTC"]


@pytest.mark.parametrize("opened", [DAY, SUMMER])
def test_bars_read_back_are_utc_contracts_at_the_written_instants(
    tmp_path: Path, zones: list[str], opened: datetime
) -> None:
    """Lecture comme celle du backtest (``connect``) et comme celle des contrôles (``as_of``)."""
    clock = FixedClock(opened + timedelta(hours=1))
    initialize_root(tmp_path / "market", EnvironmentKind.SIMULATION, clock)
    store = MarketStore(tmp_path / "market", clock, kind=EnvironmentKind.SIMULATION)
    written = bar(opened)
    store.write("bars", [written])
    with store.connect() as connection:
        rows = connection.execute("SELECT open_time_utc FROM bars").fetchall()
    assert [row[0] for row in rows] == [opened]
    assert all(row[0].utcoffset() == timedelta(0) for row in rows)
    read = Bar.model_validate({**written.model_dump(), "open_time_utc": rows[0][0]})  # refusé si décalage non nul
    assert read == written
    table = store.as_of("bars", opened + timedelta(minutes=5), origins=[SIM])
    [value] = table.column("open_time_utc").to_pylist()
    assert value == opened and value.utcoffset() == timedelta(0)
    assert str(table.schema.field("open_time_utc").type.tz) == "UTC"
    assert zones and set(zones) == {"UTC"}


def test_compaction_sessions_run_in_utc(store: MarketStore, clock: FixedClock, zones: list[str]) -> None:
    store.write("ticks", [tick(0), tick(5)])
    clock.advance(60)
    store.write("ticks", [tick(5), tick(9)])
    clock.advance(86_400)
    zones.clear()
    [result] = store.compact("ticks")
    assert (result.rows_in, result.rows_out) == (3, 3)
    assert zones == ["UTC"]  # la session de dédoublonnage


def test_every_duckdb_connection_of_the_store_goes_through_the_utc_helper() -> None:
    """Toute connexion ouverte hors de ``_utc_connection`` échappe à ``SET TimeZone = 'UTC'``."""
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    owners: list[str] = []
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef):
            continue
        for node in ast.walk(function):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "connect"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "duckdb"
            ):
                owners.append(function.name)
    assert owners == [HELPER], owners
    helper = next(f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name == HELPER)
    assert "SET TimeZone = 'UTC'" in ast.unparse(helper)
