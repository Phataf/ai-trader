"""Alerte sur le mode du compte à l'émission d'une sortie (jalon 1.7.3, partie sorties, lot S3 ; option U).

Le suivi d'une sortie par ticket, une seule par position, suppose la couverture (``RETAIL_HEDGING``), seul mode admis
(``ALLOWED_MARGIN_MODES``). Un autre mode, ou un mode illisible, ne retient jamais une sortie protectrice : la sortie
part, et cette fonction rend l'alerte à transmettre au propriétaire.

**Limites.** L'appel, une fois par compte et par changement de mode, et le relais de l'alerte se branchent avec
l'émission des sorties, après les fusions en cours.
"""

from __future__ import annotations

from dataclasses import dataclass

from traderia.core.contracts.account import ALLOWED_MARGIN_MODES
from traderia.core.contracts.enums import MarginMode


@dataclass(frozen=True, slots=True, kw_only=True)
class ExitModeAlert:
    """Information pour le propriétaire ; rien ici ne retient une sortie."""

    account_ref: str
    margin_mode: MarginMode | None  # None : mode illisible
    why: str


def exit_mode_alert(account_ref: str, margin_mode: MarginMode | None) -> ExitModeAlert | None:
    """``None`` en couverture ; une alerte pour tout autre mode, lu ou non."""
    if margin_mode in ALLOWED_MARGIN_MODES:
        return None
    if margin_mode is None:
        why = "mode de marge illisible : sortie émise, suivi par ticket non garanti"
    else:
        why = f"mode de marge {margin_mode.value} : sortie émise, suivi par ticket non garanti"
    return ExitModeAlert(account_ref=account_ref, margin_mode=margin_mode, why=why)
