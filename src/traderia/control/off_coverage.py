"""Compte hors couverture : session refusée et alerte au propriétaire (option (a), décision provisoire du propriétaire).

Le suivi d'une position par ticket suppose la couverture (``RETAIL_HEDGING``, ``ALLOWED_MARGIN_MODES``). Hors
couverture (compensation, bourse) ou si le mode est illisible, la session entière est refusée : aucun ordre ne part,
ni entrée ni sortie. Seul le stop serveur limite alors la perte, sans la garantir ; le gardien n'est ni chargé ni
qualifié : il ne protège rien.

Le contrôle se fait à la **première** lecture du compte, puis à chaque relecture : un changement de mode en cours de
session la ferme aussitôt. Une alerte ouvre l'épisode, une répétition part toutes les ``REPEAT_MINUTES`` tant qu'il
dure, une alerte de fin le clôt dès qu'une session en couverture est de nouveau vérifiée. L'alerte ne porte que la
référence interne du compte et des nombres : ni numéro de compte, ni serveur, ni solde, ni équité.

Fonction pure : l'épisode est rendu à l'appelant, qui le garde. Une horloge qui recule ne déclenche aucune
répétition. **Limites.** Le branchement à la connexion et le relais de l'alerte (Telegram, courriel) viennent plus
tard ; d'ici là, l'appelant la journalise.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final

from traderia.core.contracts.account import ALLOWED_MARGIN_MODES
from traderia.core.contracts.enums import MarginMode

REPEAT_MINUTES: Final = 30
OFF_COVERAGE_TEXT: Final = (
    "session refusée, aucun ordre, ni entrée ni sortie ; seul le stop serveur limite la perte, sans la garantir ; "
    "le gardien n'est ni chargé ni qualifié : il ne protège rien"
)
_ENDED_TEXT: Final = "session en couverture de nouveau vérifiée"


class OffCoverageKind(StrEnum):
    STARTED = "STARTED"
    REPEATED = "REPEATED"
    ENDED = "ENDED"


@dataclass(frozen=True, slots=True, kw_only=True)
class OffCoverageAlert:
    """Alerte pour le propriétaire ; ``margin_mode`` vaut ``None`` quand le mode est illisible."""

    account_ref: str
    kind: OffCoverageKind
    margin_mode: MarginMode | None
    at: datetime
    open_positions: int
    exits_due: int
    text: str


@dataclass(frozen=True, slots=True, kw_only=True)
class CoverageEpisodeState:
    account_ref: str
    started_at: datetime
    last_alert_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class CoverageStep:
    session_allowed: bool
    alert: OffCoverageAlert | None
    episode: CoverageEpisodeState | None


def coverage_step(
    account_ref: str,
    margin_mode: MarginMode | None,
    *,
    at: datetime,
    episode: CoverageEpisodeState | None,
    open_positions: int,
    exits_due: int,
) -> CoverageStep:
    """Décision pour une lecture du compte : session admise ou non, alerte éventuelle, épisode à garder."""
    if episode is not None and episode.account_ref != account_ref:
        raise ValueError("épisode hors couverture d'un autre compte")
    if open_positions < 0 or exits_due < 0:
        raise ValueError("nombre de positions ou de sorties dues négatif")

    def alert(kind: OffCoverageKind, mode: MarginMode | None, text: str) -> OffCoverageAlert:
        return OffCoverageAlert(
            account_ref=account_ref,
            kind=kind,
            margin_mode=mode,
            at=at,
            open_positions=open_positions,
            exits_due=exits_due,
            text=text,
        )

    if margin_mode in ALLOWED_MARGIN_MODES:
        if episode is None:
            return CoverageStep(session_allowed=True, alert=None, episode=None)
        return CoverageStep(
            session_allowed=True, alert=alert(OffCoverageKind.ENDED, margin_mode, _ENDED_TEXT), episode=None
        )
    read = None if margin_mode in (None, MarginMode.UNKNOWN) else margin_mode
    text = f"mode de marge {'illisible' if read is None else read.value} : {OFF_COVERAGE_TEXT}"
    if episode is None:
        started = CoverageEpisodeState(account_ref=account_ref, started_at=at, last_alert_at=at)
        return CoverageStep(session_allowed=False, alert=alert(OffCoverageKind.STARTED, read, text), episode=started)
    if at - episode.last_alert_at < timedelta(minutes=REPEAT_MINUTES):
        return CoverageStep(session_allowed=False, alert=None, episode=episode)
    renewed = CoverageEpisodeState(account_ref=account_ref, started_at=episode.started_at, last_alert_at=at)
    return CoverageStep(session_allowed=False, alert=alert(OffCoverageKind.REPEATED, read, text), episode=renewed)
