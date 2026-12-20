"""Porte 2 (REFERENCE § 16) : critères préenregistrés, sans test de significativité, sur un résultat de backtest.

G1 gain net positif après coûts ; G2 encore positif avec des spreads multipliés par 1,5 ; G3 positif sur au moins deux
sous-périodes sur trois ; G4 au moins 150 trades ; G5 historique externe ou XM. La provenance se lit dans le résultat,
jamais dans un argument. Le rapport n'admet rien : l'entrée en démo reste une décision du propriétaire.

Les trades sont fabriqués par le test sur un vrai rapport de backtest simulé : ces tests vérifient le calcul des
critères, jamais un avantage de marché.
"""

from __future__ import annotations

import dataclasses
import inspect
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from uuid import uuid4

import pytest

from tests.lab_backtest_support import SIM_SYMBOL
from tests.unit.test_lab_backtest_runner import Lab
from traderia.core.contracts import DataOrigin, OrderType, Side
from traderia.lab.backtest import BacktestReport
from traderia.lab.backtest.gate2 import (
    GATE2_MIN_TRADES,
    GATE2_SOURCES,
    Gate2Error,
    Gate2Report,
    assess_gate2,
    gate2_subperiods,
)
from traderia.lab.backtest.records import TradeRecord
from traderia.lab.validation import Subperiod, TradingCalendar

pytestmark = pytest.mark.unit

D = Decimal


@pytest.fixture(scope="module")
def base(tmp_path_factory: pytest.TempPathFactory) -> BacktestReport:
    lab = Lab(Path(tmp_path_factory.mktemp("gate2")))
    return lab.run(lab.request())


def region(report: BacktestReport) -> tuple[datetime, datetime]:
    return report.exposure.start, report.exposure.end


def weekdays(start: datetime, end: datetime) -> TradingCalendar:
    first, last = start.date(), end.date()
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    return TradingCalendar(tuple(day for day in days if day.weekday() < 5))


def thirds(report: BacktestReport) -> tuple[Subperiod, ...]:
    start, end = region(report)
    return gate2_subperiods(weekdays(start, end), start, end)


def trade(ticket: int, closed_at: datetime, net: str) -> TradeRecord:
    return TradeRecord(
        ticket=ticket,
        intent_id=uuid4(),
        symbol=SIM_SYMBOL,
        side=Side.BUY,
        order_type=OrderType.MARKET,
        requested_volume=D("0.01"),
        volume=D("0.01"),
        partial_fill=False,
        opened_at=closed_at - timedelta(minutes=30),
        entry_price=D("1.10000"),
        initial_stop=D("1.09900"),
        take_profit=None,
        closed_at=closed_at,
        exit_price=D("1.10000"),
        exit_reason="CLOSE",
        risk_money=D(10),
        price_pnl=D(net),
        spread_cost=D(0),
        slippage_cost=D(0),
        commission=D(0),
        swap=D(0),
    )


def spread_over(subperiods: Sequence[Subperiod], nets: Sequence[Sequence[str]]) -> list[TradeRecord]:
    """Des trades dans chaque sous-période, aux gains nets donnés, à l'intérieur du segment."""
    trades: list[TradeRecord] = []
    for period, values in zip(subperiods, nets, strict=True):
        step = (period.segment.end - period.segment.start) / (len(values) + 1)
        for i, net in enumerate(values, start=1):
            trades.append(trade(len(trades) + 1, period.segment.start + step * i, net))
    return trades


def with_trades(
    report: BacktestReport,
    realistic: Sequence[TradeRecord],
    stress: Sequence[TradeRecord] | None = None,
    *,
    origins: tuple[DataOrigin, ...] | None = None,
) -> BacktestReport:
    outcomes = dict(report.outcomes)
    outcomes["REALISTIC"] = dataclasses.replace(outcomes["REALISTIC"], trades=tuple(realistic))
    outcomes["SPREAD_STRESS"] = dataclasses.replace(
        outcomes["SPREAD_STRESS"], trades=tuple(realistic if stress is None else stress)
    )
    result = report.result if origins is None else report.result.model_copy(update={"data_origins": origins})
    return dataclasses.replace(report, outcomes=outcomes, result=result)


def even(count: int, net: str = "1") -> list[list[str]]:
    """``count`` trades répartis sur les trois tiers, chacun au gain net ``net``."""
    sizes = [count // 3, count // 3, count - 2 * (count // 3)]
    return [[net] * size for size in sizes]


EXTERNAL = (DataOrigin.EXTERNAL_HISTORICAL,)


def met(report: Gate2Report) -> dict[str, bool]:
    return {c.code: c.met for c in report.criteria}


# --- sous-périodes ------------------------------------------------------------------------------------------------


def test_thirds_cover_the_region_contiguously_with_equal_trading_days(base: BacktestReport) -> None:
    start, end = region(base)
    calendar = weekdays(start, end)
    subperiods = gate2_subperiods(calendar, start, end)
    assert len(subperiods) == 3
    assert subperiods[0].segment.start == start and subperiods[-1].segment.end == end
    assert all(a.segment.end == b.segment.start for a, b in pairwise(subperiods))
    days = [p.segment.trading_days for p in subperiods]
    assert sum(days) == len(calendar.within(start, end))
    assert days[0] == days[1] == len(calendar.within(start, end)) // 3
    assert gate2_subperiods(calendar, start, end) == subperiods  # fixées par la région, avant toute lecture


def test_a_region_of_fewer_than_three_trading_days_is_refused() -> None:
    calendar = TradingCalendar((date(2026, 1, 5), date(2026, 1, 6)))
    first = datetime(2026, 1, 5, tzinfo=UTC)
    with pytest.raises(Gate2Error, match="trois sous-périodes"):
        gate2_subperiods(calendar, first, first + timedelta(days=2))


# --- critères -----------------------------------------------------------------------------------------------------


def test_all_criteria_met_still_admit_nothing(base: BacktestReport) -> None:
    report = assess_gate2(with_trades(base, spread_over(thirds(base), even(150)), origins=EXTERNAL), thirds(base))
    assert report.all_met
    assert set(met(report).values()) == {True}
    assert report.data_origin is DataOrigin.EXTERNAL_HISTORICAL
    assert not any(name.startswith(("admit", "promote", "set_status")) for name in dir(report))
    text = report.text()
    assert "décision du propriétaire" in text
    assert "EXTERNAL_HISTORICAL" in text


@pytest.mark.parametrize(("count", "expected"), [(GATE2_MIN_TRADES - 1, False), (GATE2_MIN_TRADES, True)])
def test_at_least_150_trades(base: BacktestReport, count: int, expected: bool) -> None:
    assert GATE2_MIN_TRADES == 150
    trades = spread_over(thirds(base), even(count))
    report = assess_gate2(with_trades(base, trades, origins=EXTERNAL), thirds(base))
    assert report.n_trades == count
    assert met(report)["G4_MIN_TRADES"] is expected


def test_a_partially_closed_position_counts_once(base: BacktestReport) -> None:
    trades = spread_over(thirds(base), even(150))
    split = dataclasses.replace(trades[-1], price_pnl=D("0.5"), exit_reason="PARTIAL_CLOSE", partial_fill=True)
    report = assess_gate2(with_trades(base, [*trades, split], origins=EXTERNAL), thirds(base))
    assert report.n_trades == 150


def test_a_net_gain_of_exactly_zero_is_not_positive(base: BacktestReport) -> None:
    nets = [["1"] * 50, ["-1"] * 50, ["0"] * 50]
    report = assess_gate2(with_trades(base, spread_over(thirds(base), nets), origins=EXTERNAL), thirds(base))
    assert report.net_realistic == 0
    assert met(report)["G1_NET_AFTER_COSTS"] is False


def test_the_spread_stress_is_judged_on_its_own_trades(base: BacktestReport) -> None:
    subperiods = thirds(base)
    realistic = spread_over(subperiods, even(150, "1"))
    stressed = spread_over(subperiods, even(150, "-0.1"))
    report = assess_gate2(with_trades(base, realistic, stressed, origins=EXTERNAL), subperiods)
    assert (met(report)["G1_NET_AFTER_COSTS"], met(report)["G2_SPREAD_STRESS"]) == (True, False)
    assert report.spread_multiplier >= D("1.5")


def test_a_spread_multiplier_below_one_and_a_half_is_refused(base: BacktestReport) -> None:
    weak = tuple(
        s.model_copy(update={"spread_multiplier": D("1.4")}) if s.scenario == "SPREAD_STRESS" else s
        for s in base.result.cost_scenarios
    )
    report = dataclasses.replace(base, result=base.result.model_copy(update={"cost_scenarios": weak}))
    with pytest.raises(Gate2Error, match="1,5"):
        assess_gate2(with_trades(report, spread_over(thirds(base), even(150)), origins=EXTERNAL), thirds(base))


@pytest.mark.parametrize(
    ("nets", "expected"),
    [
        ([["1"] * 50, ["1"] * 50, ["-1"] * 50], True),
        ([["1"] * 50, ["-1"] * 50, ["-1"] * 50], False),
        ([["3"] * 50, ["-1"] * 50, ["0"] * 50], False),  # un tiers à gain nul n'est pas positif
    ],
)
def test_at_least_two_of_three_subperiods_positive(base: BacktestReport, nets: list[list[str]], expected: bool) -> None:
    report = assess_gate2(with_trades(base, spread_over(thirds(base), nets), origins=EXTERNAL), thirds(base))
    assert met(report)["G3_SUBPERIODS"] is expected
    assert len(report.subperiod_net) == 3


def test_a_trade_closed_outside_the_region_is_refused(base: BacktestReport) -> None:
    _, end = region(base)
    trades = [*spread_over(thirds(base), even(150)), trade(999, end + timedelta(days=1), "1")]
    with pytest.raises(Gate2Error, match="hors de la région"):
        assess_gate2(with_trades(base, trades, origins=EXTERNAL), thirds(base))


def test_subperiods_must_be_the_three_thirds_of_the_read_region(base: BacktestReport) -> None:
    subperiods = thirds(base)
    trades = spread_over(subperiods, even(150))
    with pytest.raises(Gate2Error, match="trois sous-périodes"):
        assess_gate2(with_trades(base, trades, origins=EXTERNAL), subperiods[:2])
    start, end = region(base)
    later = gate2_subperiods(weekdays(start, end), start + timedelta(days=1), end)
    with pytest.raises(Gate2Error, match="région lue"):
        assess_gate2(with_trades(base, trades, origins=EXTERNAL), later)


# --- provenance (règle 8) -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("origins", "weakest", "expected"),
    [
        ((DataOrigin.SIMULATED,), DataOrigin.SIMULATED, False),
        ((DataOrigin.EXTERNAL_HISTORICAL,), DataOrigin.EXTERNAL_HISTORICAL, True),
        ((DataOrigin.XM_DEMO,), DataOrigin.XM_DEMO, True),
        ((DataOrigin.XM_DEMO, DataOrigin.SIMULATED), DataOrigin.SIMULATED, False),
        ((DataOrigin.EXTERNAL_HISTORICAL, DataOrigin.SIMULATED), DataOrigin.SIMULATED, False),
    ],
)
def test_the_source_is_read_from_the_result_and_shown(
    base: BacktestReport, origins: tuple[DataOrigin, ...], weakest: DataOrigin, expected: bool
) -> None:
    report = assess_gate2(with_trades(base, spread_over(thirds(base), even(150)), origins=origins), thirds(base))
    assert report.data_origin is weakest
    assert met(report)["G5_DATA_SOURCE"] is expected
    assert weakest.value in report.text().splitlines()[0]  # bandeau : la provenance en tête du rapport


def test_external_and_xm_history_are_the_admitted_sources() -> None:
    """G5 : historique externe ou XM, rien d'autre."""
    assert frozenset(o for o in DataOrigin if o is not DataOrigin.SIMULATED) == GATE2_SOURCES


def test_a_simulated_report_is_headed_as_a_technical_proof(base: BacktestReport) -> None:
    report = assess_gate2(with_trades(base, spread_over(thirds(base), even(150))), thirds(base))
    assert base.result.data_origins == (DataOrigin.SIMULATED,)
    assert not report.all_met
    banner = report.text().splitlines()[0]
    assert "SIMULATED" in banner and "jamais une mesure XM" in banner


def test_no_caller_can_declare_the_data_origin() -> None:
    parameters = inspect.signature(assess_gate2).parameters
    assert list(parameters) == ["report", "subperiods"]
