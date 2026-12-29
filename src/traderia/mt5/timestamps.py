"""Normalisation des horodatages MT5 (REFERENCE §6) : quatre heures distinctes, jamais confondues.

- **Valeur brute** : l'entier que rend le paquet ``MetaTrader5`` (``time``, ``time_msc``), conservé tel quel pour audit.
- **Heure UTC** : la valeur brute interprétée selon la *convention* du compte. La documentation officielle du paquet
  Python indique que les heures des ticks et des barres (``copy_ticks_*``, ``copy_rates_*``) sont en UTC, sans
  décalage (hypothèse H-CLK-01, démentie pour un compte XM) ; sous cette convention AUCUNE conversion n'est
  appliquée, pour éviter une double conversion. Elle est réservée à la simulation (``require_source``) : l'heure de tout
  autre compte se mesure, même si son serveur est en UTC. Les bornes des requêtes passent en entiers (secondes depuis
  l'époque), jamais en ``datetime`` naïf, que le paquet interpréterait dans le fuseau local du poste.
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
jusqu'à la décision du propriétaire, consignée dans ``docs/runbook/xm-facts.md``.

**Convention ``SERVER_LOCAL``** : l'écart se lit au quart d'heure et ne vaut que sur une *période confirmée*.

- Deux mesures concordantes qui se suivent, sur deux ticks distincts, à 60 s au moins et 15 min au plus l'une de
  l'autre, ouvrent une période. Elle va de la première des deux à la dernière mesure concordante, plus une marge de
  15 min. Une mesure seule n'ouvre rien ; après la fin d'une période, il faut de nouveau deux mesures.
- Hors d'une période, rien n'est converti : ni une valeur brute, ni une borne de requête (``ClockError``). Une fenêtre
  d'historique doit tenir dans une seule période, hors des heures ambiguës ; ``readable`` donne les morceaux lisibles.
- Une mesure discordante met l'écart en *doute*. Le changement a pu avoir lieu dès la dernière mesure concordante : la
  période s'arrête là et ne retrouve jamais sa marge. Le doute ne s'éteint pas seul ; deux mesures concordantes le
  lèvent, de l'ancien écart ou d'un nouveau. Les heures du doute restent non converties.
- Quand l'écart baisse, l'heure du serveur se répète. Une valeur brute que deux écarts expliquent, dans une période ou
  dans le trou qui les sépare, est refusée : sur la durée de la baisse mesurée, de chaque côté.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from itertools import pairwise
from typing import Final

from traderia.core.contracts.enums import DataOrigin
from traderia.core.contracts.market import ServerClockSample
from traderia.core.provenance import OriginSource

QUARTER_HOUR_SECONDS: Final = 900
DEFAULT_TOLERANCE_SECONDS: Final = 120.0
DEFAULT_MAX_WINDOW_SECONDS: Final = 5.0  # largeur maximale de l'intervalle d'arrivée d'un tick vivant
DEFAULT_MAX_LATENCY_SECONDS: Final = 2.0  # délai d'acheminement admis entre la création du tick et sa réception
MAX_ABS_OFFSET_SECONDS: Final = 14 * 3600
MIN_CONFIRMATIONS: Final = 2  # décision du propriétaire : jamais un écart sur une seule mesure
MIN_SPACING: Final = timedelta(seconds=60)  # entre deux mesures concordantes, à l'heure du poste
PERIOD_MARGIN: Final = timedelta(minutes=15)  # aucun changement d'heure du serveur supposé si tôt après une mesure
_FAR: Final = 1 << 62  # secondes : au-delà de tout instant, pour un trou sans début ou sans fin


class ClockError(ValueError):
    """Normalisation impossible : décalage inconnu, convention contredite ou heure mal formée."""


class TimestampConvention(StrEnum):
    UTC = "UTC"  # documentation officielle du paquet Python : valeurs déjà en UTC, aucune conversion
    SERVER_LOCAL = "SERVER_LOCAL"  # heure murale du serveur codée comme une époque : décalage à retrancher


DOCUMENTED_CONVENTION: Final = TimestampConvention.UTC  # hypothèse H-CLK-01 ; jamais appliquée d'office


class ProbeStatus(StrEnum):
    CONSISTENT = "CONSISTENT"  # la mesure confirme la convention (et le décalage courant)
    CONTRADICTED = "CONTRADICTED"  # la mesure contredit la convention : normalisation bloquée
    INCONCLUSIVE = "INCONCLUSIVE"  # mesure imprécise, incohérente ou pas encore confirmée : rien n'est retenu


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
    measured_offset_seconds: int | None  # écart OBSERVÉ, au quart d'heure ; il ne vaut que si CONSISTENT
    residual_seconds: float
    changed: bool = False


@dataclass(frozen=True, slots=True)
class _Period:
    """Écart confirmé entre deux instants UTC, en secondes : première et dernière mesures concordantes."""

    offset: int
    first: int
    last: int
    margin: int = int(PERIOD_MARGIN.total_seconds())  # zéro dès qu'une mesure discordante suit la dernière

    def covers(self, instant: int) -> bool:
        return self.first <= instant <= self.last + self.margin


@dataclass(frozen=True, slots=True)
class _Candidate:
    """Mesures concordantes qui se suivent et n'ont encore rien confirmé."""

    offset: int
    first: int  # instant UTC de la première, en secondes
    raw_msc: int  # tick de la dernière
    seen_at_utc: datetime  # réception de la dernière
    count: int = 1


class TimestampNormalizer:
    """Convertit les valeurs brutes d'un compte en UTC selon une convention DÉCLARÉE pour lui, jamais devinée : elle n'a
    pas de valeur par défaut, pour qu'un compte non déclaré ne soit pas lu comme s'il était en UTC."""

    def __init__(
        self,
        account_ref: str,
        convention: TimestampConvention,
        *,
        tolerance_seconds: float = DEFAULT_TOLERANCE_SECONDS,
        confirmations: int = MIN_CONFIRMATIONS,
    ) -> None:
        if confirmations < MIN_CONFIRMATIONS or tolerance_seconds <= 0:
            raise ValueError("au moins deux mesures de confirmation et une tolérance positive")
        self._account_ref = account_ref
        self._convention = convention
        self._tolerance = tolerance_seconds
        self._confirmations = confirmations
        self._periods: list[_Period] = []
        self._candidate: _Candidate | None = None
        self._rivals: set[int] = set()  # écarts discordants mesurés depuis la dernière mesure concordante : le doute
        self._contradiction: ProbeResult | None = None

    @property
    def account_ref(self) -> str:
        return self._account_ref

    @property
    def convention(self) -> TimestampConvention:
        return self._convention

    @property
    def contradiction(self) -> ProbeResult | None:
        """Première mesure ayant contredit la convention ; la normalisation reste bloquée tant qu'elle existe."""
        return self._contradiction

    @property
    def history(self) -> tuple[OffsetChange, ...]:
        """Une entrée par période confirmée, dans l'ordre des mesures ; deux périodes peuvent avoir le même écart."""
        return tuple(OffsetChange(from_raw_seconds=p.first + p.offset, offset_seconds=p.offset) for p in self._periods)

    def possible_offsets(self) -> frozenset[int]:
        """Les écarts que l'heure du serveur peut avoir en ce moment, en secondes : celui de la dernière période
        confirmée et ceux, discordants, mesurés depuis. Vide : aucun n'est connu, ou la convention est contredite. Un
        marché fermé ne mesure plus rien et n'efface rien : la marge pour un changement d'heure est à l'appelant."""
        if self._contradiction is not None:
            return frozenset()
        if self._convention is TimestampConvention.UTC:
            return frozenset({0})
        if not self._periods:
            return frozenset()
        return frozenset({self._periods[-1].offset} | self._rivals)

    # ----------------------------------------------------------------------------------------- conversion

    def require_source(self, source: OriginSource) -> None:
        """Refuse la convention UTC à toute source qui ne se déclare pas ``SIMULATED``, même après une mesure et même si
        sa provenance est inconnue. Un serveur vraiment en UTC se déclare ``SERVER_LOCAL`` : deux mesures lui donnent
        un écart nul. À appeler avant toute conversion d'une valeur de ``source``. La provenance n'est lue que sous
        UTC ; une source pas encore vérifiée lève alors sa propre erreur."""
        if self._convention is TimestampConvention.UTC and source.data_origin is not DataOrigin.SIMULATED:
            raise ClockError("convention UTC réservée à la simulation : l'heure de ce compte se mesure")

    def _require_no_contradiction(self) -> None:
        if self._contradiction is not None:
            raise ClockError("convention d'horodatage contredite par une mesure : décision du propriétaire attendue")

    def _offset_at(self, raw_seconds: int) -> int:
        self._require_no_contradiction()
        if self._convention is TimestampConvention.UTC:
            return 0
        offset = _only({p.offset for p in self._periods if p.covers(raw_seconds - p.offset)})
        if self._possible_in_a_hole(raw_seconds, but=offset):
            raise ClockError("valeur brute ambiguë : le trou qui suit ou précède la période l'explique aussi")
        return offset

    def _possible_in_a_hole(self, raw_seconds: int, *, but: int) -> bool:
        """Vrai si une donnée hors des périodes, à un autre écart que ``but``, porterait la même valeur brute."""
        return any(
            start < raw_seconds - offset < end for start, end, offsets in self._holes() for offset in offsets - {but}
        )

    def _holes(self) -> list[tuple[int, int, set[int]]]:
        """Avant la première période, entre deux, après la dernière : instants exclus et écarts qui y sont possibles,
        ceux des périodes voisines et, pendant un doute, les écarts discordants déjà mesurés."""
        first, last = self._periods[0], self._periods[-1]
        return [
            (-_FAR, first.first, {first.offset}),
            *((before.last, after.first, {before.offset, after.offset}) for before, after in pairwise(self._periods)),
            (last.last, _FAR, {last.offset} | self._rivals),
        ]

    def to_utc(self, raw_seconds: int) -> datetime:
        return _from_msc((raw_seconds - self._offset_at(raw_seconds)) * 1000)

    def to_utc_msc(self, raw_msc: int) -> datetime:
        return _from_msc(raw_msc - self._offset_at(raw_msc // 1000) * 1000)

    def to_raw(self, utc: datetime) -> int:
        """Borne de requête d'historique : UTC vers la valeur brute (secondes entières, jamais un ``datetime``)."""
        _require_utc(utc, "borne de requête")
        seconds = int(utc.timestamp())
        self._require_no_contradiction()
        if self._convention is TimestampConvention.UTC:
            return seconds
        return seconds + self._period_offset(seconds)

    def raw_window(self, start: datetime, end: datetime) -> tuple[int, int]:
        """Bornes brutes d'une fenêtre d'historique. Refus si elle n'est pas lisible d'un seul tenant, même quand ses
        deux bornes ont le même écart : elle perdrait des données sans le dire, ou finirait avant de commencer."""
        low, high = self.to_raw(start), self.to_raw(end)
        if self.readable(start, end) != ((start, end),):
            raise ClockError("fenêtre d'historique à cheval sur un trou de mesure ou sur des heures ambiguës")
        return low, high

    def readable(self, start: datetime, end: datetime) -> tuple[tuple[datetime, datetime], ...]:
        """Morceaux d'une fenêtre, bornes comprises, dont chaque donnée se convertirait sans ambiguïté, chacun dans une
        seule période. Deux morceaux ne se rejoignent jamais, même au même écart : rien ne dit ce qui les sépare."""
        _require_utc(start, "début de fenêtre")
        _require_utc(end, "fin de fenêtre")
        if self._contradiction is not None:
            return ()
        if self._convention is TimestampConvention.UTC:
            return ((start, end),)
        pieces = (
            (max(start, _from_msc(first * 1000)), min(end, _from_msc(last * 1000)))
            for period in self._periods
            for first, last in self._unambiguous(period)
        )
        return tuple((first, last) for first, last in pieces if first <= last)

    def _unambiguous(self, period: _Period) -> list[tuple[int, int]]:
        """La règle de ``_offset_at``, lue de l'instant vers la valeur brute : les instants de la période, moins ceux
        dont la valeur brute s'explique aussi par une autre période ou par un trou, à un autre écart."""
        others = [(p.first, p.last + p.margin, p.offset) for p in self._periods]
        others += [(start + 1, end - 1, offset) for start, end, offsets in self._holes() for offset in offsets]
        pieces = [(period.first, period.last + period.margin)]
        for first, last, offset in others:
            if offset == period.offset:
                continue
            low, high = first + offset - period.offset, last + offset - period.offset
            cut = [part for a, b in pieces for part in ((a, min(b, low - 1)), (max(a, high + 1), b))]
            pieces = [(a, b) for a, b in cut if a <= b]
        return pieces

    def _period_offset(self, instant: int) -> int:
        """Écart de la période qui couvre un instant UTC : lui n'est jamais ambigu, seule une valeur brute l'est."""
        return _only({p.offset for p in self._periods if p.covers(instant)})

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
        changed = self._track_server_offset(offset, measurement.evidence)
        if changed is None:
            return ProbeResult(ProbeStatus.INCONCLUSIVE, offset, residual)
        return ProbeResult(ProbeStatus.CONSISTENT, offset, residual, changed=changed)

    def _track_server_offset(self, offset: int, evidence: LiveTickEvidence) -> bool | None:
        """``True`` : une période s'ouvre ; ``False`` : celle en cours se prolonge ; ``None`` : rien n'est retenu."""
        instant = evidence.raw_msc // 1000 - offset
        if self._periods:
            current = self._periods[-1]
            if offset != current.offset:
                self._rivals.add(offset)
                self._periods[-1] = replace(current, margin=0)
            if instant <= current.last:
                # tick déjà compté, ou horloge du poste qui recule : les périodes restent dans l'ordre
                if self._candidate is not None and self._candidate.offset != offset:
                    self._candidate = None  # même écartée, une mesure différente casse la paire
                return None
            if not self._rivals and current.covers(instant):
                self._periods[-1] = replace(current, last=instant)
                self._candidate = None
                return False
        return True if self._confirm(offset, instant, evidence) else None

    def _confirm(self, offset: int, instant: int, evidence: LiveTickEvidence) -> bool:
        """Compte une mesure hors de la période en cours ; vrai quand elle achève une suite concordante."""
        pending = self._candidate
        if pending is not None and pending.offset == offset:
            gap = evidence.seen_at_utc - pending.seen_at_utc
            if evidence.raw_msc <= pending.raw_msc or gap < MIN_SPACING:
                return False  # même tick, ou trop tôt : la mesure précédente reste la référence
            if gap <= PERIOD_MARGIN:
                pending = replace(
                    pending, raw_msc=evidence.raw_msc, seen_at_utc=evidence.seen_at_utc, count=pending.count + 1
                )
                if pending.count < self._confirmations:
                    self._candidate = pending
                    return False
                self._periods.append(_Period(offset=offset, first=pending.first, last=instant))
                self._candidate = None
                self._rivals.clear()
                return True
        self._candidate = _Candidate(offset, instant, evidence.raw_msc, evidence.seen_at_utc)
        return False

    def sample(self, measurement: OffsetMeasurement, result: ProbeResult) -> ServerClockSample:
        """Échantillon à enregistrer : l'écart CONFIRMÉ à l'instant d'une mesure retenue, jamais une mesure isolée.
        Aucun échantillon pendant un doute, même si une période couvre encore cet instant."""
        self._require_no_contradiction()
        if result.status is not ProbeStatus.CONSISTENT or result.measured_offset_seconds is None:
            raise ClockError("mesure non confirmée : aucun échantillon")
        if self._rivals:
            raise ClockError("écart du serveur en doute : aucun échantillon")
        raw_seconds = measurement.evidence.raw_msc // 1000
        offset = result.measured_offset_seconds
        if self._convention is TimestampConvention.SERVER_LOCAL and self._period_offset(raw_seconds - offset) != offset:
            raise ClockError("mesure hors de sa période : aucun échantillon")
        return ServerClockSample(
            account_ref=self._account_ref,
            measured_at_utc=measurement.evidence.seen_at_utc,
            server_time_raw=raw_seconds,
            offset_seconds=offset,
        )


def _only(offsets: set[int]) -> int:
    """L'écart, s'il est le seul possible."""
    if not offsets:
        raise ClockError("aucun écart du serveur confirmé à cette heure")
    if len(offsets) > 1:
        raise ClockError("valeur brute ambiguë : deux périodes d'écarts différents l'expliquent")
    return next(iter(offsets))


def _from_msc(raw_msc: int) -> datetime:
    """Millisecondes depuis l'époque vers UTC, en arithmétique entière (aucun arrondi flottant)."""
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=raw_msc)
