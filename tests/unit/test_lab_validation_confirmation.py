"""Lecture du segment final scellé en version 2 (N13-bis) : une seule séance pour les finalistes des familles, gelées
avant la lecture, correction de Holm sur ces confirmations, 30 trades au moins par finaliste (``INCONCLUSIVE`` en
dessous, jamais retirée de la correction), R net moyen strictement positif (R8)."""

from __future__ import annotations

import itertools
import random
from uuid import uuid4

import pytest

from traderia.lab.validation import (
    SealedReading,
    ValidationRuleError,
    confirm_sealed_session,
    holm,
    load_validation_config,
)

CONFIG = load_validation_config()
V1 = CONFIG.versions["1"]
V2 = CONFIG.versions["2"]
FROZEN = "f" * 64
SEED = 20261216


def values(pattern: list[float], n: int) -> tuple[float, ...]:
    return tuple(itertools.islice(itertools.cycle(pattern), n))


STRONG = [0.9, 1.1, -0.3, 0.7, 0.5]  # moyenne 0,58 R
FLAT_LOSS = [0.4, -0.5]  # moyenne -0,05 R


def reading(family: str, series: tuple[float, ...], *, frozen: str | None = FROZEN) -> SealedReading:
    return SealedReading(family=family, experiment_id=uuid4(), spec_sha256=frozen, values=series)


def test_two_strong_finalists_are_confirmed_together_with_holm() -> None:
    tb = reading("trend-breakout", values(STRONG, 40))
    mr = reading("mean-reversion", values(STRONG, 35))
    verdicts = confirm_sealed_session([tb, mr], bound=V2, seed=SEED)
    assert [v.experiment_id for v in verdicts] == [tb.experiment_id, mr.experiment_id]
    assert [v.decision for v in verdicts] == ["SUPPORTED", "SUPPORTED"]
    expected = holm([v.p_value for v in verdicts], 0.05).adjusted
    assert tuple(v.adjusted_p_value for v in verdicts) == expected
    assert all(v.correction == "HOLM" and v.family_size == 2 for v in verdicts)
    assert all(v.adjusted_p_value >= v.p_value for v in verdicts)
    assert verdicts[0].n == 40 and verdicts[0].mean == pytest.approx(0.58)


def test_a_finalist_under_thirty_trades_is_inconclusive_and_still_counts() -> None:
    short = reading("trend-breakout", values(STRONG, 29))
    full = reading("mean-reversion", values(STRONG, 40))
    first, second = confirm_sealed_session([short, full], bound=V2, seed=SEED)
    assert first.decision == "INCONCLUSIVE"
    assert any("30 trades" in reason for reason in first.reasons)
    assert first.p_value == 1.0  # jamais retirée de la correction
    assert second.adjusted_p_value == pytest.approx(min(1.0, 2 * second.p_value))
    assert second.family_size == 2


def test_a_non_positive_sealed_mean_is_rejected_by_r8() -> None:
    (verdict,) = confirm_sealed_session([reading("mean-reversion", values(FLAT_LOSS, 60))], bound=V2, seed=SEED)
    assert verdict.decision == "NOT_SUPPORTED"
    assert any("R8" in reason for reason in verdict.reasons)


def test_a_positive_but_weak_finalist_is_not_supported() -> None:
    rng = random.Random(7)  # noqa: S311 - bruit reproductible, pas de la cryptographie
    noise = [rng.uniform(-1.0, 1.0) for _ in range(40)]
    centre = sum(noise) / len(noise)
    weak = tuple(x - centre + 0.01 for x in noise)  # moyenne 0,01 R exactement : signe positif, aucune preuve
    (verdict,) = confirm_sealed_session([reading("trend-breakout", weak)], bound=V2, seed=SEED)
    assert verdict.decision == "NOT_SUPPORTED"
    assert verdict.adjusted_p_value > 0.05


def test_the_session_is_deterministic() -> None:
    series = values(STRONG, 40)
    first = confirm_sealed_session([reading("trend-breakout", series)], bound=V2, seed=SEED)
    second = confirm_sealed_session([reading("trend-breakout", series)], bound=V2, seed=SEED)
    assert first[0].p_value == second[0].p_value


@pytest.mark.parametrize(
    "readings",
    [
        [],
        [reading("trend-breakout", values(STRONG, 40)), reading("trend-breakout", values(STRONG, 40))],
        [reading("trend-breakout", values(STRONG, 40), frozen=None)],
    ],
    ids=["empty", "two-finalists-one-family", "not-frozen"],
)
def test_an_ill_formed_session_is_refused(readings: list[SealedReading]) -> None:
    with pytest.raises(ValidationRuleError):
        confirm_sealed_session(readings, bound=V2, seed=SEED)


def test_the_same_experiment_cannot_be_read_twice_in_a_session() -> None:
    first = reading("trend-breakout", values(STRONG, 40))
    again = SealedReading(
        family="mean-reversion", experiment_id=first.experiment_id, spec_sha256=FROZEN, values=first.values
    )
    with pytest.raises(ValidationRuleError):
        confirm_sealed_session([first, again], bound=V2, seed=SEED)


def test_the_sealed_session_needs_version_2() -> None:
    with pytest.raises(ValidationRuleError, match="version"):
        confirm_sealed_session([reading("trend-breakout", values(STRONG, 40))], bound=V1, seed=SEED)
