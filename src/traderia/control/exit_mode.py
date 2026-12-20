"""Alerte sur le mode du compte à l'émission d'une sortie (jalon 1.7.3, partie sorties, lot S3 ; option U).

Le suivi d'une sortie par ticket, une seule par position, suppose la couverture (``RETAIL_HEDGING``), seul mode admis
(``ALLOWED_MARGIN_MODES``). Sur un autre mode, ou un mode illisible, la passerelle refuse la session entière
(``MARGIN_MODE_NOT_ALLOWED``) : aucun ordre ne part, ni entrée ni sortie, car en compensation un ordre opposé au-delà
du reliquat peut retourner la position. Seul le stop serveur limite alors la perte, sans la garantir ; le gardien
n'est ni chargé ni qualifié : il ne protège rien. Cette fonction rend l'alerte à transmettre au propriétaire
(aujourd'hui un journal d'erreur, relayée au branchement).

**Limites.** L'appel, une fois par compte et par changement de mode, et le relais de l'alerte se branchent avec
l'émission des sorties, après les fusions en cours.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from traderia.core.contracts.account import ALLOWED_MARGIN_MODES
from traderia.core.contracts.enums import MarginMode

_PROTECTION: Final = (
    "aucune sortie émise par le système, session refusée ; seul le stop serveur limite la perte, sans la garantir ; "
    "le gardien n'est ni chargé ni qualifié : il ne protège rien"
)


@dataclass(frozen=True, slots=True, kw_only=True)
class ExitModeAlert:
    """Information pour le propriétaire ; elle ne change rien à ce qui part."""

    account_ref: str
    margin_mode: MarginMode | None  # None : mode illisible
    why: str


def exit_mode_alert(account_ref: str, margin_mode: MarginMode | None) -> ExitModeAlert | None:
    """``None`` en couverture ; une alerte pour tout autre mode, lu ou non."""
    if margin_mode in ALLOWED_MARGIN_MODES:
        return None
    read = "illisible" if margin_mode is None else margin_mode.value
    return ExitModeAlert(account_ref=account_ref, margin_mode=margin_mode, why=f"mode de marge {read} : {_PROTECTION}")
