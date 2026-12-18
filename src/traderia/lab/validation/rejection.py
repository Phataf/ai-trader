"""Critères de rejet R1 à R8, version 2 des seuils (N13-bis). Ils ne peuvent que **rejeter** : un critère tenu ne
soutient rien, et un nombre de trades insuffisant reste ``INCONCLUSIVE`` (règle de l'échantillon), jamais un rejet.

- **R1** (trend-breakout) : part du gain net venant des ``r1_top_trades`` meilleurs trades ; rejet au-dessus de
  ``r1_top_share_max``, ou si le gain net est nul ou négatif.
- **R2** (les deux) : part des sous-périodes déclarées avant lecture à R moyen négatif ; rejet au-dessus de
  ``r2_negative_share_max``.
- **R3** (mean-reversion) : perte moyenne d'un trade stoppé rapportée au gain moyen d'un gagnant ; rejet au-dessus de
  ``r3_loss_to_win_max`` quand le taux de réussite est sous ``r3_win_rate_below``.
- **R4** (les deux) : R moyen par sens ; rejet si un sens gagne et que l'autre perd plus de ``r4_side_loss_max_r``.
- **R5** (les deux) : test principal refait avec des blocs de ``r5_block_length`` trades ; rejet si sa valeur p
  dépasse l'alpha gelé.
- **R6** (les deux) : part des trades venant d'une seule fenêtre de test ; rejet au-dessus de ``r6_window_share_max``.
- **R7** (les deux) : paramètres du témoin écrits dans la spécification avant l'essai (``declaration.py``) ; rejet
  s'ils manquent, sont illisibles ou diffèrent de ceux employés.
- **R8** (les deux) : R net moyen de la finaliste sur le segment scellé ; rejet s'il est au plus nul.

Les trades sont dans l'ordre de clôture ; les blocs se comptent en trades, jamais en jours calendaires.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal

from traderia.core.contracts import Side

from .config import BoundThresholds, FrozenThresholds, RejectionThresholds
from .errors import ValidationRuleError
from .splits import Subperiod
from .statistics import block_bootstrap_mean

RejectionFamily = Literal["trend-breakout", "mean-reversion"]
REJECTION_FAMILIES: Final[tuple[RejectionFamily, ...]] = ("trend-breakout", "mean-reversion")


@dataclass(frozen=True, slots=True)
class ClosedTrade:
    """Un trade hors échantillon : clôture (UTC), sens, R net, sorti au stop ou non, fenêtre de test."""

    closed_at: datetime
    side: Side
    r: float
    stopped: bool
    window: int


@dataclass(frozen=True, slots=True)
class Criterion:
    code: str
    applies: bool
    rejected: bool
    value: float | None
    threshold: float | None
    reason: str


@dataclass(frozen=True, slots=True)
class RejectionReport:
    family: RejectionFamily
    criteria: tuple[Criterion, ...]

    @property
    def rejected(self) -> bool:
        return any(criterion.rejected for criterion in self.criteria)

    @property
    def reasons(self) -> tuple[str, ...]:
        return tuple(f"{c.code} : {c.reason}" for c in self.criteria if c.rejected)


def _skipped(code: str, reason: str) -> Criterion:
    return Criterion(code=code, applies=False, rejected=False, value=None, threshold=None, reason=reason)


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def _r1(trades: Sequence[ClosedTrade], family: RejectionFamily, limits: RejectionThresholds) -> Criterion:
    if family != "trend-breakout":
        return _skipped("R1", "concentration du gain : trend-breakout seulement")
    threshold = float(limits.r1_top_share_max)
    total = sum(trade.r for trade in trades)
    if total <= 0.0:
        return Criterion("R1", True, True, None, threshold, f"gain net {total:.4f} R au plus nul")
    top = sum(sorted((trade.r for trade in trades), reverse=True)[: limits.r1_top_trades])
    share = top / total
    rejected = share > threshold
    return Criterion(
        "R1", True, rejected, share, threshold, f"{limits.r1_top_trades} meilleurs trades : {share:.1%} du gain net"
    )


def _r2(trades: Sequence[ClosedTrade], subperiods: Sequence[Subperiod], limits: RejectionThresholds) -> Criterion:
    by_period: dict[str, list[float]] = {}
    for trade in trades:
        found = [p for p in subperiods if p.segment.start <= trade.closed_at < p.segment.end]
        if len(found) != 1:
            raise ValidationRuleError("trade hors des sous-périodes déclarées avant lecture")
        by_period.setdefault(found[0].label, []).append(trade.r)
    negative = sum(1 for values in by_period.values() if _mean(values) < 0.0)
    share = negative / len(by_period)
    threshold = float(limits.r2_negative_share_max)
    return Criterion(
        "R2", True, share > threshold, share, threshold, f"{negative} sous-périodes négatives sur {len(by_period)}"
    )


def _r3(trades: Sequence[ClosedTrade], family: RejectionFamily, limits: RejectionThresholds) -> Criterion:
    if family != "mean-reversion":
        return _skipped("R3", "queue des pertes : mean-reversion seulement")
    winners = [trade.r for trade in trades if trade.r > 0.0]
    stopped = [-trade.r for trade in trades if trade.stopped and trade.r < 0.0]
    win_rate = len(winners) / len(trades)
    ratio = 0.0 if not stopped else (math.inf if not winners else _mean(stopped) / _mean(winners))
    threshold = float(limits.r3_loss_to_win_max)
    rejected = win_rate < float(limits.r3_win_rate_below) and ratio > threshold
    return Criterion(
        "R3", True, rejected, ratio, threshold, f"perte stoppée / gain : {ratio:.2f}, réussite {win_rate:.1%}"
    )


def _r4(trades: Sequence[ClosedTrade], limits: RejectionThresholds) -> Criterion:
    buys = [trade.r for trade in trades if trade.side == Side.BUY]
    sells = [trade.r for trade in trades if trade.side == Side.SELL]
    if not buys or not sells:
        return _skipped("R4", "un seul sens traité")
    low, high = sorted((_mean(buys), _mean(sells)))
    threshold = float(limits.r4_side_loss_max_r)
    rejected = high > 0.0 and low < -threshold
    reason = f"R moyen : achats {_mean(buys):.4f}, ventes {_mean(sells):.4f}"
    return Criterion("R4", True, rejected, low, -threshold, reason)


def _r5(trades: Sequence[ClosedTrade], bound: BoundThresholds, frozen: FrozenThresholds, seed: int) -> Criterion:
    limits = bound.thresholds.rejection
    if limits is None:  # exclu par l'appelant
        raise ValidationRuleError("critères de rejet absents")
    if len(trades) < limits.r5_block_length:
        return _skipped("R5", f"moins de {limits.r5_block_length} trades")
    outcome = block_bootstrap_mean(
        [trade.r for trade in trades],
        null_value=0.0,
        alternative="GREATER",
        block_length=limits.r5_block_length,
        resamples=bound.thresholds.bootstrap.resamples,
        seed=seed,
    )
    alpha = float(frozen.alpha_max)
    return Criterion(
        "R5",
        True,
        outcome.p_value > alpha,
        outcome.p_value,
        alpha,
        f"blocs de {limits.r5_block_length} trades : valeur p {outcome.p_value:.4f}",
    )


def _r6(trades: Sequence[ClosedTrade], limits: RejectionThresholds) -> Criterion:
    counts: dict[int, int] = {}
    for trade in trades:
        counts[trade.window] = counts.get(trade.window, 0) + 1
    window, count = max(sorted(counts.items()), key=lambda item: item[1])
    share = count / len(trades)
    threshold = float(limits.r6_window_share_max)
    return Criterion("R6", True, share > threshold, share, threshold, f"fenêtre {window} : {share:.1%} des trades")


def _r7(declared: Mapping[str, str] | None, used: Mapping[str, str], problem: str | None) -> Criterion:
    if problem is not None:
        return Criterion("R7", True, True, None, None, f"déclaration du témoin illisible : {problem}")
    if declared is None:
        return Criterion("R7", True, True, None, None, "paramètres du témoin absents de la spécification")
    if dict(declared) != dict(used):
        return Criterion("R7", True, True, None, None, "témoin employé différent de celui de la spécification")
    return Criterion("R7", True, False, None, None, "témoin réglé comme la spécification")


def _r8(sealed_mean: float | None) -> Criterion:
    if sealed_mean is None:
        return _skipped("R8", "segment scellé pas encore lu")
    if not math.isfinite(sealed_mean):
        raise ValidationRuleError("moyenne du segment scellé non finie")
    return Criterion(
        "R8", True, sealed_mean <= 0.0, sealed_mean, 0.0, f"R net moyen sur le segment scellé : {sealed_mean:.4f}"
    )


def rejection_criteria(
    trades: Sequence[ClosedTrade],
    *,
    family: str,
    subperiods: Sequence[Subperiod],
    witness_declared: Mapping[str, str] | None,
    witness_used: Mapping[str, str],
    sealed_mean: float | None,
    bound: BoundThresholds,
    seed: int,
    witness_problem: str | None = None,
) -> RejectionReport:
    """Les huit critères, dans l'ordre ; un critère hors de sa famille est consigné comme non applicable.
    ``witness_problem`` : raison pour laquelle la déclaration du témoin n'a pas pu être lue (R7 rejette alors)."""
    limits, frozen = bound.thresholds.rejection, bound.thresholds.frozen
    if limits is None or frozen is None:
        raise ValidationRuleError(f"critères R1 à R8 : version 2 des seuils (version {bound.version})")
    if family not in REJECTION_FAMILIES:
        raise ValidationRuleError(f"famille {family} hors des critères R1 à R8")
    if not trades:
        raise ValidationRuleError("aucun trade : la règle de l'échantillon s'applique, pas un critère de rejet")
    if not subperiods:
        raise ValidationRuleError("sous-périodes déclarées avant lecture absentes")
    for trade in trades:
        if trade.closed_at.tzinfo is None or not math.isfinite(trade.r):
            raise ValidationRuleError("trade sans fuseau ou de R non fini")
    chosen: RejectionFamily = "trend-breakout" if family == "trend-breakout" else "mean-reversion"
    criteria = (
        _r1(trades, chosen, limits),
        _r2(trades, subperiods, limits),
        _r3(trades, chosen, limits),
        _r4(trades, limits),
        _r5(trades, bound, frozen, seed),
        _r6(trades, limits),
        _r7(witness_declared, witness_used, witness_problem),
        _r8(sealed_mean),
    )
    return RejectionReport(family=chosen, criteria=criteria)


__all__ = [
    "REJECTION_FAMILIES",
    "ClosedTrade",
    "Criterion",
    "RejectionFamily",
    "RejectionReport",
    "rejection_criteria",
]
