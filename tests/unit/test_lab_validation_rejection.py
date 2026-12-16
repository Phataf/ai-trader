"""Critères de rejet R1 à R8 de la version 2 (N13-bis) : ils ne peuvent que rejeter, chacun nommé avec sa valeur et
son seuil ; R1 vaut pour ``trend-breakout``, R3 pour ``mean-reversion``, les autres pour les deux familles."""

from __future__ import annotations

import itertools
import random
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from traderia.core.contracts import Side
from traderia.lab.validation import (
    ClosedTrade,
    Criterion,
    RejectionReport,
    Segment,
    Subperiod,
    ValidationRuleError,
    load_validation_config,
    rejection_criteria,
)

CONFIG = load_validation_config()
V1 = CONFIG.versions["1"]
V2 = CONFIG.versions["2"]
SEED = 20261216
YEARS = (2024, 2025, 2026)
SUBPERIODS = tuple(
    Subperiod(
        label=str(year),
        segment=Segment(
            start=datetime(year, 1, 1, tzinfo=UTC), end=datetime(year + 1, 1, 1, tzinfo=UTC), trading_days=260
        ),
    )
    for year in YEARS
)
WITNESS = {"stop_ranges": "2", "target_ranges": "3", "probability": "0.05"}
HEALTHY = [1.0, -0.5, 0.8, -0.4, 0.6]  # moyenne 0,3 R


def noisy(n: int, drift: float, seed: int = 7) -> list[float]:
    """Bruit uniforme sur [-1, 1] plus une dérive : aucune périodicité qui annulerait la variance des blocs."""
    rng = random.Random(seed)  # noqa: S311 - bruit reproductible, pas de la cryptographie
    return [rng.uniform(-1.0, 1.0) + drift for _ in range(n)]


def trades(
    pattern: Sequence[float],
    n: int = 120,
    *,
    sides: Sequence[Side] = (Side.BUY, Side.SELL),
    windows: int = 4,
    years: Sequence[int] = YEARS,
) -> tuple[ClosedTrade, ...]:
    """``n`` trades répartis régulièrement entre années, fenêtres et sens ; un R négatif est un trade stoppé."""
    rs = list(itertools.islice(itertools.cycle(pattern), n))
    side_cycle = itertools.cycle(sides)
    result = []
    for index, r in enumerate(rs):
        year = years[index * len(years) // n]
        result.append(
            ClosedTrade(
                closed_at=datetime(year, 3, 1, tzinfo=UTC) + timedelta(hours=index),
                side=next(side_cycle),
                r=r,
                stopped=r < 0,
                window=index * windows // n,
            )
        )
    return tuple(result)


def judge(series: Sequence[ClosedTrade], family: str = "trend-breakout", **changes: Any) -> RejectionReport:
    values: dict[str, Any] = {
        "family": family,
        "subperiods": SUBPERIODS,
        "witness_declared": WITNESS,
        "witness_used": WITNESS,
        "sealed_mean": None,
        "bound": V2,
        "seed": SEED,
    }
    return rejection_criteria(series, **{**values, **changes})


def by_code(report: RejectionReport, code: str) -> Criterion:
    (criterion,) = [c for c in report.criteria if c.code == code]
    return criterion


@pytest.mark.parametrize("family", ["trend-breakout", "mean-reversion"])
def test_a_healthy_series_passes_every_criterion(family: str) -> None:
    report = judge(trades(HEALTHY), family)
    assert [c.code for c in report.criteria] == ["R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8"]
    assert report.rejected is False
    assert report.reasons == ()


def test_family_specific_criteria_apply_to_their_family_only() -> None:
    tb, mr = judge(trades(HEALTHY), "trend-breakout"), judge(trades(HEALTHY), "mean-reversion")
    assert (by_code(tb, "R1").applies, by_code(tb, "R3").applies) == (True, False)
    assert (by_code(mr, "R1").applies, by_code(mr, "R3").applies) == (False, True)
    assert by_code(tb, "R8").applies is False  # segment scellé pas encore lu


def test_r1_rejects_a_gain_carried_by_five_trades() -> None:
    series = (*trades([10.0], 5), *trades([0.1, -0.15], 115))
    report = judge(series)
    criterion = by_code(report, "R1")
    assert criterion.rejected and criterion.value is not None and criterion.value > 0.5
    assert report.rejected and any(reason.startswith("R1") for reason in report.reasons)
    assert by_code(judge(series, "mean-reversion"), "R1").rejected is False


def test_r2_rejects_more_than_half_the_subperiods_negative() -> None:
    series = (
        *trades([-0.2], 40, years=(2024,)),
        *trades([-0.1], 40, years=(2025,)),
        *trades([2.0], 40, years=(2026,)),
    )
    criterion = by_code(judge(series), "R2")
    assert criterion.rejected and criterion.value == pytest.approx(2 / 3)


def test_r2_accepts_exactly_half() -> None:
    four = (
        *SUBPERIODS,
        Subperiod("2027", Segment(datetime(2027, 1, 1, tzinfo=UTC), datetime(2028, 1, 1, tzinfo=UTC), 260)),
    )
    series = (
        *trades([-0.2], 30, years=(2024,)),
        *trades([-0.1], 30, years=(2025,)),
        *trades([1.0], 30, years=(2026,)),
        *trades([1.0], 30, years=(2027,)),
    )
    assert by_code(judge(series, subperiods=four), "R2").rejected is False


def test_r2_refuses_a_trade_outside_the_declared_subperiods() -> None:
    with pytest.raises(ValidationRuleError, match="sous-périodes"):
        judge(trades(HEALTHY, years=(2023,)))


def test_r3_rejects_heavy_stopped_losses_with_a_low_win_rate() -> None:
    criterion = by_code(judge(trades([0.4, -1.0]), "mean-reversion"), "R3")
    assert criterion.rejected and criterion.value == pytest.approx(2.5)


def test_r3_accepts_the_same_ratio_with_a_high_win_rate() -> None:
    assert by_code(judge(trades([0.4, 0.4, 0.4, -1.0], 120), "mean-reversion"), "R3").rejected is False


def test_r4_rejects_one_side_carrying_the_gain_while_the_other_loses() -> None:
    series = (*trades([0.5], 60, sides=(Side.BUY,)), *trades([-0.2], 60, sides=(Side.SELL,)))
    criterion = by_code(judge(series), "R4")
    assert criterion.rejected and criterion.value == pytest.approx(-0.2)


def test_r4_tolerates_a_small_loss_on_one_side() -> None:
    series = (*trades([0.5], 60, sides=(Side.BUY,)), *trades([-0.05], 60, sides=(Side.SELL,)))
    assert by_code(judge(series), "R4").rejected is False


def test_r4_does_not_apply_to_a_single_side() -> None:
    assert by_code(judge(trades(HEALTHY, sides=(Side.BUY,))), "R4").applies is False


def test_r5_rejects_a_result_that_does_not_survive_blocks_of_ten() -> None:
    criterion = by_code(judge(trades(noisy(120, 0.03))), "R5")
    assert criterion.rejected and criterion.value is not None and criterion.value > 0.05


def test_r6_rejects_trades_concentrated_in_one_window() -> None:
    series = trades(HEALTHY)
    concentrated = tuple(
        ClosedTrade(closed_at=t.closed_at, side=t.side, r=t.r, stopped=t.stopped, window=0 if i < 70 else 1)
        for i, t in enumerate(series)
    )
    criterion = by_code(judge(concentrated), "R6")
    assert criterion.rejected and criterion.value == pytest.approx(70 / 120)


@pytest.mark.parametrize("declared", [None, {**WITNESS, "probability": "0.10"}])
def test_r7_rejects_a_witness_not_declared_before_the_trial(declared: dict[str, str] | None) -> None:
    assert by_code(judge(trades(HEALTHY), witness_declared=declared), "R7").rejected is True


@pytest.mark.parametrize(("sealed", "rejected"), [(-0.01, True), (0.0, True), (0.05, False)])
def test_r8_rejects_a_non_positive_sealed_mean(sealed: float, rejected: bool) -> None:
    criterion = by_code(judge(trades(HEALTHY), sealed_mean=sealed), "R8")
    assert criterion.applies and criterion.rejected is rejected


def test_the_report_is_deterministic() -> None:
    assert judge(trades(noisy(120, 0.03))) == judge(trades(noisy(120, 0.03)))


@pytest.mark.parametrize(
    "changes",
    [{"family": "opening-breakout"}, {"bound": V1}],
    ids=["unknown-family", "version-1"],
)
def test_criteria_outside_their_scope_are_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationRuleError):
        judge(trades(HEALTHY), **changes)


def test_an_empty_series_is_refused() -> None:
    with pytest.raises(ValidationRuleError):
        judge(())
