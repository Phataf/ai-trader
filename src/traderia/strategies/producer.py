"""Pas du producteur de stratégie en simulation (ADR 0044, amendement 1) : barres closes → intentions publiées.

La stratégie n'est pas réécrite : ``build_strategy`` puis ``on_bar``. Ce module ne lit ni base, ni fichier, ni horloge
du système ; il reçoit les ports ``BarSource`` et ``IntentPublisher``, l'horloge et la stratégie déjà construite.

- **Provenance (règle absolue 8)** : contexte ``DEMO`` et ``SIMULATED`` seulement ; une source ou une seule barre d'une
  autre provenance refuse la passe, sans aucune intention.
- **Une passe par barre close** : seule la dernière barre close de l'unité de décision est décidée. Les barres manquées
  pendant un arrêt ne sont jamais rejouées.
- **Livre prudent** : chaque intention publiée et non expirée compte comme une exposition sur son symbole. L'appelant
  donne celles d'avant le démarrage, même si la liste est vide : un livre inconnu n'est pas un livre vide. Ce livre
  n'est pas celui du courtier ; le Risk Engine reste seul juge de l'exposition réelle.
- **Cotation** : offre = clôture de la dernière barre, demande = offre + spread de la barre, comme le backtest.

Une intention ne vaut jamais ordre : elle passe par le Risk Engine, le Compliance Engine et une commande signée.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final

from traderia.core.contracts import Bar, DataOrigin, Tick, TradeIntent, TradingMode
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import TIMEFRAME_SECONDS, BarSource, Clock, IntentPublisher

from .composition import DeterministicStrategy

_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)


class ProducerError(RuntimeError):
    """Producteur mal composé, ou barres impropres (provenance, barre non close) : aucune intention."""


def _step(timeframe: Timeframe) -> timedelta:
    return timedelta(seconds=TIMEFRAME_SECONDS[timeframe])


@dataclass(frozen=True, slots=True)
class _ClosedView:
    """Lecture du marché à la clôture ``now`` (``MarketReader``) ; chaque barre est revérifiée avant d'être rendue."""

    now: datetime
    symbols: tuple[str, ...]
    source: BarSource
    decision: Timeframe
    points: Mapping[str, Decimal]

    def bars(self, symbol: str, timeframe: Timeframe, count: int | None = None) -> tuple[Bar, ...]:
        if count is None:
            raise ProducerError("lecture sans nombre de barres")
        found = self.source.closed_bars(symbol, timeframe, until=self.now, count=count)
        for bar in found:
            if bar.data_origin is not DataOrigin.SIMULATED:
                raise ProducerError(f"barre {symbol} {timeframe} de provenance {bar.data_origin} : SIMULATED exigée")
            if bar.open_time_utc + _step(timeframe) > self.now:
                raise ProducerError(f"barre {symbol} {timeframe} non close à {self.now.isoformat()}")
        return found

    def quote(self, symbol: str) -> Tick | None:
        found = self.bars(symbol, self.decision, 1)
        if not found:
            return None
        last = found[-1]
        known = last.open_time_utc + _step(self.decision)
        return Tick(
            account_ref=last.account_ref,
            symbol=symbol,
            time_msc=int(known.timestamp() * 1000),
            time_utc=known,
            bid=last.close,
            ask=last.close + last.spread_points * self.points[symbol],
            flags=0,
            data_origin=last.data_origin,
        )


@dataclass(frozen=True, slots=True)
class _PrudentBook:
    exposed: frozenset[str]

    def has_exposure(self, symbol: str) -> bool:
        return symbol in self.exposed


class IntentProducer:
    def __init__(
        self,
        strategy: DeterministicStrategy,
        source: BarSource,
        publisher: IntentPublisher,
        clock: Clock,
        *,
        symbols: Sequence[str],
        points: Mapping[str, Decimal],
        published: Iterable[TradeIntent],
    ) -> None:
        context = strategy.context
        if (context.mode, context.data_origin) != (TradingMode.DEMO, DataOrigin.SIMULATED):
            raise ProducerError(f"contexte {context.mode} {context.data_origin} : DEMO et SIMULATED exigés")
        if source.data_origin is not DataOrigin.SIMULATED:
            raise ProducerError(f"source de barres {source.data_origin} : SIMULATED exigée")
        if not symbols:
            raise ProducerError("aucun symbole à suivre")
        for symbol in symbols:
            if points.get(symbol, Decimal(0)) <= 0:
                raise ProducerError(f"valeur du point absente ou nulle : {symbol}")
        self._strategy, self._source, self._publisher, self._clock = strategy, source, publisher, clock
        self._symbols, self._points = tuple(symbols), dict(points)
        self._published = list(published)
        self._decided: datetime | None = None

    def check_series(self) -> None:
        """À appeler avant la première passe : chaque unité que lit la stratégie a au moins une barre close, de
        provenance admise ; sinon, erreur. Sans cela, une série lue seulement à la première cassure ne manquerait qu'à
        ce moment."""
        now = self._clock.now()
        view = _ClosedView(now, self._symbols, self._source, self._strategy.timeframe, self._points)
        for symbol in self._symbols:
            for timeframe in self._strategy.timeframes:
                if not view.bars(symbol, timeframe, 1):
                    raise ProducerError(f"aucune barre close {symbol} {timeframe} : la stratégie lit cette série")

    def step(self) -> tuple[TradeIntent, ...]:
        """Décide la dernière barre close, une seule fois, et publie ses intentions. Une publication en échec remonte
        telle quelle ; la même barre se décide alors de nouveau, sous les mêmes identifiants, tant qu'elle est la
        dernière close."""
        now = self._clock.now()
        step = _step(self._strategy.timeframe)
        close = _EPOCH + step * ((now - _EPOCH) // step)
        if self._decided is not None and close <= self._decided:
            return ()
        self._published = [intent for intent in self._published if intent.expires_at > now]
        view = _ClosedView(close, self._symbols, self._source, self._strategy.timeframe, self._points)
        book = _PrudentBook(frozenset(intent.symbol for intent in self._published))
        done = []
        for intent in self._strategy.on_bar(view, book):
            if intent.expires_at <= self._clock.now():
                continue
            self._publisher.publish(intent)
            self._published.append(intent)
            done.append(intent)
        self._decided = close
        return tuple(done)


__all__ = ["IntentProducer", "ProducerError"]
