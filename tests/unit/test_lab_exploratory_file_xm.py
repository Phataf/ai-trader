"""Rapport exploratoire en fichier, format 2.0.0 : barres lues chez XM et coûts déclarés, mentions fixes, montants tous
présents ou tous retenus. Barres et trades sont fabriqués par le test : l'étiquette XM_DEMO n'y est construite que pour
éprouver la règle de provenance (liste fermée de ``test_xm_label_guard.py``)."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from tests.contract.test_lab_contracts import strategy_data
from tests.unit.test_lab_backtest_xm import no_measurement, xm_lab, xm_parameters, xm_request
from tests.unit.test_lab_declared_costs_xm import MENTIONS, build, opened, purposed
from tests.unit.test_lab_exploratory import BEFORE, moved
from tests.unit.test_lab_exploratory_file import CLOCK, FIELDS, clean, with_result
from tests.unit.test_lab_gate2 import met, spread_over, weekdays
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.enums import ValidationStatus
from traderia.core.contracts.lab import StrategySpec, StrategyStatusChange
from traderia.lab.backtest import (
    DECLARED_XM_COST_FIELDS,
    BacktestError,
    BacktestReport,
    BacktestRequest,
    RunOutcome,
    RunScenario,
)
from traderia.lab.backtest.exploratory import ExploratoryError, explore
from traderia.lab.backtest.exploratory_file import (
    ExploratoryFileError,
    exploratory_document,
    write_exploratory_file,
)
from traderia.lab.backtest.gate2 import assess_gate2, gate2_subperiods
from traderia.lab.library import candidate_refusals
from traderia.lab.registry import conclusion_refusals, evidence_refusals
from traderia.lab.validation import TradingCalendar, is_qualification_evidence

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
    report: BacktestReport,
    sizes: list[int],
    others: Mapping[RunScenario, list[int]] | None = None,
    *,
    gain: str = "1",
) -> BacktestReport:
    """``sizes`` trades dans chaque tiers, pour tous les scénarios sauf ceux de ``others``."""
    thirds = gate2_subperiods(CALENDAR, *BEFORE)
    outcomes = {
        name: dataclasses.replace(
            outcome, trades=tuple(spread_over(thirds, [[gain] * size for size in (others or {}).get(name, sizes)]))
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


# --- les deux rapports en texte -----------------------------------------------------------------------------------

GAIN = "7.77"
MEAN_R = "0.777"
WITHHELD = "moins de 30 trades dans un scénario ou dans un tiers de la région"


def texts(report: BacktestReport) -> dict[str, str]:
    gate = assess_gate2(report, gate2_subperiods(CALENDAR, *BEFORE))
    return {"exploratoire": explore(report, CALENDAR).text(), "porte 2": gate.text()}


def silent(text: str, report: BacktestReport) -> None:
    """Ni gain, ni somme de gains, ni R moyen, ni signe d'un gain : seulement le nombre de trades."""
    assert WITHHELD in text
    assert str(len(report.outcomes["REALISTIC"].trades)) in text
    sums = {str(Decimal(GAIN) * count) for count in range(1, 120)}
    assert not [amount for amount in sums if amount in text]
    assert MEAN_R not in text and "R moyen" not in text
    assert "Gain net" not in text and "gain net" not in text
    assert not [line for line in text.splitlines() if line.startswith(("- G1", "- G2", "- G3"))]
    assert "Critères tenus" not in text


def test_both_texts_say_that_the_costs_are_declared(produced: Produced) -> None:
    _, report = produced
    line = "Mentions : coûts déclarés, non mesurés ; exécution simulée, pas une mesure XM ; non admissible."
    for sizes in ([30, 30, 30], [1, 0, 0]):
        found = texts(filled(report, sizes))
        assert found["exploratoire"].splitlines()[3] == line
        assert found["porte 2"].splitlines()[1] == line


@pytest.mark.parametrize("sizes", [[1, 0, 0], [0, 0, 0], [29, 40, 40], [40, 29, 40], [40, 40, 29]])
def test_a_text_under_thirty_trades_gives_only_their_number(produced: Produced, sizes: list[int]) -> None:
    report = filled(produced[1], sizes, gain=GAIN)
    for text in texts(report).values():
        silent(text, report)


@pytest.mark.parametrize("short", SCENARIOS)
def test_one_short_scenario_silences_both_texts(produced: Produced, short: RunScenario) -> None:
    report = filled(produced[1], [30, 30, 30], {short: [10, 10, 9]}, gain=GAIN)
    for text in texts(report).values():
        silent(text, report)


def test_thirty_trades_everywhere_show_the_amounts_in_both_texts(produced: Produced) -> None:
    for text in texts(filled(produced[1], [30, 30, 30], gain=GAIN)).values():
        assert WITHHELD not in text
        assert str(Decimal(GAIN) * 90) in text and str(Decimal(GAIN) * 30) in text and MEAN_R in text


@pytest.mark.parametrize("origins", [(XM,), (DataOrigin.XM_REAL,), (XM, DataOrigin.SIMULATED)])
def test_measured_costs_do_not_lift_the_limit_on_xm_bars(tmp_path: Path, origins: tuple[DataOrigin, ...]) -> None:
    """La limite protège les barres : elle vaut aussi à coûts mesurés, et dès qu'une provenance est XM."""
    descriptor, _, run = xm_lab(tmp_path)
    measured = moved(run(xm_request(descriptor, xm_parameters())), *BEFORE)
    report = with_result(filled(measured, [1, 0, 0], gain=GAIN), data_origins=origins)
    for text in texts(report).values():
        silent(text, report)
        assert "Mentions" not in text


@pytest.mark.parametrize("origin", [DataOrigin.SIMULATED, DataOrigin.EXTERNAL_HISTORICAL])
def test_other_origins_keep_their_text(produced: Produced, origin: DataOrigin) -> None:
    report = with_result(filled(produced[1], [1, 0, 0], gain=GAIN), data_origins=(origin,))
    for text in texts(report).values():
        assert WITHHELD not in text and GAIN in text


# --- parcours complet : exploratoire, étiqueté, jamais une admission --------------------------------------------------


def test_a_declared_cost_result_stays_exploratory_labelled_and_never_admits(tmp_path: Path) -> None:
    """Le cas le plus favorable à une admission : 180 trades tous gagnants, jour du serveur et données supposés réglés,
    décision ``SUPPORTED`` forgée. Seule la nature des coûts reste, et elle suffit à chaque refus.

    Hors de ce test : l'admission en démo est un acte signé du propriétaire, et l'enregistrement de sa décision ne
    relit pas les expériences qu'elle cite."""
    descriptor, recorder, run = xm_lab(tmp_path / "xm")
    request = opened(xm_request(descriptor, build(), absences={"XAUUSD": no_measurement()}, claim="MARKET"))

    # 1. Exploratoire : tout autre but est refusé, sans rien consigner.
    assert (request.spec.purpose, request.phase) == ("EXPLORATORY", "EXPLORATION")
    for purpose in ("DESCRIPTIVE", "CONFIRMATORY", "PROSPECTIVE"):
        with pytest.raises(BacktestError, match=r"exploration seulement|jamais une qualification prospective"):
            run(purposed(request, purpose))
    assert recorder.calls == []

    report = filled(clean(moved(run(request), *BEFORE)), [60, 60, 60])
    result = report.result
    gate = assess_gate2(report, gate2_subperiods(CALENDAR, *BEFORE))
    folder = tmp_path / "rapports"
    folder.mkdir()
    path = write_exploratory_file(request, report, CALENDAR, clock=CLOCK, folder=folder)
    written = json.loads(path.read_text(encoding="utf-8"))

    # 2. Étiqueté : chaque coût porte la formule exacte ; le résultat, les deux textes et le fichier la disent aussi.
    labels = result.metrics["declared_values"]
    assert isinstance(labels, list) and len(labels) == len(DECLARED_XM_COST_FIELDS)
    assert all("déclaré, non mesuré" in str(label) for label in labels)
    assert result.metrics["mentions"] == written["mentions"] == MENTIONS
    for text in (explore(report, CALENDAR).text(), gate.text(), result.analysis):
        assert all(mention in text for mention in MENTIONS)

    # 3. Aucune admission. La porte 2 n'échoue que sur la nature des coûts.
    assert met(gate) == {**dict.fromkeys(met(gate), True), "G5_DATA_SOURCE": False}
    assert not gate.all_met and "Aucune admission" in gate.text()
    assert "Aucune admission" in explore(report, CALENDAR).text()
    assert result.metrics["admissibility"] == written["admissibility"] == "NOT_ADMISSIBLE"
    assert result.decision == "INCONCLUSIVE" and "decision" not in written

    forged = result.model_copy(
        update={
            "decision": "SUPPORTED",
            "metrics": {
                **result.metrics,
                "server_day_measured": True,
                "data_quality_resolved": True,
                "evidence_basis": "PROSPECTIVE_XM",
                "research_conclusion_only": False,
            },
        }
    )
    (refusal,) = conclusion_refusals(forged)
    assert "coûts d'exécution non vérifiée" in refusal
    identifier = result.experiment_id
    assert len(evidence_refusals([identifier], [forged])) == 1
    assert not is_qualification_evidence(request.spec, forged)

    strategy = StrategySpec.model_validate(
        {
            **strategy_data(),
            "strategy_id": request.spec.strategy_id,
            "version": request.spec.strategy_version,
            "parent_version": None,
        }
    )
    refusals = candidate_refusals(strategy, [identifier], {identifier: request.spec}, [forged])
    assert len(refusals) == 2
    assert "aucune confirmation" in refusals[0] and "prudence justifiée" in refusals[1]
    for source, target in (
        (ValidationStatus.DRAFT, ValidationStatus.DEMO_ADMITTED),
        (ValidationStatus.DEMO_ADMITTED, ValidationStatus.OFFENSIVE_QUALIFIED),
    ):
        with pytest.raises(ValidationError, match="acte du propriétaire"):
            StrategyStatusChange(
                change_id=result.result_id,
                strategy_id=strategy.strategy_id,
                version=strategy.version,
                from_status=source,
                to_status=target,
                decided_at=result.completed_at,
                decided_by="LAB_AGENT",
                reason="essai fictif",
                evidence_experiment_ids=(identifier,),
            )
