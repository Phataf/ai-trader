"""Jour du serveur écrit explicitement (``server_day_measured``) : une valeur inconnue n'est jamais favorable.

Le moteur écrit toujours la clé, vraie ou fausse ; une clé absente, nulle ou d'un autre type vaut « non mesuré » et
interdit toute conclusion ``MARKET``. La base ne connaît pas cette clé : la règle est une garde applicative. Les témoins
aléatoires du walk-forward découpent leurs barres ``D1`` sur le même jour du serveur que la stratégie. Données fictives.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.contract.test_lab_contracts import result_data
from tests.lab_backtest_support import repository_root
from tests.unit.test_lab_backtest_walkforward_witnesses import V2_TEST
from tests.unit.test_lab_backtest_xm import DAILY, daily_request, fictitious_day, xm_lab
from tests.unit.test_lab_validation_decision import OBSERVED, decided, forward
from traderia.core.contracts.lab import ExperimentResult
from traderia.core.ports import FixedClock
from traderia.lab.backtest import BreakoutWitness, WalkForwardRequest, feed, run_walk_forward_experiment
from traderia.lab.backtest import walkforward as walkforward_module
from traderia.lab.registry import spec_digest
from traderia.lab.registry.conclusions import (
    conclusion_refusals,
    evidence_refusals,
    has_evidence_prudence,
    has_unmeasured_server_day,
)
from traderia.lab.registry.server_day import UTC_MIDNIGHT, ServerDay
from traderia.lab.validation import WalkForwardScheme, load_validation_config

ABSENT = "<absente>"
"""Sentinelle : la clé n'est pas écrite."""


def concluding(day: Any, decision: str = "SUPPORTED") -> ExperimentResult:
    """Résultat ``MARKET`` qui conclut, de prudence justifiée ; seul le jour du serveur varie."""
    metrics: dict[str, Any] = {
        "mean-r": 0.1,
        "execution_prudence": "VERIFIED",
        "execution_costs": "PARTIALLY_DECLARED",
        "data_quality_resolved": True,
    }
    if day != ABSENT:
        metrics["server_day_measured"] = day
    return ExperimentResult.model_validate(result_data(decision=decision, metrics=metrics))


@pytest.mark.parametrize("day", [ABSENT, None, False, "true", 1])
def test_an_unknown_server_day_is_never_a_measure(day: Any) -> None:
    for decision in ("SUPPORTED", "NOT_SUPPORTED"):
        unknown = concluding(day, decision)
        assert unknown.claim == "MARKET"
        assert has_unmeasured_server_day(unknown)
        assert not has_evidence_prudence(unknown)
        assert any("jour du serveur" in reason for reason in conclusion_refusals(unknown))
    supported = concluding(day)
    assert evidence_refusals([supported.experiment_id], [supported])


def test_only_an_explicit_true_is_a_measured_server_day() -> None:
    measured = concluding(True)
    assert not has_unmeasured_server_day(measured)
    assert has_evidence_prudence(measured)
    assert conclusion_refusals(measured) == []
    assert evidence_refusals([measured.experiment_id], [measured]) == []


@pytest.mark.parametrize("measured", [True, False])
def test_a_decision_result_keeps_the_written_server_day(measured: bool) -> None:
    recorded = decided(forward(), **{**OBSERVED, "server_day_measured": measured})
    assert recorded.metrics["server_day_measured"] is measured


@pytest.mark.slow
def test_the_walk_forward_witnesses_cut_daily_bars_on_the_server_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Version 2 : les témoins aléatoires lisent des barres ``D1`` ; elles sont découpées sur le jour préenregistré,
    comme celles de la stratégie et du témoin de base, jamais à minuit UTC."""
    registered = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    day = fictitious_day()
    seen: list[ServerDay] = []
    original = feed.build_series

    def spy(bars: Iterable[Any], timeframes: Sequence[Any] = (), server_day: ServerDay = UTC_MIDNIGHT) -> Any:
        seen.append(server_day)
        return original(bars, timeframes, server_day)

    monkeypatch.setattr(walkforward_module, "build_series", spy)
    descriptor, recorder, _ = xm_lab(tmp_path)
    request = daily_request(descriptor, day)
    v2 = {"registered_at": registered, "primary_test": V2_TEST, "min_sample": 200, "spec_sha256": None}
    spec = request.spec.model_copy(update=v2)
    request = dataclasses.replace(request, spec=spec.model_copy(update={"spec_sha256": spec_digest(spec)}))
    bound = load_validation_config().for_registration(registered)
    assert bound.thresholds.protocol_v2  # témoins aléatoires
    run_walk_forward_experiment(
        WalkForwardRequest(
            backtest=request,
            scheme=WalkForwardScheme(
                mode="ANCHORED", train_trading_days=8, test_trading_days=5, embargo_trading_days=1
            ),
            baseline_factory=lambda seed: BreakoutWitness(seed, DAILY),
        ),
        recorder=recorder,
        catalog=recorder.catalog,
        clock=FixedClock(registered + timedelta(hours=1)),
        repository=repository_root(),
        bound=bound,
        prior_exposures=[],
        family_experiment_ids=[],
        equivalences=recorder.index,
    )
    assert seen
    assert all(item == day for item in seen), [item.label for item in seen]
