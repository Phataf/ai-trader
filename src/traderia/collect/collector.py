"""Collecte incrémentale des ticks et des barres M1 (jalon 1.5).

- **Relève** (``step``) : pour chaque symbole de la phase active et chaque flux échu, lecture de [frontière du registre
  de couverture − recouvrement, maintenant) — barres CLOSES seulement, ticks jusqu'à ``maintenant − délai``. Écriture
  dans le magasin (reçu vérifié, idempotence, conflits signalés), puis enregistrement de l'intervalle lu.
- **Reprise après coupure** : la frontière ne bouge que sur une lecture écrite ; après une coupure, la relève suivante
  rattrape depuis la frontière, par lots bornés (``max_catchup_batches``), du plus ancien au plus récent : aucun trou de
  collecte ne reste derrière. Une lecture plus ancienne que ``live_window_seconds`` est étiquetée ``BACKFILL``.
- **Indisponibilité** (session perdue, reconnexion, budget épuisé ou indisponible : ``BrokerError``) : la relève
  s'arrête, rien n'est écrit ni enregistré pour la lecture en cause, l'erreur est rendue dans le compte rendu.
- **Heure du serveur inconnue** (``BrokerClockError``) : seul le flux en cause est touché. Ce qui est lisible est lu,
  morceau par morceau ; le reste est nommé dans le compte rendu et demeure « non lu » dans le registre, jamais comblé.
  La frontière ne le dépasse que si une lecture plus récente a abouti ; il est alors nommé, même si la suite échoue.
- **Historique** (``backfill``) : désactivé par défaut ; lots bornés, du plus récent au plus ancien, jusqu'à la
  profondeur configurée, et seulement sur les intervalles non couverts.

La collecte ne passe aucun ordre ; ses fréquences sont celles de la collecte, pas celles de la gestion des risques.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final

from traderia.core.ports import BrokerClockError, BrokerError, BrokerSymbolError, Clock
from traderia.observability.logging import get_logger
from traderia.storage.market import Acquisition, MarketStore

from .coverage import CoverageLedger, Window, subtract
from .feed import MarketFeed, TimedFeed
from .settings import STREAM_TIMEFRAME, STREAMS, CollectionSettings, Stream

_log = get_logger(__name__)
MS: Final = timedelta(milliseconds=1)
MINUTE: Final = timedelta(minutes=1)
RESOLUTION: Final = timedelta(microseconds=1)


class CollectionRefusedError(RuntimeError):
    """Opération de collecte refusée par la configuration (historique désactivé, symbole hors de la phase)."""


@dataclass(frozen=True, slots=True)
class ReadOutcome:
    symbol: str
    stream: Stream
    window: Window
    rows: int
    written: int
    duplicates: int
    conflicts: int
    acquisition: Acquisition


@dataclass(slots=True)
class StepReport:
    reads: list[ReadOutcome] = field(default_factory=list)
    unavailable: str | None = None  # type de l'erreur qui a arrêté la relève
    symbol_errors: dict[str, str] = field(default_factory=dict)  # symbole inconnu ou sans prix : les autres continuent
    # intervalles non lus faute d'heure sûre du serveur, par flux : les autres flux continuent. Si la source ne dit pas
    # ce qui est lisible (``TimedFeed``, facultatif), tout ce qui suit le premier lot refusé y figure
    time_refused: dict[tuple[str, Stream], list[Window]] = field(default_factory=dict)

    @property
    def conflicts(self) -> int:
        return sum(r.conflicts for r in self.reads)


def _floor(moment: datetime, unit: timedelta) -> datetime:
    epoch = datetime(1970, 1, 1, tzinfo=moment.tzinfo)
    return moment - (moment - epoch) % unit


def split(window: Window, size: timedelta) -> list[Window]:
    parts, cursor = [], window.start
    while cursor < window.end:
        parts.append(Window(cursor, min(cursor + size, window.end)))
        cursor = parts[-1].end
    return parts


class Collector:
    def __init__(
        self,
        feed: MarketFeed,
        store: MarketStore,
        ledger: CoverageLedger,
        settings: CollectionSettings,
        clock: Clock,
    ) -> None:
        if feed.account_ref != settings.account_ref:
            raise CollectionRefusedError("la source ne sert pas le compte configuré")
        self._feed, self._store, self._ledger = feed, store, ledger
        self._settings, self._clock = settings, clock
        self._last_poll: dict[tuple[str, Stream], datetime] = {}

    # ----------------------------------------------------------------------------------------------- bornes

    def _end(self, stream: Stream, now: datetime) -> datetime:
        poll = self._settings.poll
        if stream == "ticks":
            return _floor(now - timedelta(seconds=poll.tick_lag_seconds), MS)
        return _floor(now - timedelta(seconds=poll.bar_close_grace_seconds), MINUTE)  # barres closes seulement

    def _unit(self, stream: Stream) -> timedelta:
        return MS if stream == "ticks" else MINUTE

    def _batch(self, stream: Stream) -> timedelta:
        backfill = self._settings.backfill
        minutes = backfill.max_tick_batch_minutes if stream == "ticks" else backfill.max_bar_batch_minutes
        return timedelta(minutes=minutes)

    def _overlap(self, stream: Stream) -> timedelta:
        poll = self._settings.poll
        return timedelta(seconds=poll.tick_overlap_seconds if stream == "ticks" else poll.bar_overlap_seconds)

    def _readable(self, stream: Stream, window: Window) -> list[Window]:
        """Morceaux dont la source connaît l'heure, ramenés vers l'intérieur à l'unité du flux : une barre se lit
        entière ou pas du tout."""
        if not isinstance(self._feed, TimedFeed):
            return [window]
        try:
            pieces = self._feed.readable(window.start, window.end)
        except BrokerClockError:  # la source ne sait pas même le dire : rien de lisible, pour ce flux seulement
            return []
        unit = self._unit(stream)
        bounds = ((_floor(start + unit - RESOLUTION, unit), _floor(end, unit)) for start, end in pieces)
        return [Window(start, end) for start, end in bounds if start < end]

    # ----------------------------------------------------------------------------------------------- lecture

    def _read(self, symbol: str, stream: Stream, window: Window) -> ReadOutcome:
        if stream == "ticks":
            batch = self._feed.ticks(symbol, window.start, window.end)
            rows: tuple[object, ...] = batch.rows
            receipt = batch.receipt
        else:
            bars = self._feed.bars(symbol, STREAM_TIMEFRAME[stream], window.start, window.end)
            rows, receipt = bars.rows, bars.receipt
        received = receipt.read_finished_at if receipt is not None else self._clock.now()
        live = window.start >= received - timedelta(seconds=self._settings.poll.live_window_seconds)
        acquisition: Acquisition = "LIVE" if live else "BACKFILL"
        result = self._store.write(
            "ticks" if stream == "ticks" else "bars", rows, receipt=receipt, acquisition=acquisition
        )
        self._ledger.record(self._feed.account_ref, symbol, stream, window, rows=len(rows), read_at=self._clock.now())
        return ReadOutcome(
            symbol, stream, window, len(rows), result.written, result.duplicates, len(result.conflicts), acquisition
        )

    def poll(self, symbol: str, stream: Stream) -> list[ReadOutcome]:
        """Relève incrémentale d'un flux ; rattrapage borné depuis la frontière après une coupure. Ce que l'heure du
        serveur empêche de lire est journalisé ; ``step`` le rend aussi dans son compte rendu."""
        report = StepReport()
        self._poll(symbol, stream, report)
        return report.reads

    def _poll(self, symbol: str, stream: Stream, report: StepReport) -> None:
        if symbol not in self._settings.universe.active:
            raise CollectionRefusedError(f"{symbol} hors de la phase {self._settings.universe.active_phase}")
        now = self._clock.now()
        end = self._end(stream, now)
        frontier = self._ledger.frontier(self._feed.account_ref, symbol, stream)
        # première relève : l'intervalle courant seulement (l'historique relève de ``backfill``)
        first = end - self._settings.poll_interval(stream)
        start = _floor(first if frontier is None else frontier - self._overlap(stream), self._unit(stream))
        if start >= end:
            return
        pieces = self._readable(stream, Window(start, end))
        lots = [lot for piece in pieces for lot in split(piece, self._batch(stream))]
        fresh = start if frontier is None else max(start, frontier)  # avant elle : relu, et ses trous déjà nommés
        again = sum(lot.end <= fresh for lot in lots)  # recouvrement coupé par un trou : hors du compte des lots
        kept = lots[: again + self._settings.poll.max_catchup_batches]
        reached = end if len(kept) == len(lots) else kept[-1].end
        refused = subtract(Window(fresh, reached), pieces) if fresh < reached else []
        for lot in kept:
            try:
                report.reads.append(self._read(symbol, stream, lot))
            except BrokerClockError:  # douteuse depuis : la suite attend, pour que la frontière ne la dépasse pas
                refused = [hole for hole in refused if hole.end <= lot.start] + [Window(lot.start, reached)]
                break
            # la frontière vient de dépasser ces trous : nommés maintenant, ou jamais si la lecture suivante échoue
            self._refuse(symbol, stream, [hole for hole in refused if hole.end <= lot.start], report)
        self._refuse(symbol, stream, refused, report)
        self._last_poll[(symbol, stream)] = now

    def _refuse(self, symbol: str, stream: Stream, holes: list[Window], report: StepReport) -> None:
        if holes and report.time_refused.get((symbol, stream)) != holes:
            report.time_refused[(symbol, stream)] = holes
            _log.warning("collect_server_time_unknown", symbol=symbol, stream=stream, windows=len(holes))

    def due(self, symbol: str, stream: Stream, now: datetime) -> bool:
        last = self._last_poll.get((symbol, stream))
        return last is None or now - last >= self._settings.poll_interval(stream)

    def step(self) -> StepReport:
        """Une relève de chaque flux échu de la phase active. S'arrête à la première indisponibilité de la source ; un
        symbole inconnu ou sans prix n'arrête que lui-même."""
        report = StepReport()
        now = self._clock.now()
        for symbol in self._settings.universe.active:
            for stream in STREAMS:
                if not self.due(symbol, stream, now):
                    continue
                try:
                    self._poll(symbol, stream, report)
                except BrokerSymbolError as exc:  # propre au symbole (renommé, retiré) : les autres continuent
                    report.symbol_errors[symbol] = type(exc).__name__
                    _log.warning("collect_symbol_unavailable", symbol=symbol, stream=stream)
                    break
                except BrokerError as exc:
                    report.unavailable = type(exc).__name__
                    _log.warning("collect_source_unavailable", symbol=symbol, stream=stream, error=report.unavailable)
                    return report
        return report

    # ---------------------------------------------------------------------------------------------- historique

    def backfill(self, symbol: str, stream: Stream) -> list[ReadOutcome]:
        """Historique par lots bornés sur les seuls intervalles non couverts, du plus récent au plus ancien. Ce que
        l'heure du serveur empêche de lire est écarté avant de compter les lots : il n'use pas le passage."""
        settings = self._settings.backfill
        if not settings.enabled:
            raise CollectionRefusedError("historique désactivé : aucune collecte volumineuse sans décision explicite")
        if symbol not in self._settings.universe.active:
            raise CollectionRefusedError(f"{symbol} hors de la phase {self._settings.universe.active_phase}")
        end = self._end(stream, self._clock.now())
        days = settings.ticks_days if stream == "ticks" else settings.bars_m1_days
        if days == 0:
            return []
        span = Window(_floor(end - timedelta(days=days), self._unit(stream)), end)
        gaps = self._ledger.uncovered(self._feed.account_ref, symbol, stream, span)
        pieces = [piece for gap in gaps for piece in self._readable(stream, gap)]
        if holes := [hole for gap in gaps for hole in subtract(gap, pieces)]:
            _log.info("collect_history_time_unknown", symbol=symbol, stream=stream, windows=len(holes))
        pending = [part for piece in pieces for part in split(piece, self._batch(stream))]
        return [self._read(symbol, stream, window) for window in reversed(pending[-settings.max_batches_per_run :])]
