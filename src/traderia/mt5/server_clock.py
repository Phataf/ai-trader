"""Synchronisation des horodatages : décalage entre l'heure du serveur MT5 et UTC (REFERENCE §6).

MT5 donne les heures « du serveur » comme si c'était UTC. Le décalage se mesure en comparant l'heure d'un tick FRAIS à
l'heure UTC de réception (horloge injectée), arrondie au quart d'heure. Une mesure dont le résidu dépasse la tolérance
est rejetée (tick ancien : marché fermé, symbole peu actif). Un changement de décalage (heure d'été) n'est retenu
qu'après ``confirmations`` mesures concordantes ; il est daté et sert à convertir les heures postérieures.

Hypothèses (``docs/runbook/xm-facts.md``) : H-CLK-01 décalage du serveur XM en quarts d'heure ; H-CLK-02 les heures
antérieures à la première mesure se convertissent avec le premier décalage mesuré, en attendant le calendrier d'heure
d'été confirmé en démo.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

from traderia.core.contracts.market import ServerClockSample

QUARTER_HOUR_SECONDS: Final = 900
DEFAULT_TOLERANCE_SECONDS: Final = 120.0
MAX_ABS_OFFSET_SECONDS: Final = 14 * 3600


class ClockError(ValueError):
    """Décalage inconnu ou mesure incohérente."""


@dataclass(frozen=True, slots=True)
class OffsetChange:
    from_server_time: int  # heure du serveur, en secondes, à partir de laquelle le décalage s'applique
    offset_seconds: int


@dataclass(frozen=True, slots=True)
class ClockObservation:
    accepted: bool
    offset_seconds: int | None
    residual_seconds: float
    changed: bool = False


class ServerClock:
    """Décalage courant et historique des changements observés pour un compte."""

    def __init__(
        self,
        account_ref: str,
        *,
        tolerance_seconds: float = DEFAULT_TOLERANCE_SECONDS,
        confirmations: int = 2,
    ) -> None:
        if confirmations < 1 or tolerance_seconds <= 0:
            raise ValueError("au moins une confirmation et une tolérance positive")
        self._account_ref = account_ref
        self._tolerance = tolerance_seconds
        self._confirmations = confirmations
        self._history: list[OffsetChange] = []
        self._candidate: int | None = None
        self._candidate_count = 0
        self._candidate_since = 0

    @property
    def offset_seconds(self) -> int | None:
        return self._history[-1].offset_seconds if self._history else None

    @property
    def history(self) -> tuple[OffsetChange, ...]:
        return tuple(self._history)

    def observe(self, server_time_msc: int, received_at_utc: datetime) -> ClockObservation:
        """Mesure à partir d'un tick reçu à ``received_at_utc`` (UTC à fuseau explicite)."""
        if received_at_utc.tzinfo is None or received_at_utc.utcoffset() != timedelta(0):
            raise ClockError("heure de réception : UTC à fuseau explicite")
        raw = server_time_msc / 1000 - received_at_utc.timestamp()
        offset = round(raw / QUARTER_HOUR_SECONDS) * QUARTER_HOUR_SECONDS
        residual = raw - offset
        if abs(residual) > self._tolerance or abs(offset) > MAX_ABS_OFFSET_SECONDS:
            return ClockObservation(accepted=False, offset_seconds=None, residual_seconds=residual)
        server_s = server_time_msc // 1000
        current = self.offset_seconds
        if current is None:
            self._history.append(OffsetChange(from_server_time=server_s, offset_seconds=offset))
            return ClockObservation(accepted=True, offset_seconds=offset, residual_seconds=residual, changed=True)
        if offset == current:
            self._candidate, self._candidate_count = None, 0
            return ClockObservation(accepted=True, offset_seconds=offset, residual_seconds=residual)
        if offset != self._candidate:
            self._candidate, self._candidate_count, self._candidate_since = offset, 0, server_s
        self._candidate_count += 1
        if self._candidate_count < self._confirmations:
            return ClockObservation(accepted=True, offset_seconds=current, residual_seconds=residual)
        self._history.append(OffsetChange(from_server_time=self._candidate_since, offset_seconds=offset))
        self._candidate, self._candidate_count = None, 0
        return ClockObservation(accepted=True, offset_seconds=offset, residual_seconds=residual, changed=True)

    def offset_at(self, server_time: int) -> int:
        if not self._history:
            raise ClockError("décalage du serveur encore inconnu")
        offset = self._history[0].offset_seconds
        for change in self._history:
            if change.from_server_time <= server_time:
                offset = change.offset_seconds
        return offset

    def to_utc(self, server_time: int) -> datetime:
        """Heure du serveur brute (secondes) en UTC."""
        return datetime.fromtimestamp(server_time - self.offset_at(server_time), tz=UTC)

    def to_utc_msc(self, server_time_msc: int) -> datetime:
        offset = self.offset_at(server_time_msc // 1000)
        return datetime.fromtimestamp(server_time_msc / 1000 - offset, tz=UTC)

    def to_server(self, utc: datetime) -> int:
        """UTC vers l'heure du serveur (secondes), avec le décalage courant (bornes des requêtes d'historique)."""
        current = self.offset_seconds
        if current is None:
            raise ClockError("décalage du serveur encore inconnu")
        return int(utc.timestamp()) + current

    def sample(self, server_time_msc: int, received_at_utc: datetime) -> ServerClockSample:
        """Échantillon à enregistrer (contrat sans provenance de marché) pour la dernière mesure acceptée."""
        current = self.offset_seconds
        if current is None:
            raise ClockError("décalage du serveur encore inconnu")
        return ServerClockSample(
            account_ref=self._account_ref,
            measured_at_utc=received_at_utc,
            server_time_raw=server_time_msc // 1000,
            offset_seconds=current,
        )
