"""Stratégies témoins du moteur (plan 2.3, incrément 5) : outils de vérification, jamais des stratégies de la
bibliothèque ni des candidates.

- ``BreakoutWitness`` : cassure du plus haut ou du plus bas de ``lookback`` barres, filtre de tendance facultatif sur
  une unité plus longue, ordre au marché ou ordre stop, stop et objectif en multiples de l'amplitude moyenne ;
- ``RandomWitness`` : entrées tirées au hasard (graine de l'expérience), même gestion ; référence nulle attendue
  négative après coûts.

Leurs identifiants d'intention dérivent de la graine : une même graine redonne les mêmes intentions.
"""

from __future__ import annotations

import hashlib
import random
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal

from traderia.core.contracts import (
    Approach,
    Bar,
    DataOrigin,
    OrderType,
    Side,
    StrategyHorizon,
    StrategyRef,
    TradeIntent,
    TradingMode,
    ValidationStatus,
)
from traderia.core.contracts.market import Timeframe
from traderia.lab.registry.canonical import unsigned_sha256
from traderia.lab.validation.declaration import DeclaredWitness

from .feed import MarketView, step_of
from .strategy import BACKTEST_ACCOUNT, Action, BookView, StrategyFactory

WITNESS_VERSION: Final = "1.0.0"


def _artifact_sha256(name: str) -> str:
    return hashlib.sha256(f"traderia.lab.backtest.witnesses:{name}:{WITNESS_VERSION}".encode()).hexdigest()


def _average_range(bars: Sequence[Bar]) -> Decimal:
    return sum((b.high - b.low for b in bars), Decimal(0)) / len(bars)


def _quantize_like(value: Decimal, reference: Decimal) -> Decimal:
    return value.quantize(reference)


@dataclass(frozen=True, slots=True)
class BreakoutParameters:
    timeframe: Timeframe
    lookback: int = 20
    stop_ranges: Decimal = Decimal(2)
    target_ranges: Decimal | None = Decimal(3)
    order_type: Literal["MARKET", "STOP"] = "MARKET"
    trend_timeframe: Timeframe | None = None
    trend_lookback: int = 5
    pending_bars: int = 3
    risk_fraction: Decimal | None = None

    def as_config(self) -> dict[str, str | int | None]:
        return {
            "timeframe": self.timeframe,
            "lookback": self.lookback,
            "stop_ranges": str(self.stop_ranges),
            "target_ranges": None if self.target_ranges is None else str(self.target_ranges),
            "order_type": self.order_type,
            "trend_timeframe": self.trend_timeframe,
            "trend_lookback": self.trend_lookback,
            "pending_bars": self.pending_bars,
            "risk_fraction": None if self.risk_fraction is None else str(self.risk_fraction),
        }


class _Witness:
    name: str

    def __init__(self, seed: int, config: dict[str, str | int | None], timeframe: Timeframe) -> None:
        self._random = random.Random(seed)  # noqa: S311 - simulation reproductible, aucun usage cryptographique
        self._ids = random.Random(seed + 1)  # noqa: S311 - identifiants à part : les tirages ne dépendent pas du livre
        self._timeframe = timeframe
        self._config = dict(config)
        self._ref = StrategyRef(
            approach=Approach.DETERMINISTIC,
            strategy_id=self.name,
            strategy_version=WITNESS_VERSION,
            artifact_sha256=_artifact_sha256(self.name),
            config_sha256=unsigned_sha256(config),
            declared_status=ValidationStatus.DRAFT,
            horizon=StrategyHorizon.INTRADAY,
        )

    @property
    def ref(self) -> StrategyRef:
        return self._ref

    @property
    def config(self) -> dict[str, str | int | None]:
        """Paramètres du témoin, sans la graine : ceux dont ``config_sha256`` est l'empreinte (critère R7)."""
        return dict(self._config)

    def _intent_id(self) -> uuid.UUID:
        return uuid.UUID(int=self._ids.getrandbits(128), version=4)

    def _intent(
        self,
        view: MarketView,
        symbol: str,
        side: Side,
        *,
        last: Bar,
        distance: Decimal,
        target_distance: Decimal | None,
        entry: Decimal | None = None,
        pending_bars: int = 0,
        risk_fraction: Decimal | None = None,
        rationale: str,
    ) -> TradeIntent | None:
        step = step_of(self._timeframe)
        sign = 1 if side is Side.BUY else -1
        anchor = entry if entry is not None else last.close
        stop = _quantize_like(anchor - sign * distance, last.close)
        target = None if target_distance is None else _quantize_like(anchor + sign * target_distance, last.close)
        if stop <= 0 or (target is not None and target <= 0) or distance <= 0:
            return None
        return TradeIntent(
            intent_id=self._intent_id(),
            created_at=view.now,
            expires_at=view.now + step,
            account_ref=BACKTEST_ACCOUNT,
            mode=TradingMode.DEMO,
            symbol=symbol,
            side=side,
            order_type=OrderType.MARKET if entry is None else OrderType.STOP,
            entry_price=entry,
            stop_loss=stop,
            take_profit=target,
            pending_expires_at=None if entry is None else view.now + step * (1 + pending_bars),
            requested_risk_fraction=risk_fraction,
            source=self._ref,
            rationale=rationale,
            data_origin=DataOrigin.SIMULATED,
        )


class BreakoutWitness(_Witness):
    name = "lab-witness-breakout"

    def __init__(self, seed: int, parameters: BreakoutParameters) -> None:
        super().__init__(seed, parameters.as_config(), parameters.timeframe)
        self.parameters = parameters

    @property
    def timeframes(self) -> tuple[Timeframe, ...]:
        trend = self.parameters.trend_timeframe
        return () if trend is None else (trend,)

    def _trend(self, view: MarketView, symbol: str) -> int:
        trend = self.parameters.trend_timeframe
        if trend is None:
            return 0
        bars = view.bars(symbol, trend, self.parameters.trend_lookback + 1)
        if len(bars) <= self.parameters.trend_lookback:
            return 2  # tendance inconnue : aucune entrée
        return 1 if bars[-1].close > bars[0].close else -1 if bars[-1].close < bars[0].close else 2

    def on_bar(self, view: MarketView, book: BookView) -> Sequence[Action]:
        p = self.parameters
        actions: list[Action] = []
        for symbol in view.symbols:
            if book.has_exposure(symbol):
                continue
            bars = view.bars(symbol, p.timeframe, p.lookback + 1)
            if len(bars) <= p.lookback:
                continue
            channel, last = bars[:-1], bars[-1]
            high, low = max(b.high for b in channel), min(b.low for b in channel)
            width = _average_range(channel)
            trend = self._trend(view, symbol)
            target = None if p.target_ranges is None else width * p.target_ranges
            for side, broken, level in ((Side.BUY, last.close > high, high), (Side.SELL, last.close < low, low)):
                wanted = 1 if side is Side.BUY else -1
                if not broken or trend not in (0, wanted):
                    continue
                entry = None
                if p.order_type == "STOP":
                    entry = last.close + width / 2 if side is Side.BUY else last.close - width / 2
                    entry = _quantize_like(entry, last.close)
                intent = self._intent(
                    view,
                    symbol,
                    side,
                    last=last,
                    distance=width * p.stop_ranges,
                    target_distance=target,
                    entry=entry,
                    pending_bars=p.pending_bars,
                    risk_fraction=p.risk_fraction,
                    rationale=f"témoin : cassure de {level} sur {p.lookback} barres",
                )
                if intent is not None:
                    actions.append(intent)
        return actions


class RandomWitness(_Witness):
    name = "lab-witness-random"

    def __init__(
        self,
        seed: int,
        *,
        timeframe: Timeframe,
        probability: float = 0.05,
        lookback: int = 20,
        stop_ranges: Decimal = Decimal(2),
        target_ranges: Decimal | None = Decimal(2),
    ) -> None:
        config: dict[str, str | int | None] = {
            "timeframe": timeframe,
            "probability": repr(probability),
            "lookback": lookback,
            "stop_ranges": str(stop_ranges),
            "target_ranges": None if target_ranges is None else str(target_ranges),
        }
        super().__init__(seed, config, timeframe)
        self.probability = probability
        self.lookback = lookback
        self.stop_ranges = stop_ranges
        self.target_ranges = target_ranges

    @property
    def timeframes(self) -> tuple[Timeframe, ...]:
        return ()

    def on_bar(self, view: MarketView, book: BookView) -> Sequence[Action]:
        actions: list[Action] = []
        for symbol in view.symbols:
            draw = self._random.random()  # tirée à chaque barre : la suite ne dépend pas du livre
            side = Side.BUY if self._random.random() < 0.5 else Side.SELL
            if book.has_exposure(symbol) or draw >= self.probability:
                continue
            bars = view.bars(symbol, self._timeframe, self.lookback)
            if len(bars) < self.lookback:
                continue
            width = _average_range(bars)
            target = None if self.target_ranges is None else width * self.target_ranges
            intent = self._intent(
                view,
                symbol,
                side,
                last=bars[-1],
                distance=width * self.stop_ranges,
                target_distance=target,
                rationale="témoin aléatoire",
            )
            if intent is not None:
                actions.append(intent)
        return actions


def random_witness_factory(declared: DeclaredWitness) -> StrategyFactory:
    """Le témoin aléatoire construit depuis sa déclaration préenregistrée (critère R7), pour chaque graine."""

    def build(seed: int) -> RandomWitness:
        return RandomWitness(
            seed,
            timeframe=declared.timeframe,
            probability=float(declared.probability),
            lookback=declared.lookback,
            stop_ranges=declared.stop_ranges,
            target_ranges=declared.target_ranges,
        )

    return build
