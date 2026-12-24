"""Rapport exploratoire, distinct de la porte 2 : mêmes mesures (recopiées de ``assess_gate2``), titre fixe « Rapport
exploratoire, non admissible », provenance la plus faible en tête, profondeur et nombre de trades affichés, aucun
verdict, aucun seuil relâché, aucune admission. Il s'exécute sous la profondeur de la porte 2 et le dit. Une région qui
chevauche la période déjà vue par le cadrage (2025-01-01 → 2026-05-25) est refusée (embargo).

Les trades sont fabriqués par le test sur un vrai rapport de backtest simulé, déplacé hors de la période déjà vue : ces
tests vérifient la présentation et les mesures, jamais un avantage de marché.
"""

from __future__ import annotations

import inspect
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.unit.test_lab_backtest_runner import Lab
from tests.unit.test_lab_gate2 import even, spread_over, weekdays, with_trades
from traderia.cli.lab import read_declarations
from traderia.core.contracts import DataOrigin
from traderia.lab.backtest import BacktestReport
from traderia.lab.backtest.exploratory import (
    EXPLORATORY_TITLE,
    NO_PROFITABILITY_PROOF,
    SEEN_UNTIL,
    ExploratoryError,
    ExploratoryReport,
    explore,
)
from traderia.lab.backtest.gate2 import (
    GATE2_EXPOSED_FROM,
    GATE2_MIN_DEPTH_TRADING_DAYS,
    Gate2Error,
    assess_gate2,
    gate2_subperiods,
)
from traderia.lab.validation import TradingCalendar

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
CADRAGE = REPO / "research/declarations/cadrage-ftmo.yaml"
BEFORE = (datetime(2024, 1, 8, tzinfo=UTC), datetime(2024, 2, 7, tzinfo=UTC))  # avant la période déjà vue
AFTER = (datetime(2026, 6, 8, tzinfo=UTC), datetime(2026, 7, 8, tzinfo=UTC))  # après elle
VERDICT_WORDS = re.compile(r"\b(tenue?s?|admise?s?|réussie?s?)\b", re.IGNORECASE)


@pytest.fixture(scope="module")
def base(tmp_path_factory: pytest.TempPathFactory) -> BacktestReport:
    lab = Lab(Path(tmp_path_factory.mktemp("exploratory")))
    return lab.run(lab.request())


def moved(report: BacktestReport, start: datetime, end: datetime) -> BacktestReport:
    """Le même rapport, sa région lue déplacée ; les trades sont ensuite placés dans la nouvelle région."""
    exposure = report.exposure.model_copy(update={"start": start, "end": end})
    return BacktestReport(result=report.result, run=report.run, exposure=exposure, outcomes=report.outcomes)


def sample(
    base: BacktestReport,
    region: tuple[datetime, datetime] = BEFORE,
    count: int = 40,
    *,
    origins: tuple[DataOrigin, ...] | None = None,
) -> tuple[BacktestReport, TradingCalendar]:
    start, end = region
    calendar = weekdays(start, end)
    thirds = gate2_subperiods(calendar, start, end)
    report = with_trades(moved(base, start, end), spread_over(thirds, even(count)), origins=origins)
    return report, calendar


# --- mêmes mesures que la porte 2 ---------------------------------------------------------------------------------


def test_the_measures_are_those_of_gate_2(base: BacktestReport) -> None:
    report, calendar = sample(base)
    gate = assess_gate2(report, gate2_subperiods(calendar, *BEFORE))
    found = explore(report, calendar)
    assert isinstance(found, ExploratoryReport)
    assert (found.experiment_id, found.result_id, found.data_origin) == (
        gate.experiment_id,
        gate.result_id,
        gate.data_origin,
    )
    assert (found.n_trades, found.net_realistic, found.net_spread_stress) == (
        gate.n_trades,
        gate.net_realistic,
        gate.net_spread_stress,
    )
    assert (found.spread_multiplier, found.subperiod_net, found.mean_r) == (
        gate.spread_multiplier,
        gate.subperiod_net,
        gate.mean_r,
    )
    assert found.n_trades == 40


def test_no_verdict_and_no_admission_method(base: BacktestReport) -> None:
    found = explore(*sample(base))
    names = {name for name in dir(found) if not name.startswith("_")}
    assert not names & {"criteria", "all_met", "met"}
    assert not [name for name in names if name.startswith(("admit", "promote", "set_status"))]


# --- présentation ---------------------------------------------------------------------------------------------------


def test_the_first_two_lines_are_fixed(base: BacktestReport) -> None:
    lines = explore(*sample(base)).text().splitlines()
    assert "SIMULATED" in lines[0] and "jamais une mesure XM" in lines[0]
    assert lines[1] == EXPLORATORY_TITLE == "Rapport exploratoire, non admissible"


@pytest.mark.parametrize("origins", [(DataOrigin.SIMULATED,), (DataOrigin.EXTERNAL_HISTORICAL,)])
def test_the_third_line_says_nothing_here_proves_a_real_profit(
    base: BacktestReport, origins: tuple[DataOrigin, ...]
) -> None:
    """Quelle que soit la provenance, la mention est en tête, avant toute mesure."""
    lines = explore(*sample(base, origins=origins)).text().splitlines()
    assert lines[2] == NO_PROFITABILITY_PROOF == "Ce rapport ne prouve aucune rentabilité réelle."


def test_the_weakest_origin_heads_the_text(base: BacktestReport) -> None:
    origins = (DataOrigin.EXTERNAL_HISTORICAL, DataOrigin.SIMULATED)
    found = explore(*sample(base, origins=origins))
    assert found.data_origin is DataOrigin.SIMULATED
    assert "SIMULATED" in found.text().splitlines()[0]
    external = explore(*sample(base, origins=(DataOrigin.EXTERNAL_HISTORICAL,)))
    assert "EXTERNAL_HISTORICAL" in external.text().splitlines()[0]


def test_the_text_never_reads_as_a_verdict(base: BacktestReport) -> None:
    text = explore(*sample(base)).text()
    assert VERDICT_WORDS.findall(text) == []
    assert "Aucune admission" in text


def test_trades_and_gate_2_references_are_shown_never_relaxed(base: BacktestReport) -> None:
    text = explore(*sample(base, count=40)).text()
    assert "40 trades" in text
    assert "150" in text and "1,5" in text and f"{GATE2_MIN_DEPTH_TRADING_DAYS}" in text


# --- profondeur -----------------------------------------------------------------------------------------------------


def test_a_shallow_region_runs_and_says_so(base: BacktestReport) -> None:
    report, calendar = sample(base)
    found = explore(report, calendar)
    days = len(calendar.within(*BEFORE))
    assert found.trading_days == found.trading_days_before_seen == days < GATE2_MIN_DEPTH_TRADING_DAYS
    text = found.text()
    assert f"{days} jours de trading" in text
    assert "profondeur insuffisante pour la porte 2" in text


def test_a_region_after_the_seen_period_has_no_depth_before_it(base: BacktestReport) -> None:
    report, calendar = sample(base, AFTER)
    found = explore(report, calendar)
    assert found.trading_days_before_seen == 0
    assert found.trading_days == len(calendar.within(*AFTER))


def test_sundays_are_never_counted_in_the_depth_shown(base: BacktestReport) -> None:
    """Même décompte que la porte 2 (``gate2_depth``) : le dimanche soir appartient à la séance du lundi."""
    start, end = BEFORE
    dates = [start.date() + timedelta(days=i) for i in range((end - start).days)]
    calendar = TradingCalendar(tuple(day for day in dates if day.weekday() != 5))
    thirds = gate2_subperiods(calendar, start, end)
    report = with_trades(moved(base, start, end), spread_over(thirds, even(30)))
    found = explore(report, calendar)
    weekdays_only = sum(day.weekday() < 5 for day in dates)
    assert found.trading_days == found.trading_days_before_seen == weekdays_only < len(calendar.within(start, end))


def test_fewer_than_three_trading_days_is_the_only_refusal(base: BacktestReport) -> None:
    start, end = datetime(2024, 1, 8, tzinfo=UTC), datetime(2024, 1, 10, tzinfo=UTC)
    report = moved(base, start, end)
    with pytest.raises(Gate2Error, match="trois sous-périodes"):
        explore(report, weekdays(start, end))


# --- embargo de la période déjà vue ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "region",
    [
        (datetime(2024, 12, 2, tzinfo=UTC), datetime(2025, 1, 2, tzinfo=UTC)),  # déborde sur le début
        (datetime(2025, 3, 3, tzinfo=UTC), datetime(2025, 4, 3, tzinfo=UTC)),  # dedans
        (datetime(2026, 5, 4, tzinfo=UTC), datetime(2026, 6, 4, tzinfo=UTC)),  # déborde sur la fin
        (datetime(2024, 6, 3, tzinfo=UTC), datetime(2026, 7, 3, tzinfo=UTC)),  # la couvre
    ],
)
def test_a_region_overlapping_the_seen_period_is_refused(
    base: BacktestReport, region: tuple[datetime, datetime]
) -> None:
    report = moved(base, *region)
    with pytest.raises(ExploratoryError, match=r"période déjà vue \(embargo\)"):
        explore(report, weekdays(*region))


@pytest.mark.parametrize(
    "region",
    [
        (datetime(2024, 12, 2, tzinfo=UTC), GATE2_EXPOSED_FROM),  # finit au premier instant de la période
        (SEEN_UNTIL, datetime(2026, 6, 25, tzinfo=UTC)),  # commence à sa fin exclue
    ],
)
def test_the_seen_period_bounds_are_exact(base: BacktestReport, region: tuple[datetime, datetime]) -> None:
    report, calendar = sample(base, region, count=30)
    assert explore(report, calendar).n_trades == 30


def test_the_seen_period_is_the_one_declared_by_the_framing_study() -> None:
    exposures = read_declarations(CADRAGE, REPO)["exposures"]
    eurusd = [e for e in exposures if any(i["symbol"] == "EURUSD" for i in e["instruments"])]

    def utc(text: str) -> datetime:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)

    assert min(utc(e["start"]) for e in eurusd) == GATE2_EXPOSED_FROM
    assert max(utc(e["end"]) for e in eurusd) == SEEN_UNTIL == datetime(2026, 5, 25, tzinfo=UTC)


def test_no_caller_declares_an_origin_or_moves_the_seen_period() -> None:
    assert list(inspect.signature(explore).parameters) == ["report", "calendar"]
