"""Les trois faits simulés sur le banc du circuit de contrôle : avec eux une entrée passe, sans l'un d'eux elle est
refusée par la règle qui le lit. Courtier factice, aucune base.

Le banc garde son compte : sa configuration de connexion n'accepte qu'un nom de compte de démonstration. La
configuration des faits simulés, qui exige ``sim-``, est donc recopiée avec ce nom, pour ce banc seulement."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path as FilePath

import pytest

from tests.control_path_support import COMMISSION, Path
from tests.control_service_support import A, D
from tests.fake_broker_support import FX, GOLD, START, fx_symbol, gold_symbol
from traderia.config.simulation_control import SimulatedCost, SimulationControl
from traderia.control.risk.rules import RULE_CALENDAR, RULE_INTEGRITY
from traderia.control_service.outcomes import Judged, NotJudged, NotJudgedCode
from traderia.control_service.ports import ControlFacts
from traderia.core.contracts import Bar, CommandStatus, DataOrigin, TradeIntent
from traderia.core.contracts.market import Timeframe
from traderia.core.provenance import EnvironmentKind
from traderia.runtime.simulated_facts import SimulatedCalendar, SimulatedIntegrity, SimulatedMeasures
from traderia.storage.db.backup import IntegrityReport

pytestmark = pytest.mark.unit

SIMULATION = EnvironmentKind.SIMULATION


def _cost(symbol: str, commission: str) -> SimulatedCost:
    return SimulatedCost(
        symbol=symbol, commission_per_lot=D(commission), spread_timeframe="M15", spread_bars=4, spread_min_bars=2
    )


CONFIG = SimulationControl(
    account_ref="sim-fake",
    integrity_check_period_seconds=600,
    calendar_coverage_margin_minutes=240,
    costs=(_cost(GOLD, str(COMMISSION)), _cost(FX, "0")),
).model_copy(update={"account_ref": A})
BROKER = (replace(gold_symbol(), commission_per_lot=COMMISSION), fx_symbol())


class Bars:
    def closed_bars(self, symbol: str, timeframe: Timeframe, *, until: datetime, count: int) -> tuple[Bar, ...]:
        price = D("2000.00")
        return tuple(
            Bar(
                account_ref=A,
                symbol=symbol,
                timeframe=timeframe,
                open_time_utc=until - timedelta(minutes=15 * i),
                open=price,
                high=price,
                low=price,
                close=price,
                tick_volume=1,
                spread_points=20,
                data_origin=DataOrigin.SIMULATED,
            )
            for i in range(count, 0, -1)
        )


class SimulatedPath(Path):
    """Le banc, avec les trois lecteurs à la place de ses valeurs écrites à la main."""

    def __init__(self, folder: FilePath, *, declared: datetime = START - timedelta(hours=1)) -> None:
        self.file = folder / "calendar.yaml"
        self.file.write_text(
            f"declared_at: {declared.isoformat()}\ncovered_from: {(START - timedelta(days=1)).isoformat()}\n"
            f"covered_until: {(START + timedelta(days=1)).isoformat()}\nevents: []\n",
            encoding="utf-8",
        )
        self.problems: tuple[str, ...] = ()
        self.with_costs = True
        super().__init__()
        self.integrity = SimulatedIntegrity(
            environment=SIMULATION,
            verify=lambda: IntegrityReport(1, 1, 1, 0, self.problems),
            hidden_tables=frozenset,
            clock=self.clock,
        )
        self.calendar = SimulatedCalendar(environment=SIMULATION, path=self.file, config=CONFIG, clock=self.clock)
        self.costs = SimulatedMeasures(
            environment=SIMULATION, config=CONFIG, broker_symbols=BROKER, bars=Bars(), clock=self.clock
        )

    def control_facts(self, i: TradeIntent, symbols: frozenset[str]) -> ControlFacts:
        return replace(
            super().control_facts(i, symbols),
            integrity=self.integrity.reading(),
            calendar=self.calendar.reading(),
            measures=self.costs.measures(i.account_ref, symbols) if self.with_costs else None,
        )


def refused(judged: object) -> set[str]:
    """Règles de risque en échec. La conformité refuse alors aussi, parce que le risque a refusé."""
    assert isinstance(judged, Judged), judged
    failed = {c.rule_id for c in judged.risk.checks if not c.passed}
    assert bool(failed) is any(not c.passed for c in judged.compliance.checks)
    return failed


def test_an_entry_passes_with_the_three_facts_and_reaches_the_fake_broker(tmp_path: FilePath) -> None:
    path = SimulatedPath(tmp_path)
    path.integrity.check()
    judged = path.judge()
    assert refused(judged) == set()
    assert isinstance(judged, Judged)
    assert path.dispatcher().dispatch(path.sign(path.intents[-1], judged)) is CommandStatus.FILLED


def test_an_integrity_never_checked_or_broken_refuses_the_entry(tmp_path: FilePath) -> None:
    path = SimulatedPath(tmp_path)
    assert refused(path.judge()) == {RULE_INTEGRITY}
    path.problems = ("audit_events : chaîne rompue",)
    path.integrity.check()
    assert refused(path.judge()) == {RULE_INTEGRITY}


def test_a_withdrawn_calendar_refuses_the_entry(tmp_path: FilePath) -> None:
    path = SimulatedPath(tmp_path)
    path.integrity.check()
    path.file.write_text("", encoding="utf-8")
    assert refused(path.judge()) == {RULE_CALENDAR}


def test_a_declaration_older_than_a_day_refuses_the_entry_inside_its_period(tmp_path: FilePath) -> None:
    """La règle d'âge existante s'applique à la date déclarée : une déclaration ne vaut qu'un jour."""
    path = SimulatedPath(tmp_path, declared=START - timedelta(hours=25))
    path.integrity.check()
    assert path.calendar.reading() is not None
    assert refused(path.judge()) == {RULE_CALENDAR}


def test_unknown_costs_refuse_the_entry(tmp_path: FilePath) -> None:
    path = SimulatedPath(tmp_path)
    path.integrity.check()
    path.with_costs = False
    judged = path.judge()
    assert isinstance(judged, NotJudged) and judged.code is NotJudgedCode.RISK_INPUT_UNKNOWN


def test_control_counts_exactly_the_commission_the_fake_broker_takes(tmp_path: FilePath) -> None:
    path = SimulatedPath(tmp_path)
    path.integrity.check()
    path.enter()
    (held,) = path.broker.positions()
    volume = held.volume
    assert path.dispatcher().dispatch(path.closing(held)) is CommandStatus.FILLED
    taken = -sum((d.commission for d in path.broker.history_deals(0, 2**31)), D(0))
    counted = path.costs.measures(A, frozenset({GOLD}))
    assert counted is not None
    cost = counted[GOLD].cost_per_lot
    assert cost is not None and taken == cost * volume > 0
