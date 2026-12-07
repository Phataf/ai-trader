"""Détection et classement des trous des barres M1 (jalon 1.5, AC1-21).

Un trou est une suite de minutes sans barre dans l'intervalle examiné. Il est classé :

- ``COLLECTION`` : intervalle jamais lu (registre de couverture) : coupure ou arrêt du système, à rattraper ;
- ``MARKET_CLOSED`` : lu, sans barre, marché fermé selon les horaires connus ;
- ``SOURCE`` : lu, sans barre, marché ouvert selon les horaires connus : trou du courtier (aucune cotation) ;
- ``UNCLASSIFIED`` : lu, sans barre, horaires inconnus (séances non exportées par le gardien, hypothèse H-SYM-01).

Rien n'est inventé : sans horaires, un trou lu reste non classé plutôt que présumé « marché fermé ».
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final, Protocol

from traderia.core.contracts import DataOrigin
from traderia.storage.market import MarketStore

from .coverage import CoverageLedger, Window, subtract

MINUTE: Final = timedelta(minutes=1)


class GapKind(StrEnum):
    COLLECTION = "COLLECTION"
    MARKET_CLOSED = "MARKET_CLOSED"
    SOURCE = "SOURCE"
    UNCLASSIFIED = "UNCLASSIFIED"


class MarketHours(Protocol):
    def is_open(self, symbol: str, minute: datetime) -> bool | None:
        """Vrai ou faux si les horaires sont connus pour cette minute (UTC) ; ``None`` sinon."""
        ...


class UnknownHours:
    """Horaires non collectés : tout trou lu reste ``UNCLASSIFIED``."""

    def is_open(self, symbol: str, minute: datetime) -> bool | None:
        return None


@dataclass(frozen=True, slots=True)
class Gap:
    symbol: str
    kind: GapKind
    window: Window

    @property
    def minutes(self) -> int:
        return int((self.window.end - self.window.start) / MINUTE)


def _runs(minutes: list[datetime]) -> list[Window]:
    runs: list[Window] = []
    for minute in minutes:
        if runs and runs[-1].end == minute:
            runs[-1] = Window(runs[-1].start, minute + MINUTE)
        else:
            runs.append(Window(minute, minute + MINUTE))
    return runs


def _classify(symbol: str, run: Window, hours: MarketHours) -> list[Gap]:
    """Découpe une suite de minutes manquantes selon l'état du marché, minute par minute."""
    gaps: list[Gap] = []
    minute = run.start
    while minute < run.end:
        state = hours.is_open(symbol, minute)
        kind = GapKind.UNCLASSIFIED if state is None else GapKind.SOURCE if state else GapKind.MARKET_CLOSED
        if gaps and gaps[-1].kind is kind and gaps[-1].window.end == minute:
            gaps[-1] = Gap(symbol, kind, Window(gaps[-1].window.start, minute + MINUTE))
        else:
            gaps.append(Gap(symbol, kind, Window(minute, minute + MINUTE)))
        minute += MINUTE
    return gaps


def bar_gaps(
    store: MarketStore,
    ledger: CoverageLedger,
    *,
    origin: DataOrigin,
    account_ref: str,
    symbol: str,
    span: Window,
    hours: MarketHours,
) -> list[Gap]:
    """Trous des barres M1 de ``symbol`` dans ``span`` (bornes à la minute), triés par début."""
    covered = ledger.windows(account_ref, symbol, "bars-M1")
    gaps = [Gap(symbol, GapKind.COLLECTION, w) for w in subtract(span, covered)]
    with store.connect() as connection:
        present = {
            row[0]
            for row in connection.execute(
                "SELECT open_time_utc FROM bars WHERE data_origin = ? AND account_ref = ? AND symbol = ? "
                "AND timeframe = 'M1' AND open_time_utc >= ? AND open_time_utc < ?",
                [origin.value, account_ref, symbol, span.start, span.end],
            ).fetchall()
        }
    for window in covered:
        start, end = max(window.start, span.start), min(window.end, span.end)
        missing, minute = [], start
        while minute < end:
            if minute not in present:
                missing.append(minute)
            minute += MINUTE
        for run in _runs(missing):
            gaps.extend(_classify(symbol, run, hours))
    return sorted(gaps, key=lambda g: g.window.start)
