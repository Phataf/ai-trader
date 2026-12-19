"""Levée du verrou R7 des décisions scellées (ADR 0047 § 5) : une finaliste n'est admise que si R7 a été jugé sur la
forme structurée du témoin.

- **Admission, avant toute lecture** (``run_sealed_session``) : la décision d'exploration de la finaliste consigne la
  forme lue (``witness_declaration``) ; elle doit valoir ``random_witness``, et la relecture de la spécification
  d'exploration doit donner la même forme. Sinon la séance est refusée avant toute exposition : le segment scellé
  n'est pas consommé.
- **Décision** (``decide(..., sealed=verdict, witness_form=...)``) : sans la forme admise, le verrou reste en place
  (``R7_UNSTRUCTURED``). Avec elle, la décision suit le verdict de la séance ; un verdict ``SUPPORTED`` passe encore par
  les refus de marché, et sans preuves de marché la décision reste ``INCONCLUSIVE`` (« preuves de marché absentes »).

Les barres de la séance sont fictives (historique externe de test) : ces tests prouvent le circuit, jamais un avantage
de marché.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from tests.unit.test_lab_r7_structured_witness import OTHER, STRUCTURED
from tests.unit.test_lab_validation_v2 import GOOD, confirmation
from tests.unit.test_lab_validation_v2_sealed_session import (
    LOSING,
    SHORT,
    STRONG,
    MeanLike,
    SealedLab,
    TrendLike,
    _confirm,
    _verdict,
    supported,
)
from tests.unit.test_lab_validation_v2_wiring import criteria_text, line
from traderia.core.contracts.lab import ExperimentResult, ExperimentSpec
from traderia.lab.backtest import Finalist
from traderia.lab.validation import R7_UNSTRUCTURED, ValidationRuleError

MARKET_ABSENT = "preuves de marché absentes"


def judged_on(form: str | None) -> Callable[[ExperimentSpec], ExperimentResult]:
    """Décision d'exploration ``SUPPORTED`` qui consigne la forme sur laquelle R7 a été jugé."""

    def explored(exploration: ExperimentSpec) -> ExperimentResult:
        metrics: dict[str, Any] = {"mean-r": 0.1, "decides_result_id": str(uuid4()), "witness_declaration": form}
        return supported(exploration, metrics=metrics)

    return explored


def structured(lab: SealedLab, strategy_id: str) -> Finalist:
    """Finaliste dont R7 a été jugé, en exploration, sur le champ structuré."""
    return lab.finalist(
        strategy_id, explored=judged_on("random_witness"), exploration_changes={"random_witness": STRUCTURED}
    )


@pytest.fixture
def lab(tmp_path: Path) -> SealedLab:
    return SealedLab(tmp_path)


# --- admission : avant toute lecture ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("form", "exploration_changes"),
    [
        ("failure_criteria", {"random_witness": None, "failure_criteria": criteria_text(line())}),
        (None, {"random_witness": STRUCTURED}),
        ("random_witness", {"random_witness": None}),
        ("random_witness", {"random_witness": None, "failure_criteria": criteria_text(line())}),
        ("failure_criteria", {"random_witness": STRUCTURED}),
        ("random_witness", {"random_witness": OTHER, "failure_criteria": criteria_text(line())}),
    ],
    ids=[
        "line-only",
        "form-not-recorded",
        "recorded-structured-spec-without-field",
        "recorded-structured-spec-with-line-only",
        "recorded-line-spec-structured",
        "declared-twice-differently",
    ],
)
def test_a_finalist_not_judged_on_the_structured_form_is_refused_before_any_reading(
    lab: SealedLab, form: str | None, exploration_changes: dict[str, Any]
) -> None:
    refused = lab.finalist(TrendLike.name, explored=judged_on(form), exploration_changes=exploration_changes)
    with pytest.raises(ValidationRuleError, match="forme structurée"):
        lab.session([structured(lab, MeanLike.name), refused])
    assert (lab.recorder.runs, lab.recorder.exposures) == ([], [])


def test_an_exploration_result_without_the_recorded_form_is_refused(lab: SealedLab) -> None:
    old = lab.finalist(TrendLike.name, explored=supported, exploration_changes={"random_witness": STRUCTURED})
    with pytest.raises(ValidationRuleError, match="forme structurée"):
        lab.session([old])
    assert (lab.recorder.runs, lab.recorder.exposures) == ([], [])


# --- séance : la décision suit le verdict -----------------------------------------------------------------------------


def test_a_structured_session_decides_from_the_verdict(lab: SealedLab) -> None:
    finalists = [structured(lab, TrendLike.name), structured(lab, MeanLike.name)]
    session = lab.session(finalists)
    assert {e.batch_id for e in lab.recorder.exposures} == {session.batch_id}
    for verdict, decision in zip(session.verdicts, session.decisions, strict=True):
        assert R7_UNSTRUCTURED not in decision.reasons
        if verdict.decision == "SUPPORTED":  # aucune preuve de marché scellée : jamais SUPPORTED
            assert (decision.decision, decision.reasons) == ("INCONCLUSIVE", (MARKET_ABSENT,))
        else:
            assert (decision.decision, decision.reasons) == (verdict.decision, verdict.reasons)
        assert (decision.p_value, decision.adjusted_p_value) == (verdict.p_value, verdict.adjusted_p_value)
        assert (decision.correction, decision.family_size) == ("HOLM", 2)
        assert decision.metrics["witness_declaration"] == "random_witness"
        recorded = decision.metrics["sealed_verdict"]
        assert isinstance(recorded, dict)
        assert recorded["decision"] == verdict.decision
        assert "withheld" not in recorded


# --- décision : forme admise ------------------------------------------------------------------------------------------


def _lifted(values: list[float], **changes: Any) -> Any:
    experiment = confirmation(strategy_id="trend-breakout", random_witness=STRUCTURED)
    verdict = _verdict(experiment, values)
    return verdict, _confirm(experiment, verdict, **{"witness_form": "random_witness", **changes})


def test_a_negative_sealed_mean_gives_not_supported() -> None:
    verdict, decision = _lifted(LOSING)
    assert verdict.decision == "NOT_SUPPORTED"
    assert (decision.decision, decision.reasons) == ("NOT_SUPPORTED", verdict.reasons)
    assert decision.reasons[0].startswith("R8 : R net moyen")
    assert (decision.p_value, decision.adjusted_p_value) == (verdict.p_value, verdict.adjusted_p_value)
    recorded = decision.metrics["sealed_verdict"]
    assert isinstance(recorded, dict)
    assert recorded["r8_rejected"] is True


def test_a_short_sealed_segment_stays_inconclusive_with_its_reason_only() -> None:
    verdict, decision = _lifted(SHORT)
    assert (decision.decision, decision.reasons) == ("INCONCLUSIVE", verdict.reasons)
    assert decision.reasons[0].startswith("segment scellé : 12 trades")
    assert decision.p_value == 1.0


def test_a_supported_verdict_without_market_evidence_stays_inconclusive() -> None:
    verdict, decision = _lifted(STRONG, market=None)
    assert verdict.decision == "SUPPORTED"
    assert (decision.decision, decision.reasons) == ("INCONCLUSIVE", (MARKET_ABSENT,))


def test_a_supported_verdict_with_clean_market_evidence_is_supported() -> None:
    verdict, decision = _lifted(STRONG)
    assert (decision.decision, decision.reasons) == ("SUPPORTED", ())
    assert (decision.p_value, decision.adjusted_p_value) == (verdict.p_value, verdict.adjusted_p_value)
    assert (decision.correction, decision.family_size) == ("HOLM", 1)
    assert decision.metrics["witness_declaration"] == "random_witness"
    recorded = decision.metrics["sealed_verdict"]
    assert isinstance(recorded, dict)
    assert "withheld" not in recorded


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"execution_prudence": "UNVERIFIED"}, "prudence des coûts d'exécution non vérifiée"),
        ({"stressed_means": {"SPREAD_STRESS": -0.01}}, "scénario SPREAD_STRESS négatif"),
        ({"pbo": 0.9}, "PBO"),
    ],
    ids=["unverified-costs", "negative-stress", "overfitting"],
)
def test_a_supported_verdict_passes_the_market_refusals(changes: dict[str, Any], reason: str) -> None:
    _, decision = _lifted(STRONG, market=dataclasses.replace(GOOD, **changes))
    assert decision.decision == "INCONCLUSIVE"
    assert any(r.startswith(reason) for r in decision.reasons)
    assert R7_UNSTRUCTURED not in decision.reasons


# --- décision : sans la forme admise, le verrou reste -----------------------------------------------------------------


@pytest.mark.parametrize("witness_form", [None, "failure_criteria"])
@pytest.mark.parametrize("values", [STRONG, LOSING, SHORT], ids=["strong", "losing", "short"])
def test_without_the_structured_form_the_lock_stays(values: list[float], witness_form: str | None) -> None:
    verdict, decision = _lifted(values, witness_form=witness_form)
    assert decision.decision == "INCONCLUSIVE"
    assert decision.reasons == (*verdict.reasons, R7_UNSTRUCTURED)
    recorded = decision.metrics["sealed_verdict"]
    assert isinstance(recorded, dict)
    assert recorded["withheld"] == R7_UNSTRUCTURED


def test_a_witness_form_without_a_sealed_verdict_is_refused() -> None:
    experiment = confirmation(strategy_id="trend-breakout", random_witness=STRUCTURED)
    with pytest.raises(ValidationRuleError, match="verdict de la séance scellée"):
        _confirm(experiment, None, witness_form="random_witness")
