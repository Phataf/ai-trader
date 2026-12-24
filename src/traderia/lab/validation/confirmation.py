"""Lecture du segment final scellé, version 2 des seuils (N13-bis).

Une **seule séance** reçoit la finaliste de chaque famille, gelée avant la lecture (``spec_sha256``) : la correction de
Holm porte sur ces confirmations ensemble. Pour chaque finaliste :

- moins de ``sealed_segment.min_trades`` trades (30) : ``INCONCLUSIVE``, valeur p comptée à 1 dans la correction,
  jamais retirée ; le segment ne se rouvre pas ;
- R net moyen au plus nul : ``NOT_SUPPORTED`` (R8) ;
- valeur p de Holm au-dessus de l'alpha gelé : ``NOT_SUPPORTED`` ;
- sinon ``SUPPORTED``, qui reste une conclusion de recherche sur le passé, jamais une qualification (ADR 0009).

La statistique est le bootstrap par blocs de la version en vigueur (option A), unilatéral, graine de la séance. Que la
séance soit unique, et qu'une finaliste qui échoue ne soit pas remplacée, se garantit par l'exposition du segment au
registre : cette fonction ne rend que le jugement d'une séance.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from .config import BoundThresholds
from .errors import ValidationRuleError
from .statistics import block_bootstrap_mean, finite_sample, holm

_SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class SealedReading:
    """R nets d'une finaliste sur le segment scellé, dans l'ordre de clôture."""

    family: str
    experiment_id: UUID
    spec_sha256: str | None  # spécification gelée avant la lecture
    values: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class SealedVerdict:
    experiment_id: UUID
    family: str
    n: int
    mean: float | None
    p_value: float
    adjusted_p_value: float
    correction: Literal["HOLM"]
    family_size: int
    decision: Literal["SUPPORTED", "NOT_SUPPORTED", "INCONCLUSIVE"]
    reasons: tuple[str, ...]


def _check_session(readings: Sequence[SealedReading]) -> None:
    if not readings:
        raise ValidationRuleError("séance du segment scellé sans finaliste")
    families = [reading.family for reading in readings]
    if len(set(families)) != len(families):
        raise ValidationRuleError("une seule finaliste par famille dans la séance")
    experiments = [reading.experiment_id for reading in readings]
    if len(set(experiments)) != len(experiments):
        raise ValidationRuleError("une expérience lue deux fois dans la séance")
    for reading in readings:
        if reading.spec_sha256 is None or not _SHA256.fullmatch(reading.spec_sha256):
            raise ValidationRuleError(f"finaliste {reading.family} non gelée avant la lecture (spec_sha256)")


def confirm_sealed_session(
    readings: Sequence[SealedReading], *, bound: BoundThresholds, seed: int
) -> tuple[SealedVerdict, ...]:
    """Jugement de la séance, dans l'ordre des finalistes reçues."""
    thresholds = bound.thresholds
    sealed, frozen = thresholds.sealed_segment, thresholds.frozen
    if sealed is None or frozen is None:
        raise ValidationRuleError(f"séance du segment scellé : version 2 des seuils (version {bound.version})")
    _check_session(readings)
    alpha = float(frozen.alpha_max)
    samples = [finite_sample(reading.values, 0) for reading in readings]
    raw: list[float] = []
    for sample in samples:
        if len(sample) < sealed.min_trades:
            raw.append(1.0)
            continue
        outcome = block_bootstrap_mean(
            sample,
            null_value=0.0,
            alternative="GREATER",
            block_length=thresholds.bootstrap.block_length,
            resamples=thresholds.bootstrap.resamples,
            seed=seed,
        )
        raw.append(outcome.p_value)
    adjusted = holm(raw, alpha).adjusted
    verdicts: list[SealedVerdict] = []
    for reading, sample, p_value, adjusted_p in zip(readings, samples, raw, adjusted, strict=True):
        mean = sum(sample) / len(sample) if sample else None
        decision: Literal["SUPPORTED", "NOT_SUPPORTED", "INCONCLUSIVE"]
        if len(sample) < sealed.min_trades:
            decision = "INCONCLUSIVE"
            reasons: tuple[str, ...] = (
                f"segment scellé : {len(sample)} trades, {sealed.min_trades} trades au moins ; il ne se rouvre pas",
            )
        elif mean is not None and mean <= 0.0:
            decision, reasons = "NOT_SUPPORTED", (f"R8 : R net moyen {mean:.4f} au plus nul sur le segment scellé",)
        elif adjusted_p > alpha:
            decision, reasons = "NOT_SUPPORTED", (f"non significatif après Holm ({adjusted_p:.4f} > {alpha})",)
        else:
            decision, reasons = "SUPPORTED", ()
        verdicts.append(
            SealedVerdict(
                experiment_id=reading.experiment_id,
                family=reading.family,
                n=len(sample),
                mean=mean,
                p_value=p_value,
                adjusted_p_value=adjusted_p,
                correction="HOLM",
                family_size=len(readings),
                decision=decision,
                reasons=reasons,
            )
        )
    return tuple(verdicts)


__all__ = ["SealedReading", "SealedVerdict", "confirm_sealed_session"]
