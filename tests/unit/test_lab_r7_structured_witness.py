"""ADR 0047, lecture de R7 : le témoin déclaré dans le champ structuré ``ExperimentSpec.random_witness``.

Règles du § 5 de l'ADR :

- champ seul : R7 se juge sur le champ ;
- ligne de ``failure_criteria`` seule : R7 se juge sur la ligne, comme pendant le développement ;
- les deux : elles doivent donner la même configuration du témoin, sinon R7 rejette ;
- aucune : R7 rejette (« paramètres du témoin absents »).

La décision d'exploration consigne la forme lue (``witness_declaration``). Sans la forme admise
(``witness_form``), le verrou des décisions scellées (``R7_UNSTRUCTURED``) reste en place, même pour une
confirmation qui porte le champ structuré ; la levée, pour une finaliste admise, est prouvée par
``test_lab_r7_lift.py``.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from tests.lab_backtest_support import backtest_spec
from tests.unit.test_lab_backtest_walkforward_witnesses import V2_AT, V2_TEST
from tests.unit.test_lab_validation_v2 import confirmation
from tests.unit.test_lab_validation_v2_sealed_session import STRONG, _confirm, _verdict
from tests.unit.test_lab_validation_v2_wiring import (
    HEALTHY_REPORT,
    Shared,
    TrendLike,
    _decide,
    criteria_text,
    experiment,
    line,
)
from traderia.core.contracts.lab import RandomWitnessDeclaration
from traderia.lab.backtest import RandomWitness, rejection_report
from traderia.lab.validation import (
    R7_UNSTRUCTURED,
    WITNESS_DECLARED_TWICE,
    declared_witness,
    parse_witness_declaration,
    read_witness_declaration,
    witness_config_strings,
)

D = Decimal
STRUCTURED: dict[str, Any] = {
    "timeframe": "M15",
    "lookback": 20,
    "probability": "0.1",
    "stop_ranges": "2",
    "target_ranges": "2",
}  # la configuration de la ligne ``line()`` des tests de branchement
OTHER: dict[str, Any] = {**STRUCTURED, "lookback": 30}


def declaration(**changes: Any) -> RandomWitnessDeclaration:
    return RandomWitnessDeclaration.model_validate({**STRUCTURED, **changes})


# --- équivalence des deux formes --------------------------------------------------------------------------------------


def test_the_structured_configuration_is_the_one_of_the_witness_and_of_the_line() -> None:
    config = declared_witness(declaration()).config()
    witness = RandomWitness(7, timeframe="M15", probability=0.1, lookback=20, stop_ranges=D(2), target_ranges=D(2))
    assert config == witness_config_strings(witness.config)
    assert config == parse_witness_declaration(criteria_text(line())).config()


def test_a_structured_witness_without_a_target() -> None:
    config = declared_witness(declaration(target_ranges=None)).config()
    assert config["target_ranges"] == "null"
    line_form = parse_witness_declaration(criteria_text(line({**STRUCTURED, "target_ranges": None})))
    assert config == line_form.config()


# --- les quatre lignes du tableau du § 5 ------------------------------------------------------------------------------


def test_the_structured_field_alone_is_read() -> None:
    reading = read_witness_declaration(experiment(random_witness=STRUCTURED))
    assert (reading.form, reading.problem) == ("random_witness", None)
    assert reading.config == declared_witness(declaration()).config()


def test_the_line_alone_is_read_as_during_development() -> None:
    reading = read_witness_declaration(experiment(failure_criteria=criteria_text(line())))
    assert (reading.form, reading.problem) == ("failure_criteria", None)
    assert reading.config == parse_witness_declaration(criteria_text(line())).config()


def test_both_forms_must_declare_the_same_witness() -> None:
    same = read_witness_declaration(experiment(random_witness=STRUCTURED, failure_criteria=criteria_text(line())))
    assert (same.form, same.problem) == ("random_witness", None)
    assert same.config == declared_witness(declaration()).config()
    differ = read_witness_declaration(experiment(random_witness=OTHER, failure_criteria=criteria_text(line())))
    assert (differ.config, differ.form) == (None, None)
    assert differ.problem == WITNESS_DECLARED_TWICE


def test_both_forms_with_an_unreadable_line_is_a_problem() -> None:
    broken = criteria_text("R7 témoin : {pas du JSON}")
    reading = read_witness_declaration(experiment(random_witness=STRUCTURED, failure_criteria=broken))
    assert (reading.config, reading.form) == (None, None)
    assert reading.problem is not None and "JSON" in reading.problem


def test_no_declaration_is_read_as_absent() -> None:
    reading = read_witness_declaration(experiment(failure_criteria=criteria_text()))
    assert (reading.config, reading.form, reading.problem) == (None, None, None)


def test_an_unreadable_line_alone_stays_a_problem() -> None:
    reading = read_witness_declaration(experiment(failure_criteria=criteria_text("R7 témoin : {pas du JSON}")))
    assert (reading.config, reading.form) == (None, None)
    assert reading.problem is not None


# --- R7 dans le rapport du walk-forward -------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def shared(tmp_path_factory: pytest.TempPathFactory) -> Shared:
    """Une exécution partagée, témoin réglé comme ``STRUCTURED`` : 199 témoins coûtent plusieurs secondes."""
    return Shared(tmp_path_factory.mktemp("walk-forward-r7-structured"))


def _r7(shared: Shared, failure_criteria: str | None = None, **changes: Any) -> Any:
    built = backtest_spec(
        shared.lab.descriptor,
        [shared.lab.instrument],
        strategy_id=TrendLike.name,
        registered_at=V2_AT,
        primary_test=V2_TEST,
        min_sample=200,
        claim="MARKET",
        failure_criteria=failure_criteria or criteria_text(),
        **changes,
    )
    report = rejection_report(shared.report, built, shared.lab.bound)
    (r7,) = [c for c in report.criteria if c.code == "R7"]
    return r7


@pytest.mark.slow
def test_r7_is_judged_on_the_structured_field(shared: Shared) -> None:
    assert _r7(shared, random_witness=STRUCTURED).rejected is False
    assert _r7(shared, random_witness=OTHER).rejected  # témoin employé différent de celui déclaré


@pytest.mark.slow
def test_r7_rejects_a_witness_declared_twice_differently(shared: Shared) -> None:
    r7 = _r7(shared, random_witness=OTHER, failure_criteria=criteria_text(line()))
    assert r7.rejected and WITNESS_DECLARED_TWICE in r7.reason


@pytest.mark.slow
def test_r7_accepts_both_forms_when_they_agree(shared: Shared) -> None:
    assert _r7(shared, random_witness=STRUCTURED, failure_criteria=criteria_text(line())).rejected is False


# --- décision d'exploration : la forme lue est consignée --------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "form"),
    [
        ({"random_witness": STRUCTURED}, "random_witness"),
        ({"failure_criteria": criteria_text(line())}, "failure_criteria"),
        ({"random_witness": STRUCTURED, "failure_criteria": criteria_text(line())}, "random_witness"),
        ({"failure_criteria": criteria_text()}, None),
    ],
    ids=["structured", "line", "both", "none"],
)
def test_the_exploration_decision_records_the_form_read(changes: dict[str, Any], form: str | None) -> None:
    decision = _decide(experiment(**changes), HEALTHY_REPORT)
    assert decision.metrics["witness_declaration"] == form


# --- décision scellée : le verrou reste en place ----------------------------------------------------------------------


def test_the_sealed_decision_stays_withheld_even_with_a_structured_witness() -> None:
    structured = confirmation(strategy_id="trend-breakout", random_witness=STRUCTURED)
    verdict = _verdict(structured, STRONG)
    assert verdict.decision == "SUPPORTED"
    decision = _confirm(structured, verdict)
    assert (decision.decision, decision.reasons) == ("INCONCLUSIVE", (R7_UNSTRUCTURED,))
