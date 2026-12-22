"""Walk-forward générique (jalon 2.4, incrément 5) : fenêtres de ``splits``, exposition consignée avant chaque
lecture, purge, agrégation hors échantillon seulement.

Ce module ne connaît pas le moteur de backtest : l'appelant fournit ``evaluate`` (une fenêtre -> observations du
test) et ``before_read`` (consigne l'exposition de la fenêtre au registre ; une exposition refusée arrête tout).
L'adaptateur du moteur est ``traderia.lab.backtest.walkforward``.

Règle des expositions (plan 2.4, complément 5) : une fenêtre de test qui chevauche une exposition antérieure d'une
**autre expérience de la même famille**, ou un usage antérieur déclaré (``DECLARED``), n'est jamais lue comme hors
échantillon vierge si elle partage un instrument ou un sous-jacent déclaré, quels que soient le courtier et le nom du
symbole (ADR 0035, § 7). Elle est comptée à part (``previously_exposed``) et exclue de ``virgin_out_of_sample`` ; une
conclusion ``MARKET`` est alors refusée (``decision``). Le contrôle se fait **avant** la consignation de la fenêtre.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from traderia.lab.registry import DataExposure, EquivalenceIndex, InstrumentRef, undeclared_instruments

from .errors import ValidationRuleError
from .splits import HoldingPeriod, Segment, WalkForwardWindow, purge


class Observation(HoldingPeriod, Protocol):
    """Une observation hors échantillon : sa détention et sa valeur dans l'unité de l'indicateur (R)."""

    @property
    def value(self) -> float: ...


@dataclass(frozen=True, slots=True)
class WindowOutcome[T: Observation]:
    window: WalkForwardWindow
    kept: tuple[T, ...]
    purged: int
    previously_exposed: bool


@dataclass(frozen=True, slots=True)
class WalkForwardResult[T: Observation]:
    windows: tuple[WindowOutcome[T], ...]

    @property
    def out_of_sample(self) -> tuple[T, ...]:
        return tuple(item for outcome in self.windows for item in outcome.kept)

    @property
    def virgin_out_of_sample(self) -> tuple[T, ...]:
        return tuple(item for outcome in self.windows if not outcome.previously_exposed for item in outcome.kept)

    @property
    def purged(self) -> int:
        return sum(outcome.purged for outcome in self.windows)

    @property
    def previously_exposed_windows(self) -> int:
        return sum(1 for outcome in self.windows if outcome.previously_exposed)


def run_walk_forward[T: Observation](
    windows: Sequence[WalkForwardWindow],
    *,
    before_read: Callable[[WalkForwardWindow], None],
    evaluate: Callable[[WalkForwardWindow], Iterable[T]],
    previously_exposed: Callable[[Segment], bool],
) -> WalkForwardResult[T]:
    outcomes: list[WindowOutcome[T]] = []
    for window in windows:
        exposed = previously_exposed(window.test)  # avant la consignation de cette fenêtre
        before_read(window)  # exposition consignée avant toute lecture ; un refus remonte
        purged = purge(evaluate(window), window.test)
        outcomes.append(
            WindowOutcome(window=window, kept=purged.kept, purged=len(purged.purged), previously_exposed=exposed)
        )
    return WalkForwardResult(windows=tuple(outcomes))


def family_exposure_check(
    exposures: Sequence[DataExposure],
    *,
    experiment_id: UUID,
    family_experiment_ids: Iterable[UUID],
    instruments: Iterable[InstrumentRef],
    equivalences: EquivalenceIndex,
) -> Callable[[Segment], bool]:
    """Vrai pour un segment déjà exposé à une autre expérience de la famille, ou à un usage déclaré, sur un
    instrument commun : même ``source:symbole``, ou même sous-jacent déclaré. Rien n'est déduit des noms.

    Refus (``ValidationRuleError``), dès l'appel, donc avant toute consignation et toute lecture : une exposition
    antérieure de la famille ou déclarée, sur données réelles, dont un instrument n'a pas de sous-jacent déclaré. On ne
    saurait pas si elle porte sur le même marché, et l'absence de déclaration ne vaut jamais « pas exposé »."""
    family = set(family_experiment_ids) - {experiment_id}
    candidates = [exposure for exposure in exposures if exposure.role == "DECLARED" or exposure.experiment_id in family]
    unknown = sorted({item.key for exposure in candidates for item in undeclared_instruments(exposure, equivalences)})
    if unknown:
        raise ValidationRuleError("exposition antérieure sur un sous-jacent non déclaré : " + ", ".join(unknown))

    def keys(items: Iterable[InstrumentRef]) -> set[str]:
        return {key for item in items for key in (item.key, *equivalences.keys(item))}

    wanted = keys(instruments)
    relevant = [exposure for exposure in candidates if wanted & keys(exposure.instruments)]

    def check(segment: Segment) -> bool:
        return any(exposure.start < segment.end and segment.start < exposure.end for exposure in relevant)

    return check
