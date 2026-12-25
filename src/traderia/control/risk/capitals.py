"""Le plus petit des trois capitaux (ADR 0021 et 0050) : registre, équité du compte, règle du mandat. Calcul pur.

Le registre peut ignorer une perte que le compte a déjà subie. L'équité lue sur le compte, moins la réserve du
registre, plafonne donc le capital de trading, puis le capital de dimensionnement. Ce minimum ne peut que **réduire** la
taille : il ne remet aucune perte à zéro et ne touche pas au budget de perte, tenu par le registre.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from traderia.control.risk.sizing import ZERO, SizingRefusal, sizing_capital
from traderia.core.contracts import MandateLedgerState, SizingRules

RULE_ACCOUNT_EQUITY: Final = "risk.sizing.account_equity"


@dataclass(frozen=True, slots=True, kw_only=True)
class PrudentCapitals:
    """``trading`` sert à la marge permise et au plancher ; ``sizing`` à la taille et au risque ouvert."""

    trading: Decimal
    sizing: Decimal


def prudent_capitals(
    *, account_equity: Decimal | None, ledger: MandateLedgerState, rules: SizingRules
) -> PrudentCapitals | SizingRefusal:
    """``account_equity`` vient de la lecture du compte, déjà jugée fraîche ; ``None`` : inconnue, donc refus."""
    if account_equity is None or not account_equity.is_finite() or account_equity <= ZERO:
        return SizingRefusal(RULE_ACCOUNT_EQUITY, "équité du compte absente, nulle ou négative")
    trading = max(ZERO, min(ledger.trading_capital, account_equity - ledger.reserve))
    by_mandate = sizing_capital(trading_capital=trading, capital_reference=ledger.capital_reference, rules=rules)
    return PrudentCapitals(trading=trading, sizing=max(ZERO, min(ledger.sizing_capital, by_mandate)))
