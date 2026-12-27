"""Ce que vaut la dernière lecture du fichier des alertes, et quand le dire (ADR 0058, question 7).

Rien ne se lit ici, et aucun fil n'y tourne : ``runtime.xm_alerts`` lit le fichier et donne les faits.

- **Une lecture ne compte plus ``READING_LIMIT_SECONDS`` après son début.** Fil bloqué ou mort : les entrées se ferment
  d'elles-mêmes.
- **Le jugement se refait à chaque appel**, avec l'heure de cet appel : ``traderia.control.alerts_gate`` compte les deux
  minutes et les treize heures.
- **Le fichier est sur un disque fixe du poste** (``require_fixed_drive``). Un partage réseau, même sous une lettre de
  lecteur, refuse le démarrage : une lecture pourrait ne jamais finir.

**Ce qui se dit au propriétaire.** Des entrées fermées un instant s'écrivent sans alerte. Deux lignes sont critiques et
se répètent toutes les cinq minutes : ``xm_alerts.reader_dead``, sans fin puisque le fil ne se relance pas ; et
``xm_alerts.still_closed`` après ``STILL_CLOSED_SECONDS``, dont ``xm_alerts.proven`` dit la fin. Fil mort, la première
suffit.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePath
from typing import Final

from traderia.control.alerts_gate import AlertsAbsent, AlertsFacts, AlertsMemory, AlertsReason, alerts_step
from traderia.control_service.repeated_alerts import RepeatedAlerts
from traderia.core.contracts.enums import DataOrigin
from traderia.observability.logging import get_logger

READING_PERIOD_SECONDS: Final = 1.0  # entre deux lectures
READING_LIMIT_SECONDS: Final = 5.0
STILL_CLOSED_SECONDS: Final = 600.0
WINDOWS_FIXED_DRIVE: Final = 3  # ``DRIVE_FIXED``, réponse de Windows pour un disque fixe : un code, pas un seuil

_log = get_logger(__name__)


class AlertsPathError(Exception):
    """Le fichier n'est pas sur un disque fixe du poste : le service ne démarre pas."""


def require_fixed_drive(path: PurePath, kind: Callable[[str], int]) -> None:
    """N'accède pas au fichier. ``kind`` : le genre d'un lecteur ; jamais demandé pour un nom de partage."""
    if not path.is_absolute():
        raise AlertsPathError("fichier des alertes : chemin complet attendu")
    if path.anchor.startswith(("\\\\", "//")) or kind(path.anchor) != WINDOWS_FIXED_DRIVE:
        raise AlertsPathError("fichier des alertes : il doit être sur un disque fixe du poste")


@dataclass(frozen=True, slots=True)
class Reading:
    """Une lecture finie. L'heure est celle de son début : le contenu peut dater de là."""

    begun: float
    found: AlertsFacts | AlertsAbsent


@dataclass(frozen=True, slots=True, kw_only=True)
class ReaderThread:
    """Où en est le fil de lecture. ``error_type`` : le type de l'erreur qui l'a fini, jamais son texte."""

    started: bool
    alive: bool
    stopping: bool  # l'arrêt du service est demandé
    error_type: str | None

    @property
    def dead(self) -> bool:
        return self.started and not (self.alive or self.stopping)


class AlertsWatch:
    """Un seul fil, celui de la boucle. ``monotonic`` : une horloge sans recul."""

    def __init__(self, *, account_ref: str, data_origin: DataOrigin, monotonic: Callable[[], float]) -> None:
        self._ref = account_ref
        self._origin = data_origin
        self._alerts = RepeatedAlerts(monotonic)
        self._memory = AlertsMemory()
        self._told: tuple[AlertsReason, ...] | None = None
        self._closed_since: float | None = None

    def judged(self, last: Reading | None, *, now: datetime, monotonic: float, reader: ReaderThread) -> tuple[str, ...]:
        """Ce qui ferme les entrées, vide si rien. ``last`` : la dernière lecture finie. ``now`` et ``monotonic`` se
        lisent **ensemble** : leur écart dit si l'heure du poste a reculé."""
        step = alerts_step(
            _still_counts(last, monotonic),
            self._memory,
            account_ref=self._ref,
            data_origin=self._origin,
            now=now,
            monotonic=monotonic,
        )
        self._memory = step.memory
        if reader.dead and self._alerts.due("dead"):  # attendre ne le relancera pas
            _log.critical("xm_alerts.reader_dead", account_ref=self._ref, error_type=reader.error_type)
        self._tell(step.reasons)
        if not reader.dead:
            self._tell_closed(step.reasons, monotonic)
        return tuple(reason.value for reason in step.reasons)

    def _tell(self, reasons: tuple[AlertsReason, ...]) -> None:
        """Chaque changement une seule fois."""
        if reasons == self._told:
            return
        self._told = reasons
        if reasons:
            _log.warning("xm_alerts.entries_closed", account_ref=self._ref, reasons=[one.value for one in reasons])
        else:
            _log.info("xm_alerts.proven", account_ref=self._ref)

    def _tell_closed(self, reasons: tuple[AlertsReason, ...], monotonic: float) -> None:
        if not reasons:
            self._closed_since = None
            self._alerts.over("closed")
            return
        if self._closed_since is None:
            self._closed_since = monotonic
        closed = monotonic - self._closed_since
        if closed >= STILL_CLOSED_SECONDS and self._alerts.due("closed"):
            named = [one.value for one in reasons]
            _log.critical("xm_alerts.still_closed", account_ref=self._ref, closed_seconds=int(closed), reasons=named)


def _still_counts(last: Reading | None, monotonic: float) -> AlertsFacts | AlertsAbsent:
    if last is None or monotonic - last.begun >= READING_LIMIT_SECONDS:
        return AlertsAbsent.UNREADABLE
    return last.found


__all__ = [
    "READING_LIMIT_SECONDS",
    "READING_PERIOD_SECONDS",
    "STILL_CLOSED_SECONDS",
    "WINDOWS_FIXED_DRIVE",
    "AlertsPathError",
    "AlertsWatch",
    "ReaderThread",
    "Reading",
    "require_fixed_drive",
]
