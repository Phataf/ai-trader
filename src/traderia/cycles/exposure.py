"""Risque restant : la perte si tous les stops étaient touchés, coûts compris (ADR 0025).

La perte se mesure depuis le prix d'entrée, avec la formule de la taille (``control/risk/sizing``), réécrite ici parce
que les cycles n'importent pas le contrôle ; un test garantit qu'elles restent identiques. Quand une position est déjà
en perte, cette perte compte aussi dans le budget consommé : le total est alors prudent, jamais trop bas.

L'appelant donne les positions et les ordres en attente du compte : un ordre en attente peut s'exécuter à tout moment.
Une seule inconnue refuse l'ensemble. Un stop déjà passé du bon côté vaut zéro, et ne libère rien pour les autres.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Final

from traderia.core.contracts import PositionState, Side, SymbolSpec

ZERO: Final = Decimal("0")


class ExposureCode(StrEnum):
    NO_STOP = "NO_STOP"
    NO_TERMS = "NO_TERMS"  # caractéristiques absentes, d'un autre symbole ou d'un autre compte
    NO_TICK_VALUE = "NO_TICK_VALUE"
    NO_COST = "NO_COST"


class ExposureUnknownError(ValueError):
    """Risque incalculable : aucun montant n'est rendu (le Risk Engine refuse alors)."""

    def __init__(self, code: ExposureCode, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class Exposure:
    """Position ouverte, ou ordre en attente à son prix."""

    symbol: str
    side: Side
    volume_lots: Decimal
    entry: Decimal
    stop: Decimal | None
    swap: Decimal = ZERO  # swap couru ; un swap dû s'ajoute à la perte

    @classmethod
    def of(cls, position: PositionState) -> Exposure:
        return cls(
            symbol=position.symbol,
            side=position.side,
            volume_lots=position.volume_lots,
            entry=position.open_price,
            stop=position.stop_loss,
            swap=position.swap,
        )


def _loss_at_stop(item: Exposure, spec: SymbolSpec | None, cost: Decimal | None, account_ref: str) -> Decimal:
    if item.stop is None:
        raise ExposureUnknownError(ExposureCode.NO_STOP, "exposition sans stop : perte non bornée")
    if spec is None or (spec.symbol, spec.account_ref) != (item.symbol, account_ref):
        raise ExposureUnknownError(ExposureCode.NO_TERMS, "caractéristiques du symbole absentes ou étrangères")
    if spec.tick_value <= ZERO:
        raise ExposureUnknownError(ExposureCode.NO_TICK_VALUE, "valeur du tick nulle")
    if cost is None or cost < ZERO:
        raise ExposureUnknownError(ExposureCode.NO_COST, "coût par lot inconnu")
    distance = item.entry - item.stop if item.side is Side.BUY else item.stop - item.entry
    loss = item.volume_lots * (distance / spec.tick_size * spec.tick_value + cost) - min(item.swap, ZERO)
    return max(loss, ZERO)


def open_risk(
    exposures: Iterable[Exposure],
    *,
    account_ref: str,
    specs: Mapping[str, SymbolSpec],
    costs: Mapping[str, Decimal],  # coût estimé par lot et par symbole ; zéro se déclare, il ne se suppose pas
) -> Decimal:
    return sum((_loss_at_stop(e, specs.get(e.symbol), costs.get(e.symbol), account_ref) for e in exposures), ZERO)
