"""Normalisation des horodatages MT5 (REFERENCE §6) : quatre heures distinctes, jamais confondues.

- **Valeur brute** : l'entier que rend le paquet ``MetaTrader5`` (``time``, ``time_msc``), conservé tel quel pour audit.
- **Heure UTC** : la valeur brute interprétée selon la *convention* du compte. La documentation officielle du paquet
  Python indique que les heures des ticks et des barres (``copy_ticks_*``, ``copy_rates_*``) sont en UTC, sans
  décalage : c'est la convention par défaut (hypothèse H-CLK-01), et sous cette convention AUCUNE conversion n'est
  appliquée, pour éviter une double conversion. Les bornes des requêtes passent en entiers (secondes depuis l'époque),
  jamais en ``datetime`` naïf, que le paquet interpréterait dans le fuseau local du poste.
- **Heure de réception** : l'heure UTC du système (horloge injectée, synchronisée) à laquelle le connecteur a reçu la
  donnée. Elle sert de preuve, jamais d'heure de marché.
- **Horaires de séance** (``TradingSession``) : exprimés en heure murale du serveur, une autre grandeur. Leur
  conversion exige le fuseau du serveur, tiré d'une source qui le donne explicitement (gardien MQL5 :
  ``TimeTradeServer() - TimeGMT()``, hypothèse H-CLK-03), jamais d'une cotation.

Confirmer la convention sans rien déduire d'une cotation ancienne : une mesure n'est retenue que sur un tick VIVANT,
c'est-à-dire apparu entre deux relevés rapprochés (``LiveTickProbe``). Le tick est alors arrivé dans l'intervalle
[relevé précédent, relevé courant], ce qui borne l'écart entre sa valeur brute et UTC. Marché fermé, symbole inactif ou
tick inchangé : aucune mesure (jamais de décalage déduit d'une cotation simplement ancienne).

Une mesure qui contredit la convention configurée ne la change pas : elle bloque la normalisation (``ClockError``)
jusqu'à la décision du propriétaire, consignée dans ``docs/runbook/xm-facts.md``. Sous la convention ``SERVER_LOCAL``
(si l'expérience la démontrait), le décalage se lit au quart d'heure et un changement (heure d'été) n'est retenu
qu'après ``confirmations`` mesures concordantes ; il est daté et sert aux heures postérieures.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Final

from traderia.core.contracts.market import ServerClockSample

QUARTER_HOUR_SECONDS: Final = 900
DEFAULT_TOLERANCE_SECONDS: Final = 120.0
DEFAULT_MAX_WINDOW_SECONDS: Final = 5.0  # largeur maximale de l'intervalle d'arrivée d'un tick vivant
DEFAULT_MAX_LATENCY_SECONDS: Final = 2.0  # délai d'acheminement admis entre la création du tick et sa réception
MAX_ABS_OFFSET_SECONDS: Final = 14 * 3600


class ClockError(ValueError):
    """Normalisation impossible : décalage inconnu, convention contredite ou heure mal formée."""


class TimestampConvention(StrEnum):
    UTC = "UTC"  # documentation officielle du paquet Python : valeurs déjà en UTC, aucune conversion
    SERVER_LOCAL = "SERVER_LOCAL"  # heure murale du serveur codée comme une époque : décalage à retrancher


DOCUMENTED_CONVENTION: Final = TimestampConvention.UTC  # hypothèse H-CLK-01, à confirmer en démo


class ProbeStatus(StrEnum):
    CONSISTENT = "CONSISTENT"  # la mesure confirme la convention (et le décalage courant)
    CONTRADICTED = "CONTRADICTED"  # la mesure contredit la convention : normalisation bloquée
    INCONCLUSIVE = "INCONCLUSIVE"  # mesure trop imprécise ou incohérente : rien n'est retenu


def _require_utc(value: datetime, what: str) -> None:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ClockError(f"{what} : UTC à fuseau explicite")


@dataclass(frozen=True, slots=True)
class MarketTime:
    """Une heure de marché et ses preuves : valeur brute, UTC normalisée, réception, convention appliquée."""

    raw_msc: int
    utc: datetime
    convention: TimestampConvention
    received_at_utc: datetime | None = None


@dataclass(frozen=True, slots=True)
class LiveTickEvidence:
    """Tick apparu entre deux relevés : arrivé après ``not_before_utc`` et au plus tard à ``seen_at_utc``."""

    raw_msc: int
    not_before_utc: datetime
    seen_at_utc: datetime

    def __post_init__(self) -> None:
        _require_utc(self.not_before_utc, "relevé précédent")
        _require_utc(self.seen_at_utc, "relevé courant")
        if self.raw_msc <= 0 or self.seen_at_utc <= self.not_before_utc:
            raise ClockError("tick vivant : valeur brute positive et relevés dans l'ordre")


@dataclass(frozen=True, slots=True)
class OffsetMeasurement:
    """Écart (valeur brute - UTC) borné par l'intervalle d'arrivée du tick, en secondes."""

    evidence: LiveTickEvidence
    low_seconds: float
    high_seconds: float

    @property
    def mid_seconds(self) -> float:
        return (self.low_seconds + self.high_seconds) / 2


def measure_offset(
    evidence: LiveTickEvidence,
    *,
    max_window_seconds: float = DEFAULT_MAX_WINDOW_SECONDS,
    max_latency_seconds: float = DEFAULT_MAX_LATENCY_SECONDS,
) -> OffsetMeasurement | None:
    """Bornes de l'écart, ou ``None`` si l'intervalle d'arrivée est trop large pour conclure."""
    window = (evidence.seen_at_utc - evidence.not_before_utc).total_seconds()
    if window > max_window_seconds:
        return None
    raw = evidence.raw_msc / 1000
    # Créé au plus tard à la réception, au plus tôt « délai d'acheminement » avant le relevé précédent.
    low = raw - evidence.seen_at_utc.timestamp()
    high = raw - evidence.not_before_utc.timestamp() + max_latency_seconds
    return OffsetMeasurement(evidence=evidence, low_seconds=low, high_seconds=high)


class LiveTickProbe:
    """Relevés successifs du dernier tick d'un symbole : rend une preuve seulement quand un NOUVEAU tick apparaît.

    Le premier relevé, un tick inchangé (marché fermé, symbole inactif) ou une valeur brute qui recule ne rendent rien.
    """

    def __init__(self) -> None:
        self._last: tuple[int, datetime] | None = None

    def poll(self, raw_msc: int, polled_at_utc: datetime) -> LiveTickEvidence | None:
        _require_utc(polled_at_utc, "heure du relevé")
        previous, self._last = self._last, (raw_msc, polled_at_utc)
        if previous is None:
            return None
        previous_raw, previous_at = previous
        if raw_msc <= previous_raw or polled_at_utc <= previous_at:
            return None
        return LiveTickEvidence(raw_msc=raw_msc, not_before_utc=previous_at, seen_at_utc=polled_at_utc)


@dataclass(frozen=True, slots=True)
class OffsetChange:
    from_raw_seconds: int  # valeur brute (secondes) à partir de laquelle le décalage s'applique
    offset_seconds: int


@dataclass(frozen=True, slots=True)
class ProbeResult:
    status: ProbeStatus
    measured_offset_seconds: int | None  # écart arrondi au quart d'heure ; None si la mesure est incohérente
    residual_seconds: float
    changed: bool = False


class TimestampNormalizer:
    """Convertit les valeurs brutes d'un compte en UTC selon une convention CONFIGURÉE, jamais devinée."""

    def __init__(
        self,
        account_ref: str,
        convention: TimestampConvention = DOCUMENTED_CONVENTION,
        *,
        tolerance_seconds: float = DEFAULT_TOLERANCE_SECONDS,
        confirmations: int = 2,
    ) -> None:
        if confirmations < 1 or tolerance_seconds <= 0:
            raise ValueError("au moins une confirmation et une tolérance positive")
        self._account_ref = account_ref
        self._convention = convention
        self._tolerance = tolerance_seconds
        self._confirmations = confirmations
        self._history: list[OffsetChange] = []
        self._candidate: int | None = None
        self._candidate_count = 0
        self._candidate_since = 0
        self._contradiction: ProbeResult | None = None

    @property
    def convention(self) -> TimestampConvention:
        return self._convention

    @property
    def contradiction(self) -> ProbeResult | None:
        """Première mesure ayant contredit la convention ; la normalisation reste bloquée tant qu'elle existe."""
        return self._contradiction

    @property
    def history(self) -> tuple[OffsetChange, ...]:
        return tuple(self._history)

    # ----------------------------------------------------------------------------------------- conversion

    def _offset_at(self, raw_seconds: int) -> int:
        if self._contradiction is not None:
            raise ClockError("convention d'horodatage contredite par une mesure : décision du propriétaire attendue")
        if self._convention is TimestampConvention.UTC:
            return 0
        if not self._history:
            raise ClockError("décalage du serveur encore inconnu (convention SERVER_LOCAL)")
        offset = self._history[0].offset_seconds
        for change in self._history:
            if change.from_raw_seconds <= raw_seconds:
                offset = change.offset_seconds
        return offset

    def to_utc(self, raw_seconds: int) -> datetime:
        return _from_msc((raw_seconds - self._offset_at(raw_seconds)) * 1000)

    def to_utc_msc(self, raw_msc: int) -> datetime:
        return _from_msc(raw_msc - self._offset_at(raw_msc // 1000) * 1000)

    def to_raw(self, utc: datetime) -> int:
        """Borne de requête d'historique : UTC vers la valeur brute (secondes entières, jamais un ``datetime``)."""
        _require_utc(utc, "borne de requête")
        seconds = int(utc.timestamp())
        if self._contradiction is not None:
            raise ClockError("convention d'horodatage contredite par une mesure : décision du propriétaire attendue")
        if self._convention is TimestampConvention.UTC:
            return seconds
        if not self._history:
            raise ClockError("décalage du serveur encore inconnu (convention SERVER_LOCAL)")
        return seconds + self._history[-1].offset_seconds

    def stamp(self, raw_msc: int, received_at_utc: datetime | None = None) -> MarketTime:
        if received_at_utc is not None:
            _require_utc(received_at_utc, "heure de réception")
        return MarketTime(
            raw_msc=raw_msc,
            utc=self.to_utc_msc(raw_msc),
            convention=self._convention,
            received_at_utc=received_at_utc,
        )

    # ---------------------------------------------------------------------------------------- vérification

    def assess(self, measurement: OffsetMeasurement) -> ProbeResult:
        """Confronte une mesure sur tick vivant à la convention configurée."""
        offset = round(measurement.mid_seconds / QUARTER_HOUR_SECONDS) * QUARTER_HOUR_SECONDS
        low, high = measurement.low_seconds - offset, measurement.high_seconds - offset
        residual = 0.0 if low <= 0 <= high else min(abs(low), abs(high))
        if residual > self._tolerance or abs(offset) > MAX_ABS_OFFSET_SECONDS:
            return ProbeResult(ProbeStatus.INCONCLUSIVE, None, residual)
        if self._convention is TimestampConvention.UTC:
            if offset == 0:
                return ProbeResult(ProbeStatus.CONSISTENT, 0, residual)
            result = ProbeResult(ProbeStatus.CONTRADICTED, offset, residual)
            if self._contradiction is None:
                self._contradiction = result
            return result
        return self._track_server_offset(offset, residual, measurement.evidence.raw_msc // 1000)

    def _track_server_offset(self, offset: int, residual: float, raw_s: int) -> ProbeResult:
        current = self._history[-1].offset_seconds if self._history else None
        if current is None:
            self._history.append(OffsetChange(from_raw_seconds=raw_s, offset_seconds=offset))
            return ProbeResult(ProbeStatus.CONSISTENT, offset, residual, changed=True)
        if offset == current:
            self._candidate, self._candidate_count = None, 0
            return ProbeResult(ProbeStatus.CONSISTENT, offset, residual)
        if offset != self._candidate:
            self._candidate, self._candidate_count, self._candidate_since = offset, 0, raw_s
        self._candidate_count += 1
        if self._candidate_count < self._confirmations:
            return ProbeResult(ProbeStatus.INCONCLUSIVE, offset, residual)
        self._history.append(OffsetChange(from_raw_seconds=self._candidate_since, offset_seconds=offset))
        self._candidate, self._candidate_count = None, 0
        return ProbeResult(ProbeStatus.CONSISTENT, offset, residual, changed=True)

    def sample(self, measurement: OffsetMeasurement, result: ProbeResult) -> ServerClockSample:
        """Échantillon à enregistrer : l'écart MESURÉ sur un tick vivant (jamais un écart déduit)."""
        if result.measured_offset_seconds is None:
            raise ClockError("mesure incohérente : aucun échantillon")
        return ServerClockSample(
            account_ref=self._account_ref,
            measured_at_utc=measurement.evidence.seen_at_utc,
            server_time_raw=measurement.evidence.raw_msc // 1000,
            offset_seconds=result.measured_offset_seconds,
        )


def _from_msc(raw_msc: int) -> datetime:
    """Millisecondes depuis l'époque vers UTC, en arithmétique entière (aucun arrondi flottant)."""
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=raw_msc)
