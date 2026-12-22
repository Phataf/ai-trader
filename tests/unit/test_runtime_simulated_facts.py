"""Faits de contrôle simulés : intégrité, calendrier, coûts (``traderia.runtime.simulated_facts``).

Règles communes : ces lecteurs n'existent que pour une base ``SIMULATION`` ; un fait inconnu vaut ``None``, jamais une
valeur par défaut ; l'heure d'un fait est celle de ce qui l'établit, jamais celle de sa lecture.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.exc import OperationalError

from tests.factories import intent
from tests.fake_broker_support import fx_symbol
from tests.unit.test_runtime_control_facts import SETTINGS, Sources
from traderia.config.simulation_control import SimulatedCost, SimulationControl
from traderia.control.registry import LastSigned
from traderia.control.risk.assemble import CalendarReading, IntegrityReading, SymbolMeasures
from traderia.core.contracts import Bar, DataOrigin, Mandate
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.fake_broker import FakeSymbol
from traderia.runtime.control_facts import ControlFactsReader, RegisterFactsReader
from traderia.runtime.simulated_facts import (
    SimulatedCalendar,
    SimulatedFactsRefusedError,
    SimulatedIntegrity,
    SimulatedMeasures,
    check_same_market,
)
from traderia.storage.chained_log import ChainIntegrityError
from traderia.storage.db.backup import IntegrityReport

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 24, 13, 15, tzinfo=UTC)
ACCOUNT = "sim-fake"
SIMULATION = EnvironmentKind.SIMULATION
STEP = timedelta(minutes=15)
COST = SimulatedCost(
    symbol="EURUSD", commission_per_lot=Decimal("3.50"), spread_timeframe="M15", spread_bars=5, spread_min_bars=3
)
CONFIG = SimulationControl(
    account_ref=ACCOUNT, integrity_check_period_seconds=600, calendar_coverage_margin_minutes=240, costs=(COST,)
)


# --- intégrité ------------------------------------------------------------------------------------------------------


def report(*problems: str) -> IntegrityReport:
    return IntegrityReport(
        contracts_checked=1, streams_checked=1, ledgers_checked=1, checkpoints_verified=0, problems=problems
    )


def integrity(
    clock: FixedClock,
    verify: Callable[[], IntegrityReport] = report,
    hidden: Callable[[], frozenset[str]] = lambda: frozenset({"model_calls"}),
) -> SimulatedIntegrity:
    return SimulatedIntegrity(environment=SIMULATION, verify=verify, hidden_tables=hidden, clock=clock)


def test_a_check_that_never_ran_is_unknown() -> None:
    assert integrity(FixedClock(NOW)).reading() is None


def test_the_reading_carries_the_time_the_check_began() -> None:
    """Une vérification lente ne rajeunit pas son résultat, et une lecture tardive non plus."""
    clock = FixedClock(NOW)

    def slow() -> IntegrityReport:
        clock.advance(90)
        return report()

    checked = integrity(clock, slow)
    checked.check()
    clock.advance(3600)
    assert checked.reading() == IntegrityReading(allows_new_risk=True, checked_at=NOW)


def test_a_broken_chain_forbids_new_risk() -> None:
    checked = integrity(FixedClock(NOW), lambda: report("audit_events : chaîne rompue"))
    checked.check()
    assert checked.reading() == IntegrityReading(allows_new_risk=False, checked_at=NOW)


@pytest.mark.parametrize(
    "error",
    [
        OperationalError("SELECT 1", {}, Exception("liaison perdue")),
        ChainIntegrityError("illisible"),
        OSError("disque"),
    ],
    ids=["database", "chain", "file"],
)
def test_a_check_that_fails_is_unknown_and_replaces_a_good_result(error: Exception) -> None:
    results: list[IntegrityReport | Exception] = [report(), error]

    def verify() -> IntegrityReport:
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    checked = integrity(FixedClock(NOW), verify)
    checked.check()
    assert checked.reading() is not None
    checked.check()
    assert checked.reading() is None


def test_a_defect_of_the_check_is_never_swallowed_nor_leaves_a_good_result() -> None:
    results = [report()]
    checked = integrity(FixedClock(NOW), lambda: results.pop(0))
    checked.check()
    with pytest.raises(IndexError):
        checked.check()
    assert checked.reading() is None


def test_a_table_the_role_cannot_read_is_never_taken_as_verified() -> None:
    """``verify_database`` ne voit que ce que le rôle voit : une table cachée et non prévue rend le résultat inconnu."""
    checked = integrity(FixedClock(NOW), hidden=lambda: frozenset({"model_calls", "ledger_entries"}))
    checked.check()
    assert checked.reading() is None


def test_a_table_known_as_unverified_that_becomes_readable_changes_nothing() -> None:
    checked = integrity(FixedClock(NOW), hidden=frozenset)
    checked.check()
    assert checked.reading() == IntegrityReading(allows_new_risk=True, checked_at=NOW)


# --- calendrier -----------------------------------------------------------------------------------------------------

DECLARED = datetime(2026, 12, 24, 8, tzinfo=UTC)
FROM, UNTIL = datetime(2026, 12, 24, tzinfo=UTC), datetime(2026, 12, 25, tzinfo=UTC)
MARGIN = timedelta(minutes=240)


def calendar_file(folder: Path, events: str = "events: []") -> Path:
    path = folder / "calendar.yaml"
    path.write_text(
        f"declared_at: {DECLARED.isoformat()}\ncovered_from: {FROM.isoformat()}\n"
        f"covered_until: {UNTIL.isoformat()}\n{events}\n",
        encoding="utf-8",
    )
    return path


def calendar(path: Path, now: datetime = NOW) -> SimulatedCalendar:
    return SimulatedCalendar(environment=SIMULATION, path=path, config=CONFIG, clock=FixedClock(now))


def test_the_calendar_carries_the_declared_date_never_now(tmp_path: Path) -> None:
    assert calendar(calendar_file(tmp_path)).reading() == CalendarReading(captured_at=DECLARED, events=())


@pytest.mark.parametrize(
    ("now", "known"),
    [
        (FROM + MARGIN, True),
        (FROM + MARGIN - timedelta(microseconds=1), False),
        (UNTIL - MARGIN, True),
        (UNTIL - MARGIN + timedelta(microseconds=1), False),
        (UNTIL + timedelta(days=30), False),
    ],
    ids=["first-instant", "just-before", "last-instant", "just-after", "long-after"],
)
def test_the_calendar_is_unknown_as_soon_as_a_window_leaves_the_period(
    tmp_path: Path, now: datetime, known: bool
) -> None:
    """La fenêtre d'annonces regarde autour de maintenant : toute sa largeur doit être dans la période déclarée."""
    assert (calendar(calendar_file(tmp_path), now).reading() is not None) is known


def test_a_missing_or_unreadable_calendar_is_unknown(tmp_path: Path) -> None:
    assert calendar(tmp_path / "absent.yaml").reading() is None
    assert calendar(calendar_file(tmp_path, "events: [{name: CPI}]")).reading() is None
    assert calendar(calendar_file(tmp_path, "")).reading() is None
    broken = tmp_path / "broken.yaml"
    broken.write_bytes(b"events: \xff")
    assert calendar(broken).reading() is None


def test_a_calendar_withdrawn_or_declared_again_is_seen_without_a_restart(tmp_path: Path) -> None:
    path = calendar_file(tmp_path)
    read = calendar(path)
    assert read.reading() is not None
    again = DECLARED + timedelta(hours=3)
    path.write_text(path.read_text(encoding="utf-8").replace(DECLARED.isoformat(), again.isoformat()), encoding="utf-8")
    assert read.reading() == CalendarReading(captured_at=again, events=())
    path.write_text("", encoding="utf-8")
    assert read.reading() is None


# --- coûts et spread ------------------------------------------------------------------------------------------------


def bar(opened: datetime, spread: int, origin: DataOrigin = DataOrigin.SIMULATED) -> Bar:
    price = Decimal("1.10000")
    return Bar(
        account_ref=ACCOUNT,
        symbol="EURUSD",
        timeframe="M15",
        open_time_utc=opened,
        open=price,
        high=price,
        low=price,
        close=price,
        tick_volume=1,
        spread_points=spread,
        data_origin=origin,
    )


class Bars:
    """Dernières barres closes à ``until``, comme le port des barres."""

    def __init__(
        self, *spreads: int, origin: DataOrigin = DataOrigin.SIMULATED, late: timedelta = timedelta(0)
    ) -> None:
        last = NOW - STEP - late
        self.found = tuple(bar(last - i * STEP, s, origin) for i, s in reversed(list(enumerate(reversed(spreads)))))
        self.asked: list[tuple[str, Timeframe, datetime, int]] = []
        self.error: Exception | None = None

    def closed_bars(self, symbol: str, timeframe: Timeframe, *, until: datetime, count: int) -> tuple[Bar, ...]:
        self.asked.append((symbol, timeframe, until, count))
        if self.error is not None:
            raise self.error
        return self.found[-count:]


def symbols(commission: str = "3.50", name: str = "EURUSD") -> tuple[FakeSymbol, ...]:
    return (fx_symbol(name=name, commission_per_lot=Decimal(commission)),)


def costs(bars: Bars, broker: tuple[FakeSymbol, ...] | None = None) -> SimulatedMeasures:
    return SimulatedMeasures(
        environment=SIMULATION,
        config=CONFIG,
        broker_symbols=broker if broker is not None else symbols(),
        bars=bars,
        clock=FixedClock(NOW),
    )


def test_the_cost_is_the_commission_the_fake_broker_takes_twice() -> None:
    bars = Bars(9, 9, 12, 14, 40)
    assert costs(bars).measures(ACCOUNT, frozenset({"EURUSD"})) == {
        "EURUSD": SymbolMeasures(
            account_ref=ACCOUNT,
            symbol="EURUSD",
            data_origin=DataOrigin.SIMULATED,
            measured_at=NOW,  # clôture de la dernière barre, ici à l'instant même
            cost_per_lot=Decimal("7.00"),
            spread_reference_points=Decimal(12),
        )
    }
    assert bars.asked == [("EURUSD", "M15", NOW, 5)]


def test_the_measure_is_dated_by_its_last_bar_never_by_its_reading() -> None:
    found = costs(Bars(9, 12, 14, late=timedelta(days=3))).measures(ACCOUNT, frozenset({"EURUSD"}))
    assert found is not None and found["EURUSD"].measured_at == NOW - timedelta(days=3)


def test_too_few_bars_give_no_reference_and_no_bar_gives_no_measure() -> None:
    exact = costs(Bars(9, 12, 14)).measures(ACCOUNT, frozenset({"EURUSD"}))
    assert exact is not None and exact["EURUSD"].spread_reference_points == Decimal(12)
    few = costs(Bars(9, 12)).measures(ACCOUNT, frozenset({"EURUSD"}))
    assert few is not None and few["EURUSD"].spread_reference_points is None
    assert costs(Bars()).measures(ACCOUNT, frozenset({"EURUSD"})) == {}


def test_another_account_or_an_undeclared_symbol_has_no_measure() -> None:
    assert costs(Bars(9, 12, 14)).measures("sim-other", frozenset({"EURUSD"})) is None
    assert costs(Bars(9, 12, 14)).measures(ACCOUNT, frozenset({"XAUUSD"})) == {}


def test_a_bar_of_another_origin_stops_everything() -> None:
    with pytest.raises(SimulatedFactsRefusedError, match="SIMULATED"):
        costs(Bars(9, 12, 14, origin=DataOrigin.EXTERNAL_HISTORICAL)).measures(ACCOUNT, frozenset({"EURUSD"}))


@pytest.mark.parametrize(
    "broker",
    [symbols("3.49"), symbols("0"), symbols(name="GBPUSD"), (), symbols() + symbols(name="GBPUSD")],
    ids=["another-cost", "zero-at-the-broker", "another-symbol", "no-symbol", "one-more-symbol"],
)
def test_a_cost_the_broker_does_not_share_refuses_the_start(broker: tuple[FakeSymbol, ...]) -> None:
    """Deux nombres différents, un pour le courtier factice et un pour le contrôle, ne prouveraient rien."""
    with pytest.raises(SimulatedFactsRefusedError):
        costs(Bars(9, 12, 14), broker)


# --- composition ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", [k for k in EnvironmentKind if k is not SIMULATION])
def test_the_simulated_facts_exist_only_for_a_simulation(kind: EnvironmentKind, tmp_path: Path) -> None:
    clock = FixedClock(NOW)
    with pytest.raises(SimulatedFactsRefusedError, match="SIMULATION"):
        SimulatedIntegrity(environment=kind, verify=report, hidden_tables=frozenset, clock=clock)
    with pytest.raises(SimulatedFactsRefusedError, match="SIMULATION"):
        SimulatedCalendar(environment=kind, path=calendar_file(tmp_path), config=CONFIG, clock=clock)
    with pytest.raises(SimulatedFactsRefusedError, match="SIMULATION"):
        SimulatedMeasures(environment=kind, config=CONFIG, broker_symbols=symbols(), bars=Bars(9), clock=clock)


@pytest.mark.parametrize(
    ("account_ref", "names"),
    [("sim-other", {"EURUSD"}), (ACCOUNT, {"GBPUSD"}), (ACCOUNT, {"EURUSD", "GBPUSD"}), (ACCOUNT, set())],
    ids=["another-account", "another-symbol", "one-more-symbol", "no-symbol"],
)
def test_the_control_file_must_describe_the_market_the_producer_reads(account_ref: str, names: set[str]) -> None:
    check_same_market(CONFIG, account_ref=ACCOUNT, symbols=frozenset({"EURUSD"}))
    with pytest.raises(SimulatedFactsRefusedError):
        check_same_market(CONFIG, account_ref=account_ref, symbols=frozenset(names))


def wired(tmp_path: Path, bars: Bars) -> tuple[ControlFactsReader, RegisterFactsReader, Sources, SimulatedIntegrity]:
    sources = Sources(clock=FixedClock(NOW))
    checked = integrity(sources.clock)
    measured = costs(bars)
    full = ControlFactsReader(
        mandates=sources,
        owners=sources,
        kill_switch=sources,
        history=sources,
        settings=SETTINGS,
        clock=sources.clock,
        integrity=checked,
        calendar=calendar(calendar_file(tmp_path)),
        measures=measured,
    )
    register = RegisterFactsReader(mandates=_NoMandate(), owners=sources, clock=sources.clock, measures=measured)
    return full, register, sources, checked


class _NoMandate:
    def last_signed_entries(self, now: datetime) -> list[LastSigned[Mandate]]:
        return []


def test_the_control_port_gives_the_three_facts_and_the_register_its_costs(tmp_path: Path) -> None:
    full, register, _, checked = wired(tmp_path, Bars(9, 12, 14))
    checked.check()
    asked = intent(account_ref=ACCOUNT, symbol="EURUSD")
    facts = full.control_facts(asked, frozenset({"EURUSD"}))
    assert facts.integrity == IntegrityReading(allows_new_risk=True, checked_at=NOW)
    assert facts.calendar == CalendarReading(captured_at=DECLARED, events=())
    assert facts.measures is not None and set(facts.measures) == {"EURUSD"}
    assert register.register_facts(ACCOUNT, frozenset({"EURUSD"})).measures == facts.measures


def test_bars_that_cannot_be_read_leave_the_costs_unknown_and_the_other_facts_read(tmp_path: Path) -> None:
    bars = Bars(9, 12, 14)
    bars.error = OSError("jeu illisible")
    full, register, _, checked = wired(tmp_path, bars)
    checked.check()
    facts = full.control_facts(intent(account_ref=ACCOUNT, symbol="EURUSD"), frozenset({"EURUSD"}))
    assert facts.measures is None
    assert facts.integrity is not None and facts.calendar is not None
    assert register.register_facts(ACCOUNT, frozenset({"EURUSD"})).measures is None
