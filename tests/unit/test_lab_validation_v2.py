"""Validation version 2 (N13-bis, accordé par le propriétaire le 2026-12-16) : option A (bootstrap par blocs, un seul
regard d'efficacité), témoin jugé sur sa distribution de 199 graines, seuils gelés impossibles à baisser, version 1
inchangée et toujours épinglée."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml

from tests.contract.test_lab_contracts import TEST, merged, spec_data
from tests.unit.test_lab_validation_rejection import HEALTHY, judge, trades
from traderia.core.contracts.lab import ExperimentSpec
from traderia.lab.validation import (
    FamilyMember,
    MarketEvidence,
    ValidationRuleError,
    correct_family,
    decide,
    load_validation_config,
    protocol_refusals,
    witness_seeds,
    witness_test,
)
from traderia.lab.validation.config import DEFAULT_PATH, PINNED_SHA256, version_sha256

V1_DIGEST = "5b52c9e3ba42267dc9bea693eab4a0e518dfd799ffa33c559e5f7cdd675b9080"
V2_ADOPTED = datetime(2026, 12, 17, tzinfo=UTC)
CONFIG = load_validation_config()
V1 = CONFIG.versions["1"]
V2 = CONFIG.versions["2"]
SEEDS = 199


def raw() -> dict:  # type: ignore[type-arg]
    data = yaml.safe_load(DEFAULT_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def write(tmp_path: Path, data: object) -> Path:
    path = tmp_path / "validation.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


# --- configuration -------------------------------------------------------------------------------------------------


def test_v2_is_pinned_and_v1_keeps_its_digest() -> None:
    assert PINNED_SHA256["1"] == V1_DIGEST
    assert V1.sha256 == V1_DIGEST == version_sha256(V1.thresholds)
    assert set(PINNED_SHA256) == {"1", "2"}
    assert V2.sha256 == PINNED_SHA256["2"] == version_sha256(V2.thresholds)
    assert V2.sha256 != V1.sha256


def test_v1_reads_exactly_as_before() -> None:
    thresholds = V1.thresholds
    assert thresholds.random_baseline.min_margin == Decimal("0.0")
    assert thresholds.random_baseline.seeds is None
    assert thresholds.sequential.look_fractions == (Decimal("0.5"), Decimal("0.75"), Decimal("1.0"))
    assert (thresholds.frozen, thresholds.primary, thresholds.sealed_segment, thresholds.rejection) == (
        None,
        None,
        None,
        None,
    )


def test_v2_holds_the_owner_decision() -> None:
    thresholds = V2.thresholds
    assert thresholds.adopted_at == V2_ADOPTED
    assert thresholds.sequential.look_fractions == (Decimal(1),)  # option A : un seul regard d'efficacité
    assert thresholds.primary is not None and thresholds.primary.statistic == "block-bootstrap-mean"
    assert (thresholds.random_baseline.seeds, thresholds.random_baseline.p_max) == (SEEDS, Decimal("0.05"))
    assert thresholds.random_baseline.min_margin is None
    assert thresholds.frozen is not None
    assert (thresholds.frozen.alpha_max, thresholds.frozen.min_trades, thresholds.frozen.sealed_trading_days) == (
        Decimal("0.05"),
        200,
        120,
    )
    sealed = thresholds.sealed_segment
    assert sealed is not None and (sealed.min_trades, sealed.correction, sealed.single_session) == (30, "HOLM", True)
    rejection = thresholds.rejection
    assert rejection is not None
    assert (rejection.r1_top_trades, rejection.r1_top_share_max) == (5, Decimal("0.5"))
    assert rejection.r2_negative_share_max == Decimal("0.5")
    assert (rejection.r3_loss_to_win_max, rejection.r3_win_rate_below) == (Decimal(2), Decimal("0.6"))
    assert rejection.r4_side_loss_max_r == Decimal("0.1")
    assert rejection.r5_block_length == 10
    assert rejection.r6_window_share_max == Decimal("0.5")
    # Ce que N13-bis ne change pas reste identique à la version 1.
    for section in ("bootstrap", "overfitting", "walk_forward"):
        assert getattr(thresholds, section) == getattr(V1.thresholds, section)


def test_v2_applies_from_its_adoption_only() -> None:
    assert CONFIG.for_registration(V2_ADOPTED).version == "2"
    assert CONFIG.for_registration(V2_ADOPTED - timedelta(microseconds=1)).version == "1"


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        ("frozen", "alpha_max", 0.06),
        ("frozen", "min_trades", 199),
        ("frozen", "sealed_trading_days", 119),
        ("random_baseline", "seeds", 198),
        ("random_baseline", "p_max", 0.06),
        ("sealed_segment", "min_trades", 29),
        ("sealed_segment", "correction", "BENJAMINI_HOCHBERG"),
        ("sealed_segment", "single_session", False),
        ("sequential", "look_fractions", [0.5, 1.0]),  # un regard intermédiaire : option B, non accordée
        ("primary", "statistic", "mean-r-t-test"),
        ("rejection", "r1_top_share_max", 0.6),
        ("rejection", "r2_negative_share_max", 0.6),
        ("rejection", "r3_loss_to_win_max", 2.5),
        ("rejection", "r3_win_rate_below", 0.5),
        ("rejection", "r4_side_loss_max_r", 0.2),
        ("rejection", "r5_block_length", 9),
        ("rejection", "r6_window_share_max", 0.6),
        ("rejection", "r1_top_trades", 4),
    ],
)
def test_no_frozen_threshold_can_be_lowered(tmp_path: Path, section: str, key: str, value: object) -> None:
    data = raw()
    data["versions"]["2"][section][key] = value
    with pytest.raises(ValidationRuleError, match="illisibles"):
        load_validation_config(write(tmp_path, data), pinned={**PINNED_SHA256, "2": "0" * 64})


@pytest.mark.parametrize("missing", ["frozen", "primary", "sealed_segment", "rejection"])
def test_the_v2_protocol_is_whole_or_absent(tmp_path: Path, missing: str) -> None:
    data = raw()
    del data["versions"]["2"][missing]
    with pytest.raises(ValidationRuleError, match="illisibles"):
        load_validation_config(write(tmp_path, data), pinned={**PINNED_SHA256, "2": "0" * 64})


def test_the_witness_is_judged_one_way_only(tmp_path: Path) -> None:
    both = raw()
    both["versions"]["2"]["random_baseline"]["min_margin"] = 0.0
    with pytest.raises(ValidationRuleError, match="illisibles"):
        load_validation_config(write(tmp_path, both), pinned={**PINNED_SHA256, "2": "0" * 64})
    v1_with_seeds = raw()
    v1_with_seeds["versions"]["1"]["random_baseline"]["seeds"] = SEEDS
    with pytest.raises(ValidationRuleError, match="illisibles"):
        load_validation_config(write(tmp_path, v1_with_seeds))


def test_the_adopted_v2_cannot_be_edited_in_place(tmp_path: Path) -> None:
    data = raw()
    data["versions"]["2"]["frozen"]["min_trades"] = 250  # même plus strict : une version adoptée ne bouge plus
    with pytest.raises(ValidationRuleError, match="modifiée"):
        load_validation_config(write(tmp_path, data))


# --- protocole d'une spécification ---------------------------------------------------------------------------------


def spec(**changes: Any) -> ExperimentSpec:
    values: dict[str, Any] = {
        "registered_at": V2_ADOPTED,
        "primary_test": merged(TEST, statistic="block-bootstrap-mean", alpha=0.05, correction="BENJAMINI_HOCHBERG"),
        "min_sample": 200,
    }
    return ExperimentSpec.model_validate(spec_data(**{**values, **changes}))


def confirmation(**changes: Any) -> ExperimentSpec:
    test = merged(TEST, statistic="block-bootstrap-mean", alpha=0.05, correction="HOLM")
    return spec(purpose="CONFIRMATORY", primary_test=test, **{"min_sample": 30, **changes})


def test_a_conforming_specification_has_no_refusal() -> None:
    assert protocol_refusals(spec(), V2) == ()
    assert protocol_refusals(confirmation(), V2) == ()


def test_version_1_keeps_its_own_rules() -> None:
    t_test = spec(primary_test=merged(TEST, correction="BENJAMINI_HOCHBERG"), min_sample=150)
    assert protocol_refusals(t_test, V1) == ()


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"primary_test": merged(TEST, alpha=0.05, correction="BENJAMINI_HOCHBERG")}, "block-bootstrap-mean"),
        (
            {"primary_test": merged(TEST, statistic="block-bootstrap-mean", correction="BENJAMINI_HOCHBERG")},
            "alpha",
        ),
        ({"min_sample": 199}, "200 trades"),
    ],
)
def test_a_lowered_or_other_protocol_is_named(changes: dict[str, Any], reason: str) -> None:
    refusals = protocol_refusals(spec(**changes), V2)
    assert any(reason in item for item in refusals), refusals


def test_a_confirmation_reads_at_least_thirty_sealed_trades() -> None:
    refusals = protocol_refusals(confirmation(min_sample=29), V2)
    assert any("30 trades" in item for item in refusals), refusals


def test_a_descriptive_study_is_outside_the_protocol() -> None:
    descriptive = spec(purpose="DESCRIPTIVE", primary_test=None, min_sample=1)
    assert protocol_refusals(descriptive, V2) == ()


# --- témoin sur sa distribution ------------------------------------------------------------------------------------


def test_witness_seeds_are_derived_and_distinct() -> None:
    seeds = witness_seeds(20261206, SEEDS)
    assert len(seeds) == SEEDS == len(set(seeds))
    assert all(0 <= seed < 2**63 for seed in seeds)
    assert seeds == witness_seeds(20261206, SEEDS)
    assert seeds != witness_seeds(20261207, SEEDS)
    assert witness_seeds(20261206, 3) == seeds[:3]
    with pytest.raises(ValidationRuleError):
        witness_seeds(20261206, 0)


def test_the_witness_p_value_counts_ties_against_the_strategy() -> None:
    beaten = witness_test(0.10, [-0.05] * SEEDS, bound=V2)
    assert (beaten.p_value, beaten.at_least, beaten.count, beaten.beaten) == (1 / 200, 0, SEEDS, True)
    tied = witness_test(0.10, [0.10] * SEEDS, bound=V2)
    assert (tied.p_value, tied.beaten) == (1.0, False)


def test_the_witness_threshold_is_inclusive_at_five_percent() -> None:
    nine = [0.2] * 9 + [-0.05] * (SEEDS - 9)
    ten = [0.2] * 10 + [-0.05] * (SEEDS - 10)
    assert witness_test(0.10, nine, bound=V2).p_value == pytest.approx(0.05)
    assert witness_test(0.10, nine, bound=V2).beaten is True
    assert witness_test(0.10, ten, bound=V2).p_value == pytest.approx(0.055)
    assert witness_test(0.10, ten, bound=V2).beaten is False


@pytest.mark.parametrize(
    "witnesses",
    [[-0.05] * (SEEDS - 1), [-0.05] * (SEEDS + 1), [*([-0.05] * (SEEDS - 1)), math.nan]],
)
def test_a_witness_sample_other_than_the_declared_seeds_is_refused(witnesses: list[float]) -> None:
    with pytest.raises(ValidationRuleError):
        witness_test(0.10, witnesses, bound=V2)


def test_the_distribution_test_needs_version_2() -> None:
    with pytest.raises(ValidationRuleError, match="version"):
        witness_test(0.10, [-0.05] * SEEDS, bound=V1)


# --- décision en version 2 -----------------------------------------------------------------------------------------

GOOD = MarketEvidence(
    execution_prudence="VERIFIED",
    server_day_measured=True,
    data_quality_resolved=True,
    stressed_means={"SPREAD_STRESS": 0.05, "COST_MARKUP": 0.04, "COMBINED_STRESS": 0.02},
    strategy_mean=0.10,
    random_baseline_mean=-0.05,
    configurations_tested=4,
    pbo=0.05,
    deflated_sharpe=0.97,
    witness_means=tuple([-0.05] * SEEDS),
)


def _with(**changes: Any) -> MarketEvidence:
    values = {name: getattr(GOOD, name) for name in GOOD.__dataclass_fields__}
    return MarketEvidence(**{**values, **changes})


# Une affirmation MARKET d'exploration n'est soutenue en version 2 qu'avec les critères R1 à R7 sans rejet.
CRITERIA = judge(trades(HEALTHY))


def _decide(evidence: MarketEvidence, experiment: ExperimentSpec | None = None) -> Any:
    experiment = experiment or spec(strategy_id="trend-breakout")
    family = correct_family(
        [FamilyMember(experiment.experiment_id, 0.001), FamilyMember(uuid4(), None)],
        correction="BENJAMINI_HOCHBERG",
        alpha=0.05,
    )
    return decide(experiment, family=family, sequential=None, market=evidence, bound=V2, rejection=CRITERIA)


def test_v2_supports_when_the_strategy_beats_the_witness_distribution() -> None:
    decision = _decide(GOOD)
    assert (decision.decision, decision.reasons) == ("SUPPORTED", ())
    assert decision.metrics["validation_config_version"] == "2"
    assert decision.metrics["witness_p_value"] == pytest.approx(1 / 200)
    assert decision.metrics["witness_seeds"] == SEEDS


@pytest.mark.parametrize(
    ("evidence", "reason"),
    [
        (_with(witness_means=None), "témoin aléatoire absent"),
        (_with(witness_means=tuple([0.2] * 10 + [-0.05] * (SEEDS - 10))), "p_témoin 0.055"),
    ],
)
def test_v2_names_a_witness_not_beaten(evidence: MarketEvidence, reason: str) -> None:
    decision = _decide(evidence)
    assert decision.decision == "INCONCLUSIVE"
    assert any(reason in item for item in decision.reasons), decision.reasons


def test_v2_ignores_the_single_seed_comparison() -> None:
    # Le témoin d'une seule graine au-dessus de la stratégie ne décide plus : seule la distribution compte.
    assert _decide(_with(random_baseline_mean=0.5)).decision == "SUPPORTED"


def test_v2_refuses_to_judge_a_specification_outside_the_protocol() -> None:
    t_test = spec(primary_test=merged(TEST, alpha=0.05, correction="BENJAMINI_HOCHBERG"))
    with pytest.raises(ValidationRuleError, match="protocole"):
        _decide(GOOD, t_test)


def test_v2_keeps_the_sample_rule() -> None:
    experiment = spec()
    family = correct_family(
        [FamilyMember(experiment.experiment_id, 0.001)], correction="BENJAMINI_HOCHBERG", alpha=0.05
    )
    short = decide(experiment, family=family, sequential=None, market=GOOD, bound=V2, n_observations=199)
    assert (short.decision, short.reasons) == ("INCONCLUSIVE", ("échantillon préenregistré non atteint",))
