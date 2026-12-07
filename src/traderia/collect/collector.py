"""Collecte incrémentale des ticks et des barres M1 (jalon 1.5).

- **Relève** (``step``) : pour chaque symbole de la phase active et chaque flux échu, lecture de [frontière du registre
  de couverture − recouvrement, maintenant) — barres CLOSES seulement, ticks jusqu'à ``maintenant − délai``. Écriture
  dans le magasin (reçu vérifié, idempotence, conflits signalés), puis enregistrement de l'intervalle lu.
- **Reprise après coupure** : la frontière ne bouge que sur une lecture écrite ; après une coupure, la relève suivante
  rattrape depuis la frontière, par lots bornés (``max_catchup_batches``), du plus ancien au plus récent : aucun trou de
  collecte ne reste derrière. Une lecture plus ancienne que ``live_window_seconds`` est étiquetée ``BACKFILL``.
- **Indisponibilité** (session perdue, reconnexion, budget épuisé ou indisponible : ``BrokerError``) : la relève
  s'arrête, rien n'est écrit ni enregistré pour la lecture en cause, l'erreur est rendue dans le compte rendu.
- **Historique** (``backfill``) : désactivé par défaut ; lots bornés, du plus récent au plus ancien, jusqu'à la
  profondeur configurée, et seulement sur les intervalles non couverts.

La collecte ne passe aucun ordre ; ses fréquences sont celles de la collecte, pas celles de la gestion des risques.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final

from traderia.core.ports import BrokerError, BrokerSymbolError, Clock
from traderia.observability.logging import get_logger
from traderia.storage.market import Acquisition, MarketStore

from .coverage import CoverageLedger, Window
from .feed import MarketFeed
from .settings import STREAM_TIMEFRAME, STREAMS, CollectionSettings, Stream

_log = get_logger(__name__)
MS: Final = timedelta(milliseconds=1)
MINUTE: Final = timedelta(minutes=1)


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
        """Relève incrémentale d'un flux ; rattrapage borné depuis la frontière après une coupure."""
        if symbol not in self._settings.universe.active:
            raise CollectionRefusedError(f"{symbol} hors de la phase {self._settings.universe.active_phase}")
        now = self._clock.now()
        end = self._end(stream, now)
        frontier = self._ledger.frontier(self._feed.account_ref, symbol, stream)
        # première relève : l'intervalle courant seulement (l'historique relève de ``backfill``)
        first = end - self._settings.poll_interval(stream)
        start = _floor(first if frontier is None else frontier - self._overlap(stream), self._unit(stream))
        if start >= end:
            return []
        outcomes = []
        for window in split(Window(start, end), self._batch(stream))[: self._settings.poll.max_catchup_batches]:
            outcomes.append(self._read(symbol, stream, window))
        self._last_poll[(symbol, stream)] = now
        return outcomes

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
                    report.reads.extend(self.poll(symbol, stream))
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
        """Historique par lots bornés sur les seuls intervalles non couverts, du plus récent au plus ancien."""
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
        pending = [part for gap in gaps for part in split(gap, self._batch(stream))]
        return [self._read(symbol, stream, window) for window in reversed(pending[-settings.max_batches_per_run :])]
