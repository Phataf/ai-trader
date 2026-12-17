"""Branchement de la validation v2, incrément A : les critères R1 à R7 entrent dans la décision d'exploration.

- La déclaration du témoin (R7) est une ligne unique de ``failure_criteria``, scellée par ``spec_sha256`` :
  ``R7 témoin : <JSON>``, format fermé (solution intérimaire accordée par Principal, Q1 (b) ; un champ typé
  demanderait un ADR et la décision du propriétaire). Absente, en double ou illisible : rejet R7, jamais une erreur
  silencieuse.
- En version 2, une affirmation ``MARKET`` d'exploration n'est ``SUPPORTED`` qu'avec un rapport R1 à R7 sans rejet ;
  un critère qui rejette donne ``NOT_SUPPORTED`` ; un rapport absent, ``INCONCLUSIVE`` ; une stratégie hors des deux
  familles du protocole, ``INCONCLUSIVE`` (« aucun critère de rejet préenregistré », Q2). Une confirmation reste
  ``INCONCLUSIVE`` tant que la séance scellée n'est pas câblée (incrément B).
- Le walk-forward rend les trades hors échantillon (sens, sortie au stop, fenêtre) et le rapport des critères.

Données SIMULATED ou fabriquées : ces tests prouvent le circuit, jamais un avantage de marché.
"""

from __future__ import annotations

import dataclasses
import json
import math
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from tests.lab_backtest_support import backtest_spec, spec_digest
from tests.unit.test_lab_backtest_walkforward import BREAKOUT
from tests.unit.test_lab_backtest_walkforward_witnesses import V2_AT, V2_TEST, V2Lab
from tests.unit.test_lab_validation_rejection import HEALTHY, SEED, SUBPERIODS, noisy, trades
from tests.unit.test_lab_validation_v2 import GOOD, V1, V2, spec
from traderia.core.contracts import Side
from traderia.core.contracts.lab import ExperimentSpec
from traderia.lab.backtest import (
    BreakoutWitness,
    RandomWitness,
    WalkForwardReport,
    random_witness_factory,
    rejection_report,
)
from traderia.lab.validation import (
    ClosedTrade,
    DeclaredWitness,
    FamilyMember,
    MarketEvidence,
    RejectionReport,
    ValidationRuleError,
    correct_family,
    decide,
    parse_witness_declaration,
    rejection_criteria,
    witness_config_strings,
    yearly_subperiods,
)

D = Decimal
PREFIX = "R7 témoin : "
DECLARED = {"lookback": 20, "probability": "0.1", "stop_ranges": "2", "target_ranges": "2", "timeframe": "M15"}


def line(parameters: object = DECLARED) -> str:
    return PREFIX + json.dumps(parameters, sort_keys=True)


def criteria_text(*lines: str) -> str:
    return "\n".join(("Gain net <= 0 après coûts de base.", *lines))


# --- déclaration du témoin : format fermé -----------------------------------------------------------------------------


def test_a_single_declaration_line_is_read() -> None:
    declared = parse_witness_declaration(criteria_text(line()))
    assert declared == DeclaredWitness(
        timeframe="M15", lookback=20, probability=D("0.1"), stop_ranges=D(2), target_ranges=D(2)
    )


def test_a_declaration_without_a_target_is_read() -> None:
    declared = parse_witness_declaration(criteria_text(line({**DECLARED, "target_ranges": None})))
    assert declared.target_ranges is None


def test_the_declared_configuration_is_the_one_the_witness_uses() -> None:
    declared = parse_witness_declaration(criteria_text(line()))
    witness = RandomWitness(SEED, timeframe="M15", probability=0.1, lookback=20, stop_ranges=D(2), target_ranges=D(2))
    assert declared.config() == witness_config_strings(witness.config)
    built = random_witness_factory(declared)(SEED)
    assert isinstance(built, RandomWitness)
    assert witness_config_strings(built.config) == declared.config()
    assert built.ref == witness.ref


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(criteria_text(), id="absent"),
        pytest.param(criteria_text(line(), line()), id="twice"),
        pytest.param(criteria_text(line(), line({**DECLARED, "lookback": 30})), id="two-different"),
        pytest.param(criteria_text("  " + line()), id="indented"),
        pytest.param(criteria_text("R7 témoin: " + json.dumps(DECLARED)), id="other-separator"),
        pytest.param(criteria_text(PREFIX + "{lookback: 20}"), id="not-json"),
        pytest.param(criteria_text(PREFIX + json.dumps(DECLARED) + " fin"), id="trailing-text"),
        pytest.param(criteria_text(PREFIX + "[20]"), id="not-an-object"),
        pytest.param(
            criteria_text(
                PREFIX + '{"lookback": 20, "lookback": 21, "probability": "0.1", "stop_ranges": "2", '
                '"target_ranges": "2", "timeframe": "M15"}'
            ),
            id="duplicate-key",
        ),
        pytest.param(criteria_text(line({**DECLARED, "seed": 1})), id="unknown-key"),
        pytest.param(criteria_text(line({k: v for k, v in DECLARED.items() if k != "probability"})), id="missing-key"),
        pytest.param(criteria_text(line({**DECLARED, "lookback": True})), id="lookback-bool"),
        pytest.param(criteria_text(line({**DECLARED, "lookback": 0})), id="lookback-zero"),
        pytest.param(criteria_text(line({**DECLARED, "lookback": "20"})), id="lookback-text"),
        pytest.param(criteria_text(line({**DECLARED, "probability": 0.1})), id="probability-number"),
        pytest.param(criteria_text(line({**DECLARED, "probability": "0"})), id="probability-zero"),
        pytest.param(criteria_text(line({**DECLARED, "probability": "1.5"})), id="probability-above-one"),
        pytest.param(criteria_text(line({**DECLARED, "probability": "1e-1"})), id="probability-exponent"),
        pytest.param(criteria_text(line({**DECLARED, "stop_ranges": "NaN"})), id="stop-nan"),
        pytest.param(criteria_text(line({**DECLARED, "stop_ranges": "-2"})), id="stop-negative"),
        pytest.param(criteria_text(line({**DECLARED, "target_ranges": "0"})), id="target-zero"),
        pytest.param(criteria_text(line({**DECLARED, "timeframe": "M7"})), id="timeframe-unknown"),
        pytest.param(criteria_text(PREFIX + '{"lookback": NaN}'), id="json-constant"),
    ],
)
def test_a_declaration_outside_the_closed_format_is_refused(text: str) -> None:
    with pytest.raises(ValidationRuleError, match="témoin"):
        parse_witness_declaration(text)


# --- R7 dans le rapport : absence ou format illisible = rejet ---------------------------------------------------------


def _judge(series: Sequence[ClosedTrade], **changes: Any) -> RejectionReport:
    values: dict[str, Any] = {
        "family": "trend-breakout",
        "subperiods": SUBPERIODS,
        "witness_declared": DeclaredWitness(
            timeframe="M15", lookback=20, probability=D("0.1"), stop_ranges=D(2), target_ranges=D(2)
        ).config(),
        "witness_used": parse_witness_declaration(criteria_text(line())).config(),
        "sealed_mean": None,
        "bound": V2,
        "seed": SEED,
    }
    return rejection_criteria(series, **{**values, **changes})


def test_an_unreadable_declaration_rejects_r7_with_its_reason() -> None:
    report = _judge(trades(HEALTHY), witness_declared=None, witness_problem="témoin : clé inconnue seed")
    (r7,) = [c for c in report.criteria if c.code == "R7"]
    assert r7.rejected and "illisible" in r7.reason and "seed" in r7.reason


# --- décision d'exploration en version 2 ------------------------------------------------------------------------------


def experiment(strategy_id: str = "trend-breakout", **changes: Any) -> ExperimentSpec:
    return spec(strategy_id=strategy_id, **changes)


def _decide(
    experiment_: ExperimentSpec,
    rejection: RejectionReport | None,
    *,
    evidence: MarketEvidence = GOOD,
    p_value: float = 0.001,
    bound: Any = V2,
) -> Any:
    family = correct_family(
        [FamilyMember(experiment_.experiment_id, p_value), FamilyMember(uuid4(), None)],
        correction="BENJAMINI_HOCHBERG",
        alpha=0.05,
    )
    return decide(experiment_, family=family, sequential=None, market=evidence, bound=bound, rejection=rejection)


HEALTHY_REPORT = _judge(trades(HEALTHY))


def test_v2_supports_only_with_a_report_without_rejection() -> None:
    decision = _decide(experiment(), HEALTHY_REPORT)
    assert (decision.decision, decision.reasons) == ("SUPPORTED", ())
    recorded = decision.metrics["rejection_criteria"]
    assert isinstance(recorded, list)
    assert [item["code"] for item in recorded] == ["R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8"]  # type: ignore[index]
    (r8,) = [item for item in recorded if item["code"] == "R8"]  # type: ignore[index]
    assert (r8["applies"], r8["rejected"]) == (False, False)  # type: ignore[index]


def _concentrated() -> tuple[ClosedTrade, ...]:
    return tuple(dataclasses.replace(t, window=0 if i < 70 else 1) for i, t in enumerate(trades(HEALTHY)))


@pytest.mark.parametrize(
    ("family", "series", "changes", "code"),
    [
        ("trend-breakout", (*trades([10.0], 5), *trades([0.1, -0.15], 115)), {}, "R1"),
        (
            "trend-breakout",
            (*trades([-0.2], 40, years=(2024,)), *trades([-0.1], 40, years=(2025,)), *trades([2.0], 40, years=(2026,))),
            {},
            "R2",
        ),
        ("mean-reversion", trades([0.4, -1.0]), {}, "R3"),
        (
            "trend-breakout",
            (*trades([0.5], 60, sides=(Side.BUY,)), *trades([-0.2], 60, sides=(Side.SELL,))),
            {},
            "R4",
        ),
        ("trend-breakout", trades(noisy(120, 0.03)), {}, "R5"),
        ("trend-breakout", _concentrated(), {}, "R6"),
        ("trend-breakout", trades(HEALTHY), {"witness_declared": None}, "R7"),
    ],
)
def test_v2_a_criterion_that_rejects_gives_not_supported(
    family: str, series: tuple[ClosedTrade, ...], changes: dict[str, Any], code: str
) -> None:
    report = _judge(series, family=family, **changes)
    decision = _decide(experiment(family), report)
    assert decision.decision == "NOT_SUPPORTED"
    assert any(reason.startswith(f"{code} :") for reason in decision.reasons), decision.reasons
    assert decision.p_value == 0.001 and decision.adjusted_p_value is not None  # le test principal reste consigné


def test_v2_a_rejection_wins_over_the_market_refusals() -> None:
    report = _judge(trades([0.4, -1.0]), family="mean-reversion")
    decision = _decide(experiment("mean-reversion"), report, evidence=dataclasses.replace(GOOD, witness_means=None))
    assert decision.decision == "NOT_SUPPORTED"
    assert any(reason.startswith("R3 :") for reason in decision.reasons)


def test_v2_without_a_report_is_inconclusive() -> None:
    decision = _decide(experiment(), None)
    assert decision.decision == "INCONCLUSIVE"
    assert "critères de rejet R1 à R7 absents" in decision.reasons


def test_v2_a_strategy_outside_the_two_families_is_inconclusive() -> None:
    decision = _decide(experiment("xau-orb-london"), None)
    assert decision.decision == "INCONCLUSIVE"
    assert any("aucun critère de rejet préenregistré" in reason for reason in decision.reasons), decision.reasons


def test_v2_a_report_of_another_family_is_refused() -> None:
    with pytest.raises(ValidationRuleError, match="famille"):
        _decide(experiment("mean-reversion"), HEALTHY_REPORT)


def test_v2_a_failed_primary_test_stays_not_supported_without_criteria() -> None:
    decision = _decide(experiment(), None, p_value=0.5)
    assert (decision.decision, decision.reasons) == (
        "NOT_SUPPORTED",
        ("test principal non significatif après correction",),
    )


def test_v2_a_technical_claim_is_outside_the_rejection_criteria() -> None:
    decision = _decide(experiment(claim="TECHNICAL"), None)
    assert decision.decision == "SUPPORTED"


def test_v2_a_confirmation_waits_for_the_sealed_session() -> None:
    test = V2_TEST.model_copy(update={"correction": "HOLM"})
    confirmation = experiment(purpose="CONFIRMATORY", primary_test=test, min_sample=30)
    family = correct_family([FamilyMember(confirmation.experiment_id, 0.001)], correction="HOLM", alpha=0.05)
    decision = decide(confirmation, family=family, sequential=None, market=GOOD, bound=V2, rejection=HEALTHY_REPORT)
    assert decision.decision == "INCONCLUSIVE"
    assert "R8 : verdict de la séance scellée absent" in decision.reasons


def test_version_1_is_unchanged_and_refuses_a_report() -> None:
    t_test = spec(
        registered_at=datetime(2026, 12, 9, tzinfo=UTC),
        strategy_id="trend-breakout",
        primary_test={
            "metric": "mean-r",
            "statistic": "mean-r-t-test",
            "alternative": "GREATER",
            "alpha": 0.1,
            "correction": "BENJAMINI_HOCHBERG",
        },
        min_sample=150,
    )
    v1_good = dataclasses.replace(GOOD, witness_means=None)
    family = correct_family(
        [FamilyMember(t_test.experiment_id, 0.001), FamilyMember(uuid4(), None)],
        correction="BENJAMINI_HOCHBERG",
        alpha=0.1,
    )
    assert decide(t_test, family=family, sequential=None, market=v1_good, bound=V1).decision == "SUPPORTED"
    with pytest.raises(ValidationRuleError, match="version 2"):
        decide(t_test, family=family, sequential=None, market=v1_good, bound=V1, rejection=HEALTHY_REPORT)


# --- walk-forward : trades hors échantillon et rapport des critères --------------------------------------------------


class TrendLike(BreakoutWitness):
    """Le témoin de cassure sous l'identifiant de la famille ``trend-breakout`` : le circuit, pas la stratégie."""

    name = "trend-breakout"


class Shared:
    def __init__(self, root: Path) -> None:
        self.lab = V2Lab(root)
        self.declared = parse_witness_declaration(criteria_text(line()))
        self.spec = self.experiment(criteria_text(line()))
        self.report = self.run(self.spec, random_witness_factory(self.declared))

    def experiment(self, failure_criteria: str) -> ExperimentSpec:
        return backtest_spec(
            self.lab.descriptor,
            [self.lab.instrument],
            strategy_id=TrendLike.name,
            registered_at=V2_AT,
            primary_test=V2_TEST,
            min_sample=200,
            claim="MARKET",
            failure_criteria=failure_criteria,
        )

    def run(self, experiment_: ExperimentSpec, baseline: Any) -> WalkForwardReport:
        request = self.lab.request(experiment_, strategy_factory=lambda seed: TrendLike(seed, BREAKOUT))
        return self.lab.run(dataclasses.replace(request, baseline_factory=baseline))


@pytest.fixture(scope="module")
def shared(tmp_path_factory: pytest.TempPathFactory) -> Shared:
    """Une exécution partagée : 199 témoins coûtent plusieurs secondes."""
    return Shared(tmp_path_factory.mktemp("walk-forward-v2-wiring"))


@pytest.mark.slow
def test_closed_trades_are_exactly_the_primary_test_values(shared: Shared) -> None:
    report = shared.report
    closed = report.closed_trades()
    assert [t.r for t in closed] == report.values()
    kept = [o for o in report.walk_forward.out_of_sample if (o.arm, o.scenario) == ("STRATEGY", "REALISTIC")]
    assert [(t.closed_at, t.window, t.side, t.stopped) for t in closed] == [
        (o.closed_at, o.window, o.side, o.stopped) for o in kept
    ]
    assert {t.side for t in closed} == {Side.BUY, Side.SELL}
    stopped = [t for t in closed if t.stopped]
    assert stopped and all(t.r < 0 for t in stopped)
    assert all(math.isfinite(t.r) and t.closed_at.tzinfo is not None for t in closed)


@pytest.mark.slow
def test_every_observation_carries_its_side_and_stop_exit(shared: Shared) -> None:
    for observation in shared.report.walk_forward.out_of_sample:
        assert observation.side in (Side.BUY, Side.SELL)
        assert isinstance(observation.stopped, bool)


@pytest.mark.slow
def test_the_report_keeps_the_calendar_and_the_witness_used(shared: Shared) -> None:
    report = shared.report
    assert report.calendar is not None and report.calendar.days
    assert report.witness_config == shared.declared.config()


@pytest.mark.slow
def test_the_rejection_report_judges_the_out_of_sample_trades(shared: Shared) -> None:
    report = rejection_report(shared.report, shared.spec, shared.lab.bound)
    assert report.family == "trend-breakout"
    assert [c.code for c in report.criteria] == ["R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8"]
    by_code = {c.code: c for c in report.criteria}
    assert by_code["R7"].rejected is False
    assert (by_code["R8"].applies, by_code["R8"].rejected) == (False, False)
    assert by_code["R2"].applies  # chaque trade tombe dans une seule année civile UTC
    expected = rejection_criteria(
        shared.report.closed_trades(),
        family="trend-breakout",
        subperiods=_years(shared),
        witness_declared=shared.declared.config(),
        witness_used=shared.declared.config(),
        sealed_mean=None,
        bound=shared.lab.bound,
        seed=shared.spec.seed,
    )
    assert report == expected


def _years(shared: Shared) -> Any:
    split = shared.spec.split
    assert split is not None and shared.report.calendar is not None
    return yearly_subperiods(shared.report.calendar, split.start, split.validation_end)


@pytest.mark.slow
def test_a_witness_other_than_the_declared_one_rejects_r7(shared: Shared) -> None:
    other = shared.run(shared.spec, lambda seed: RandomWitness(seed, timeframe="M15", probability=0.2))
    report = rejection_report(other, shared.spec, shared.lab.bound)
    (r7,) = [c for c in report.criteria if c.code == "R7"]
    assert r7.rejected


@pytest.mark.slow
def test_a_missing_declaration_rejects_r7(shared: Shared) -> None:
    bare = shared.experiment(criteria_text())
    report = rejection_report(shared.report, bare, shared.lab.bound)
    (r7,) = [c for c in report.criteria if c.code == "R7"]
    assert r7.rejected and "absent" in r7.reason


def test_the_rejection_report_refuses_a_strategy_outside_the_families(tmp_path: Path) -> None:
    lab = V2Lab(tmp_path)
    outside = lab.spec()
    empty = WalkForwardReport.__new__(WalkForwardReport)  # jamais lu : la famille est refusée d'abord
    with pytest.raises(ValidationRuleError, match="famille"):
        rejection_report(empty, outside, lab.bound)


def test_a_declaration_line_is_part_of_the_sealed_specification() -> None:
    sealed = backtest_spec_like(criteria_text(line()))
    changed = backtest_spec_like(criteria_text(line({**DECLARED, "probability": "0.2"})))
    assert sealed.spec_sha256 != changed.spec_sha256


def backtest_spec_like(failure_criteria: str) -> ExperimentSpec:
    item = spec(strategy_id="trend-breakout", failure_criteria=failure_criteria)
    return item.model_copy(update={"spec_sha256": spec_digest(item)})
