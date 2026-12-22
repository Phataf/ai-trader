"""Rapport exploratoire en fichier, format 2.0.0 : barres lues chez XM et coûts déclarés, mentions fixes, montants tous
présents ou tous retenus. Barres et trades sont fabriqués par le test : l'étiquette XM_DEMO n'y est construite que pour
éprouver la règle de provenance (liste fermée de ``test_xm_label_guard.py``)."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.unit.test_lab_backtest_xm import no_measurement, xm_lab, xm_parameters, xm_request
from tests.unit.test_lab_declared_costs_xm import MENTIONS, build, opened
from tests.unit.test_lab_exploratory import BEFORE, moved
from tests.unit.test_lab_exploratory_file import CLOCK, FIELDS, clean, with_result
from tests.unit.test_lab_gate2 import spread_over, weekdays
from traderia.core.contracts import DataOrigin
from traderia.lab.backtest import BacktestReport, BacktestRequest, RunOutcome, RunScenario
from traderia.lab.backtest.exploratory import ExploratoryError
from traderia.lab.backtest.exploratory_file import (
    ExploratoryFileError,
    exploratory_document,
    write_exploratory_file,
)
from traderia.lab.backtest.gate2 import gate2_subperiods
from traderia.lab.validation import TradingCalendar

pytestmark = pytest.mark.unit

XM = DataOrigin.XM_DEMO
AMOUNTS = ("net_realistic", "net_spread_stress", "subperiod_net", "mean_r")
CALENDAR: TradingCalendar = weekdays(*BEFORE)
SCENARIOS: tuple[RunScenario, ...] = ("COMBINED_STRESS", "COST_MARKUP", "GROSS", "REALISTIC", "SPREAD_STRESS")
Produced = tuple[BacktestRequest, BacktestReport]


@pytest.fixture(scope="module")
def produced(tmp_path_factory: pytest.TempPathFactory) -> Produced:
    descriptor, _, run = xm_lab(Path(tmp_path_factory.mktemp("exploratory-xm")))
    request = opened(xm_request(descriptor, build(), absences={"XAUUSD": no_measurement()}))
    return request, clean(moved(run(request), *BEFORE))


def filled(
    report: BacktestReport, sizes: list[int], others: Mapping[RunScenario, list[int]] | None = None
) -> BacktestReport:
    """``sizes`` trades dans chaque tiers, pour tous les scénarios sauf ceux de ``others``."""
    thirds = gate2_subperiods(CALENDAR, *BEFORE)
    outcomes = {
        name: dataclasses.replace(
            outcome, trades=tuple(spread_over(thirds, [["1"] * size for size in (others or {}).get(name, sizes)]))
        )
        for name, outcome in report.outcomes.items()
    }
    return dataclasses.replace(report, outcomes=outcomes)


def document(request: BacktestRequest, report: BacktestReport) -> dict[str, Any]:
    return exploratory_document(request, report, CALENDAR, clock=CLOCK)


def test_the_file_holds_exactly_the_agreed_fields(produced: Produced, tmp_path: Path) -> None:
    request, report = produced
    path = write_exploratory_file(request, filled(report, [30, 30, 30]), CALENDAR, clock=CLOCK, folder=tmp_path)
    found = json.loads(path.read_text(encoding="utf-8"))
    assert list(found) == [*FIELDS, "mentions", "scenario_trades", "amounts_withheld", "costs"]
    assert (found["schema_version"], found["data_origin"]) == ("2.0.0", XM.value)
    assert found["admissibility"] == "NOT_ADMISSIBLE"
    assert found["mentions"] == MENTIONS
    assert found["header"] == [
        f"Provenance des données : {XM.value} (compte de démo XM, jamais une mesure du réel).",
        "Rapport exploratoire, non admissible",
        "Ce rapport ne prouve aucune rentabilité réelle.",
    ]
    parameters = request.instruments["XAUUSD"]
    assert found["costs"] == {
        "costs_id": parameters.parameters_id,
        "version": parameters.version,
        "content_sha256": parameters.sha256(),
    }


def test_thirty_trades_everywhere_carry_every_amount(produced: Produced) -> None:
    request, report = produced
    found = document(request, filled(report, [30, 30, 30], {"SPREAD_STRESS": [31, 30, 30]}))
    assert found["amounts_withheld"] is None
    assert found["scenario_trades"] == {**dict.fromkeys(SCENARIOS, 90), "SPREAD_STRESS": 91}
    assert found["n_trades"] == found["scenario_trades"]["REALISTIC"] == 90
    assert (found["net_realistic"], found["net_spread_stress"]) == ("90", "91")
    assert found["subperiod_net"] == ["30", "30", "30"] and found["mean_r"] == "0.100000"


@pytest.mark.parametrize("short", SCENARIOS)
def test_one_scenario_under_thirty_withholds_every_amount(produced: Produced, short: RunScenario) -> None:
    request, report = produced
    found = document(request, filled(report, [30, 30, 30], {short: [10, 10, 9]}))
    assert found["amounts_withheld"] == "UNDER_30_TRADES"
    assert [found[name] for name in AMOUNTS] == [None] * 4
    assert found["scenario_trades"][short] == 29


@pytest.mark.parametrize("sizes", [[29, 40, 40], [40, 29, 40], [40, 40, 29], [89, 1, 0]])
def test_one_third_under_thirty_withholds_every_amount(produced: Produced, sizes: list[int]) -> None:
    """Le gain d'un tiers d'un seul trade serait le gain de ce trade."""
    request, report = produced
    found = document(request, filled(report, sizes))
    assert found["n_trades"] == sum(sizes) >= 30
    assert found["amounts_withheld"] == "UNDER_30_TRADES"
    assert [found[name] for name in AMOUNTS] == [None] * 4


def test_costs_that_differ_never_look_alike(produced: Produced) -> None:
    request, report = produced
    other = build().model_copy(update={"slippage_points": build().spread_floor_points})
    changed = dataclasses.replace(request, instruments={"XAUUSD": other})
    first, second = (document(each, filled(report, [30, 30, 30])) for each in (request, changed))
    assert first["costs"]["content_sha256"] != second["costs"]["content_sha256"]


def test_xm_bars_outside_the_declared_route_are_refused(produced: Produced, tmp_path: Path) -> None:
    descriptor, _, run = xm_lab(tmp_path / "mesures")
    request = xm_request(descriptor, xm_parameters())
    report = clean(moved(run(request), *BEFORE))
    with pytest.raises(ExploratoryFileError, match="à coûts déclarés"):
        document(request, filled(report, [30, 30, 30]))
    with pytest.raises(ExploratoryFileError, match="à coûts déclarés"):
        document(opened(request), filled(report, [30, 30, 30]))  # le résultat ne porte pas la mention
    route, marked = produced
    with pytest.raises(ExploratoryFileError, match="à coûts déclarés"):
        document(dataclasses.replace(route, declared_xm_costs=False), filled(marked, [30, 30, 30]))


@pytest.mark.parametrize(
    "origins", [(DataOrigin.SIMULATED,), (XM, DataOrigin.SIMULATED), (XM, DataOrigin.EXTERNAL_HISTORICAL)]
)
def test_a_mixed_or_relabelled_origin_is_refused(produced: Produced, origins: tuple[DataOrigin, ...]) -> None:
    request, report = produced
    with pytest.raises(ExploratoryFileError, match="à coûts déclarés"):
        document(request, with_result(filled(report, [30, 30, 30]), data_origins=origins))


def test_a_missing_scenario_is_refused(produced: Produced) -> None:
    request, report = produced
    outcomes: dict[RunScenario, RunOutcome] = {
        name: outcome for name, outcome in report.outcomes.items() if name != "GROSS"
    }
    with pytest.raises(ExploratoryFileError, match="cinq scénarios"):
        document(request, filled(dataclasses.replace(report, outcomes=outcomes), [30, 30, 30]))


def test_the_seen_period_stays_under_embargo(produced: Produced) -> None:
    request, report = produced
    inside = moved(report, BEFORE[0], datetime(2025, 2, 3, tzinfo=UTC))
    with pytest.raises(ExploratoryError, match="embargo"):
        document(request, inside)
