"""Moteur de backtest événementiel : exécution simulée des intentions d'une stratégie sur des barres.

Déroulement, pour chaque instant de clôture ``c`` de l'unité d'exécution (tous symboles confondus) :

1. pour chaque symbole dont une barre ``[o, c)`` se clôt à ``c`` :
   a. les ordres au marché et les fermetures décidés avant ``o`` s'exécutent à l'ouverture ``o`` (s'il n'y a pas de
      barre avant l'échéance de l'intention, elle expire : données manquantes) ;
   b. les ordres en attente actifs sont confrontés au plus haut et au plus bas de la barre ;
   c. les stops serveur et les objectifs des positions sont confrontés à la barre ;
   d. les swaps des positions restées ouvertes sont comptés aux passages de jour de la barre ;
2. l'équité est marquée aux clôtures ;
3. la stratégie reçoit la vue arrêtée à ``c`` et rend ses intentions, datées de ``c``.

Règles d'exécution (prudentes, H-BT-05 : l'ordre des prix dans une barre est inconnu ; ``docs/lab/backtest.md``) :

- barres en cours acheteur, cours vendeur = bid + spread (H-BT-01) ; achat au vendeur, vente à l'acheteur ;
- stop et objectif touchés dans la même barre : le stop d'abord ; un ordre en attente exécuté dans la barre peut y
  être stoppé, jamais y atteindre son objectif ; un écart d'ouverture au-delà du stop s'exécute à l'ouverture ;
- ordre limite exécuté seulement si le cours le dépasse d'au moins un pas de cotation, spread compris : le toucher ne
  prouve pas une exécution (H-XM-LIMIT-TICK) ;
- objectif : même règle depuis la version 1.3.0 (``ONE_TICK_THROUGH``, H-XM-TARGET-TICK) ; un simple contact suffisait
  avant (``TOUCH``, gardé pour rejouer les anciennes expériences) ;
- ordres limite et objectifs au prix demandé, sans amélioration ; ordres au marché, ordres stop et stops serveur avec
  glissement défavorable ;
- volume calculé à l'exécution sur le capital de dimensionnement (risque fixe, plafonné), arrondi vers le bas au pas,
  refusé sous le minimum, plafonné au maximum, réduit par la liquidité déclarée (exécution partielle, reste annulé) ;
  marge totale au plus ``max_margin_fraction`` de l'équité ;
- un stop ne s'élargit jamais : une demande d'élargissement est refusée et consignée ;
- aucune fin de période ne ferme une position : seules la fin des données (``END_OF_DATA``, comptée à part), le stop,
  l'objectif ou une intention de la stratégie la ferment.

Cette modélisation du risque et du dimensionnement est propre au laboratoire : jamais une décision du Risk Engine.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from typing import Final, Literal, get_args
from uuid import UUID

from traderia.core.contracts import (
    Bar,
    DataOrigin,
    ManagementAction,
    ManagementIntent,
    OrderType,
    Side,
    Tick,
    TradeIntent,
    TradingMode,
)
from traderia.core.contracts.market import Timeframe

from .costs import ScenarioCosts
from .errors import BacktestError, LookAheadError
from .feed import BarSeries, MarketView, QuoteSource, close_time
from .instruments import InstrumentParameters
from .records import EventKind, ExitReason, OrderEvent, RunOutcome, TradeRecord
from .strategy import BACKTEST_ACCOUNT, BacktestStrategy, BookView, PendingView, PositionView

ZERO: Final = Decimal(0)
TargetRule = Literal["TOUCH", "ONE_TICK_THROUGH"]
"""Quand un objectif s'exécute ; ``runner.target_rule_for`` choisit, d'après la date d'enregistrement."""
# Compteurs d'exécutions qui reposent sur une hypothèse du moteur (``RunOutcome.execution_counts``).
EXECUTION_COUNTS: Final = ("gap_fills", "fills_after_data_gap", "liquidity_capped_fills")
# Sort des ordres limite (``RunOutcome.limit_counts``) : placés = exécutés + refusés à l'exécution + manqués.
LIMIT_COUNTS: Final = ("placed", "filled", "refused", "missed", "missed_touched")
MAX_MARGIN_FRACTION: Final = Decimal("0.5")
"""Marge totale au plus 50 % du capital (convention du projet) : plafond du paramètre, jamais dépassé."""
_DAY: Final = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class SizingPolicy:
    """Dimensionnement simulé : risque fixe sur le capital de dimensionnement (solde réalisé, plafonné)."""

    initial_capital: Decimal = Decimal(100)
    sizing_capital_cap: Decimal | None = None
    default_risk_fraction: Decimal = Decimal("0.01")
    max_risk_fraction: Decimal = Decimal("0.02")
    max_margin_fraction: Decimal = MAX_MARGIN_FRACTION

    def __post_init__(self) -> None:
        if self.initial_capital <= 0:
            raise BacktestError("capital initial strictement positif")
        if self.sizing_capital_cap is not None and self.sizing_capital_cap <= 0:
            raise BacktestError("plafond du capital de dimensionnement strictement positif")
        if not 0 < self.default_risk_fraction <= self.max_risk_fraction <= 1:
            raise BacktestError("0 < fraction de risque par défaut <= fraction maximale <= 1")
        if not 0 < self.max_margin_fraction <= MAX_MARGIN_FRACTION:
            raise BacktestError("marge totale au plus 50 % du capital")

    def as_config(self) -> dict[str, str | None]:
        return {
            "initial_capital": str(self.initial_capital),
            "sizing_capital_cap": None if self.sizing_capital_cap is None else str(self.sizing_capital_cap),
            "default_risk_fraction": str(self.default_risk_fraction),
            "max_risk_fraction": str(self.max_risk_fraction),
            "max_margin_fraction": str(self.max_margin_fraction),
        }


@dataclass(slots=True)
class _Position:
    ticket: int
    intent: TradeIntent
    requested_volume: Decimal
    volume: Decimal
    partial_fill: bool
    entry_price: Decimal
    stop_loss: Decimal
    take_profit: Decimal | None
    opened_at: datetime
    target_allowed_from: datetime  # pas d'objectif dans la barre d'exécution d'un ordre en attente
    risk_money: Decimal
    margin: Decimal
    commission: Decimal
    spread_cost: Decimal
    slippage_cost: Decimal
    swap: Decimal = ZERO
    swap_until: datetime | None = None


@dataclass(slots=True)
class _Pending:
    ticket: int
    intent: TradeIntent
    placed: bool = False
    touched: bool = False  # ordre limite : niveau touché au moins une fois


@dataclass(slots=True)
class _Queued:
    decided_at: datetime
    entry: TradeIntent | None = None
    management: ManagementIntent | None = None

    @property
    def intent_id(self) -> UUID:
        if self.entry is not None:
            return self.entry.intent_id
        assert self.management is not None  # noqa: S101 (l'un ou l'autre)
        return self.management.intent_id

    @property
    def expires_at(self) -> datetime:
        item = self.entry if self.entry is not None else self.management
        assert item is not None  # noqa: S101 (l'un ou l'autre)
        return item.expires_at


class BacktestEngine:
    """Moteur réutilisable : mêmes séries et mêmes paramètres pour plusieurs stratégies et scénarios."""

    def __init__(
        self,
        series: Mapping[tuple[str, Timeframe], BarSeries],
        instruments: Mapping[str, InstrumentParameters],
        *,
        execution_timeframe: Timeframe,
        target_rule: TargetRule,
    ) -> None:
        if target_rule not in get_args(TargetRule):
            raise BacktestError(f"règle d'exécution des objectifs inconnue : {target_rule}")
        self.target_rule = target_rule
        self.series = dict(series)
        self.execution_timeframe = execution_timeframe
        self.base = {symbol: s for (symbol, tf), s in self.series.items() if tf == execution_timeframe}
        if not self.base:
            raise BacktestError(f"aucune série dans l'unité d'exécution {execution_timeframe}")
        for symbol in self.base:
            parameters = instruments.get(symbol)
            if parameters is None:
                raise BacktestError(f"paramètres d'instrument absents pour {symbol}")
            if parameters.symbol != symbol:
                raise BacktestError(f"paramètres de {parameters.symbol} donnés pour {symbol}")
        self.instruments = {symbol: instruments[symbol] for symbol in self.base}
        self.data_origins = tuple(sorted({s.data_origin for s in self.base.values()}, key=lambda o: o.value))

    def quotes(self, scenario: ScenarioCosts) -> QuoteSource:
        """Cotation exécutable à ``now`` : offre = clôture de la dernière barre close de l'unité d'exécution, demande =
        offre + spread du scénario. Jamais l'ouverture suivante : l'exécution au marché s'y fait ensuite, et l'écart
        entre clôture et ouverture compte comme glissement. Aucune barre close : aucune cotation."""

        def quote(symbol: str, now: datetime) -> Tick | None:
            series = self.base.get(symbol)
            if series is None:
                return None
            visible = series.visible_count(now)
            if visible == 0:
                return None
            last = series.bars[visible - 1]
            parameters = self.instruments[symbol]
            known = close_time(last)
            return Tick(
                account_ref=last.account_ref,
                symbol=symbol,
                time_msc=int(known.timestamp() * 1000),
                time_utc=known,
                bid=last.close,
                ask=last.close + scenario.spread_points(parameters, last.spread_points) * parameters.point.value,
                flags=0,
                data_origin=last.data_origin,
            )

        return quote

    def run(
        self,
        strategy: BacktestStrategy,
        *,
        scenario: ScenarioCosts,
        sizing: SizingPolicy,
        trading_start: datetime | None = None,
        trading_end: datetime | None = None,
    ) -> RunOutcome:
        for timeframe in strategy.timeframes:
            for symbol in self.base:
                if (symbol, timeframe) not in self.series:
                    raise BacktestError(f"unité {timeframe} demandée par la stratégie et absente pour {symbol}")
        return _Simulation(
            self, strategy, scenario=scenario, sizing=sizing, trading_start=trading_start, trading_end=trading_end
        ).run()


def _floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_FLOOR) * step


def _utc(moment: datetime) -> datetime:
    """``moment`` converti en UTC. Le contrat ``Bar`` refuse tout décalage non nul, mais pas un fuseau autre qu'UTC dont
    le décalage est nul à cet instant : minuit et jour de la semaine se lisent donc sur l'instant converti. Un instant
    sans fuseau est refusé, jamais interprété."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise BacktestError("instant sans fuseau horaire : UTC explicite exigé")
    return moment.astimezone(UTC)


def _mt5_weekday(moment: datetime) -> int:
    return (_utc(moment).weekday() + 1) % 7  # MT5 : 0 = dimanche ; Python : 0 = lundi


def rollover_moments(start: datetime, through: datetime, utc_minute: int) -> tuple[datetime, ...]:
    """Passages des swaps strictement après ``start`` et jusqu'à ``through`` : chaque jour UTC, à ``utc_minute``
    (H-BT-04), en UTC. Les deux bornes sont converties en UTC avant le calcul du minuit ; une durée ajoutée à un instant
    d'un autre fuseau se compterait en heure locale."""
    start, through = _utc(start), _utc(through)
    moment = start.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(minutes=utc_minute)
    if moment <= start:
        moment += _DAY
    moments = []
    while moment <= through:
        moments.append(moment)
        moment += _DAY
    return tuple(moments)


class _Simulation:
    def __init__(
        self,
        engine: BacktestEngine,
        strategy: BacktestStrategy,
        *,
        scenario: ScenarioCosts,
        sizing: SizingPolicy,
        trading_start: datetime | None,
        trading_end: datetime | None,
    ) -> None:
        self.engine = engine
        self.strategy = strategy
        self.ref = strategy.ref
        self.scenario = scenario
        self.quotes = engine.quotes(scenario)
        self.sizing = sizing
        self.trading_start = trading_start
        self.trading_end = trading_end
        self.balance = sizing.initial_capital
        self.peak_equity = self.balance
        self.max_drawdown = ZERO
        self.max_drawdown_fraction = ZERO
        self.next_ticket = 1
        self.positions: dict[int, _Position] = {}
        self.pending: dict[int, _Pending] = {}
        self.queued: dict[str, list[_Queued]] = defaultdict(list)
        self.last_bar: dict[str, Bar] = {}
        self.trades: list[TradeRecord] = []
        self.events: list[OrderEvent] = []
        self.seen_intents: set[UUID] = set()
        self.decisions = 0
        self.first_decision: datetime | None = None
        self.last_decision: datetime | None = None
        self.bars_processed = 0
        # exécutions qui dépendent d'une hypothèse du moteur, jamais d'une observation XM (docs/lab/backtest.md § 6)
        self.execution_counts: Counter[str] = Counter()
        self.limit_counts: Counter[str] = Counter()
        self.after_data_gap = False

    # --- boucle ---------------------------------------------------------------------------------------------------

    def run(self) -> RunOutcome:
        timeline: dict[datetime, list[tuple[str, int]]] = defaultdict(list)
        for symbol, series in self.engine.base.items():
            for index, known in enumerate(series.available):
                timeline[known].append((symbol, index))
        for now in sorted(timeline):
            for symbol, index in sorted(timeline[now]):
                bar = self.engine.base[symbol].bars[index]
                previous = self.last_bar.get(symbol)
                self.after_data_gap = previous is not None and bar.open_time_utc > close_time(previous)
                self._process_bar(symbol, bar)
                self.last_bar[symbol] = bar
                self.bars_processed += 1
            self._mark_equity()
            self._decide(now)
        self._finish()
        gaps = tuple(gap for series in self.engine.base.values() for gap in series.gaps())
        counts = Counter(event.kind for event in self.events)
        return RunOutcome(
            scenario=self.scenario,
            trades=tuple(self.trades),
            events=tuple(self.events),
            gaps=gaps,
            initial_balance=self.sizing.initial_capital,
            final_balance=self.balance,
            max_equity_drawdown=self.max_drawdown,
            max_equity_drawdown_fraction=self.max_drawdown_fraction,
            bars_processed=self.bars_processed,
            decisions=self.decisions,
            first_decision_at=self.first_decision,
            last_decision_at=self.last_decision,
            counts=dict(sorted(counts.items())),
            execution_counts={key: self.execution_counts[key] for key in EXECUTION_COUNTS},
            limit_counts={key: self.limit_counts[key] for key in LIMIT_COUNTS} if self.limit_counts["placed"] else {},
        )

    def _decide(self, now: datetime) -> None:
        view = MarketView(self.engine.series, now, self.quotes)
        actions = self.strategy.on_bar(view, self._book())
        self.decisions += 1
        self.first_decision = self.first_decision or now
        self.last_decision = now
        for action in actions:
            if action.intent_id in self.seen_intents:
                raise BacktestError(f"intention {action.intent_id} rendue deux fois")
            self.seen_intents.add(action.intent_id)
            if action.created_at != now:
                raise LookAheadError(
                    f"intention datée de {action.created_at.isoformat()} rendue à {now.isoformat()} : une intention "
                    "est datée de l'instant de la décision"
                )
            if action.source != self.ref:
                raise BacktestError("intention émise sous une autre référence de stratégie")
            if isinstance(action, TradeIntent):
                self._accept_entry(action, now)
            else:
                self._accept_management(action, now)

    def _book(self) -> BookView:
        positions = tuple(
            PositionView(
                ticket=p.ticket,
                intent_id=p.intent.intent_id,
                symbol=p.intent.symbol,
                side=p.intent.side,
                volume=p.volume,
                entry_price=p.entry_price,
                stop_loss=p.stop_loss,
                take_profit=p.take_profit,
                opened_at=p.opened_at,
            )
            for p in sorted(self.positions.values(), key=lambda p: p.ticket)
        )
        pending = []
        for order in sorted(self.pending.values(), key=lambda o: o.ticket):
            intent = order.intent
            assert intent.entry_price is not None and intent.pending_expires_at is not None  # noqa: S101 (contrat)
            pending.append(
                PendingView(
                    ticket=order.ticket,
                    intent_id=intent.intent_id,
                    symbol=intent.symbol,
                    side=intent.side,
                    order_type=intent.order_type,
                    entry_price=intent.entry_price,
                    stop_loss=intent.stop_loss,
                    take_profit=intent.take_profit,
                    pending_expires_at=intent.pending_expires_at,
                )
            )
        queued = tuple(q.intent_id for items in self.queued.values() for q in items)
        return BookView(positions=positions, pending=tuple(pending), queued_intents=queued)

    # --- intentions -----------------------------------------------------------------------------------------------

    def _event(self, at: datetime, intent_id: UUID, kind: EventKind, symbol: str, detail: str = "") -> None:
        self.events.append(OrderEvent(at=at, intent_id=intent_id, kind=kind, symbol=symbol, detail=detail))

    def _accept_entry(self, intent: TradeIntent, now: datetime) -> None:
        symbol = intent.symbol
        if (intent.account_ref, intent.mode, intent.data_origin) != (
            BACKTEST_ACCOUNT,
            TradingMode.DEMO,
            DataOrigin.SIMULATED,
        ):
            self._event(now, intent.intent_id, "REFUSED_INVALID", symbol, "compte sim-backtest, DEMO, SIMULATED")
            return
        if symbol not in self.engine.instruments:
            self._event(now, intent.intent_id, "REFUSED_INVALID", symbol, "symbole hors du backtest")
            return
        if (self.trading_start is not None and now < self.trading_start) or (
            self.trading_end is not None and now >= self.trading_end
        ):
            self._event(now, intent.intent_id, "REFUSED_OUTSIDE_WINDOW", symbol)
            return
        if intent.order_type is OrderType.MARKET:
            self.queued[symbol].append(_Queued(decided_at=now, entry=intent))
            return
        problem = self._pending_placement_problem(intent)
        if problem:
            self._event(now, intent.intent_id, "REFUSED_STOPS_LEVEL", symbol, problem)
            return
        ticket = self._ticket()
        self.pending[ticket] = _Pending(ticket=ticket, intent=intent)

    def _pending_placement_problem(self, intent: TradeIntent) -> str:
        last = self.last_bar.get(intent.symbol)
        if last is None:
            return "aucun prix connu"
        parameters = self.engine.instruments[intent.symbol]
        point = parameters.point.value
        level = parameters.stops_level_points.value * point
        bid = last.close
        ask = bid + self.scenario.spread_points(parameters, last.spread_points) * point
        entry = intent.entry_price
        assert entry is not None  # noqa: S101 (contrat : ordre en attente)
        valid = {
            (Side.BUY, OrderType.LIMIT): entry <= ask - level,
            (Side.BUY, OrderType.STOP): entry >= ask + level,
            (Side.SELL, OrderType.LIMIT): entry >= bid + level,
            (Side.SELL, OrderType.STOP): entry <= bid - level,
        }[(intent.side, intent.order_type)]
        if not valid:
            return "prix de l'ordre du mauvais côté du marché ou trop proche"
        if abs(entry - intent.stop_loss) < level:
            return "stop trop proche du prix de l'ordre"
        return ""

    def _accept_management(self, intent: ManagementIntent, now: datetime) -> None:
        symbol = intent.symbol
        if (intent.account_ref, intent.mode) != (BACKTEST_ACCOUNT, TradingMode.DEMO):
            self._event(now, intent.intent_id, "REFUSED_INVALID", symbol, "compte sim-backtest, DEMO")
            return
        if intent.action is ManagementAction.CANCEL_PENDING:
            order = self.pending.get(intent.order_ticket or 0)
            if order is None or order.intent.symbol != symbol:
                self._event(now, intent.intent_id, "REFUSED_INVALID", symbol, "ordre en attente inconnu")
                return
            self._drop_pending(order)
            self._event(now, order.intent.intent_id, "CANCELLED", symbol, "annulé par la stratégie")
            return
        position = self.positions.get(intent.position_ticket or 0)
        if position is None or position.intent.symbol != symbol:
            self._event(now, intent.intent_id, "REFUSED_INVALID", symbol, "position inconnue")
            return
        if intent.action is ManagementAction.MOVE_STOP:
            self._move_stop(position, intent, now)
            return
        if intent.action is ManagementAction.PARTIAL_CLOSE:
            problem = self._partial_problem(position, intent.close_volume_lots)
            if problem:
                self._event(now, intent.intent_id, "REFUSED_MIN_VOLUME", symbol, problem)
                return
        self.queued[symbol].append(_Queued(decided_at=now, management=intent))
        self._event(now, intent.intent_id, "CLOSE_QUEUED", symbol)

    def _partial_problem(self, position: _Position, volume: Decimal | None) -> str:
        parameters = self.engine.instruments[position.intent.symbol]
        assert volume is not None  # noqa: S101 (contrat : PARTIAL_CLOSE)
        rounded = _floor_to_step(volume, parameters.volume_step.value)
        if rounded < parameters.volume_min.value:
            return "volume fermé sous le minimum"
        if position.volume - rounded < parameters.volume_min.value:
            return "volume restant sous le minimum"
        return ""

    def _move_stop(self, position: _Position, intent: ManagementIntent, now: datetime) -> None:
        new_stop = intent.new_stop_loss
        assert new_stop is not None  # noqa: S101 (contrat : MOVE_STOP)
        symbol = position.intent.symbol
        buy = position.intent.side is Side.BUY
        if (new_stop <= position.stop_loss) if buy else (new_stop >= position.stop_loss):
            self._event(now, intent.intent_id, "REFUSED_STOP_WIDENING", symbol, "un stop ne s'élargit jamais")
            return
        parameters = self.engine.instruments[symbol]
        point = parameters.point.value
        level = parameters.stops_level_points.value * point
        last = self.last_bar[symbol]
        ask = last.close + self.scenario.spread_points(parameters, last.spread_points) * point
        if (new_stop > last.close - level) if buy else (new_stop < ask + level):
            self._event(now, intent.intent_id, "REFUSED_STOPS_LEVEL", symbol, "stop trop proche ou au-delà du prix")
            return
        position.stop_loss = new_stop
        self._event(now, intent.intent_id, "STOP_MOVED", symbol, str(new_stop))

    def _ticket(self) -> int:
        self.next_ticket += 1
        return self.next_ticket - 1

    # --- barre ----------------------------------------------------------------------------------------------------

    def _process_bar(self, symbol: str, bar: Bar) -> None:
        parameters = self.engine.instruments[symbol]
        point = parameters.point.value
        spread = self.scenario.spread_points(parameters, bar.spread_points) * point
        slip = self.scenario.slippage_points(parameters) * point
        self._run_queue(symbol, bar, spread, slip)
        self._run_pending(symbol, bar, spread, slip)
        for position in sorted(self.positions.values(), key=lambda p: p.ticket):
            if position.intent.symbol == symbol:
                self._check_exits(position, bar, spread, slip)
        end = close_time(bar)
        for position in self.positions.values():
            if position.intent.symbol == symbol:  # exécuté dans la barre : instant inconnu, aucun crédit compté
                self._accrue_swap(position, end, debit_only=position.target_allowed_from == end)

    def _run_queue(self, symbol: str, bar: Bar, spread: Decimal, slip: Decimal) -> None:
        waiting = []
        opening = bar.open_time_utc
        for item in self.queued.pop(symbol, []):
            if item.decided_at > opening:
                waiting.append(item)
                continue
            if opening >= item.expires_at:
                self._event(opening, item.intent_id, "EXPIRED", symbol, "aucune barre avant l'échéance")
                continue
            if item.entry is not None:
                buy = item.entry.side is Side.BUY
                price = bar.open + spread + slip if buy else bar.open - slip
                self._open(item.entry, bar, price, opening, spread=spread, slip=slip, from_pending=False)
                continue
            management = item.management
            assert management is not None  # noqa: S101 (l'un ou l'autre)
            position = self.positions.get(management.position_ticket or 0)
            if position is None:
                self._event(opening, management.intent_id, "EXPIRED", symbol, "position déjà fermée")
                continue
            volume = position.volume
            reason: ExitReason = "CLOSE"
            if management.action is ManagementAction.PARTIAL_CLOSE:
                if self._partial_problem(position, management.close_volume_lots):
                    self._event(opening, management.intent_id, "REFUSED_MIN_VOLUME", symbol, "volume devenu invalide")
                    continue
                assert management.close_volume_lots is not None  # noqa: S101 (vérifié)
                volume = _floor_to_step(management.close_volume_lots, self.engine.instruments[symbol].volume_step.value)
                reason = "PARTIAL_CLOSE"
            buy = position.intent.side is Side.BUY
            price = bar.open - slip if buy else bar.open + spread + slip
            self._close(
                position, price, opening, reason=reason, volume=volume, spread=spread, slip=slip, swap_through=opening
            )
            self._event(opening, management.intent_id, "FILLED", symbol, reason)
        if waiting:
            self.queued[symbol] = waiting

    def _run_pending(self, symbol: str, bar: Bar, spread: Decimal, slip: Decimal) -> None:
        opening = bar.open_time_utc
        for order in sorted(self.pending.values(), key=lambda o: o.ticket):
            intent = order.intent
            if intent.symbol != symbol:
                continue
            assert intent.entry_price is not None and intent.pending_expires_at is not None  # noqa: S101 (contrat)
            if not order.placed:
                if opening >= intent.expires_at:
                    del self.pending[order.ticket]
                    self._event(opening, intent.intent_id, "EXPIRED", symbol, "commande échue avant placement")
                    continue
                order.placed = True
                if intent.order_type is OrderType.LIMIT:
                    self.limit_counts["placed"] += 1
                self._event(opening, intent.intent_id, "PLACED", symbol)
            if opening >= intent.pending_expires_at:
                self._drop_pending(order)
                self._event(opening, intent.intent_id, "EXPIRED", symbol, "ordre en attente échu")
                continue
            if intent.order_type is OrderType.LIMIT:
                price = self._limit_fill_price(order, bar, spread)
            else:
                price = self._stop_fill_price(intent, bar, spread, slip)
            if price is None:
                continue
            if intent.order_type is OrderType.STOP and (
                bar.open + spread > intent.entry_price if intent.side is Side.BUY else bar.open < intent.entry_price
            ):
                self.execution_counts["gap_fills"] += 1  # ouverture au-delà du niveau (H-BT-05)
            del self.pending[order.ticket]
            held = len(self.positions)
            self._open(intent, bar, price, opening, spread=spread, slip=slip, from_pending=True)
            if intent.order_type is OrderType.LIMIT:
                self.limit_counts["filled" if len(self.positions) > held else "refused"] += 1

    def _drop_pending(self, order: _Pending) -> None:
        """Retire un ordre jamais exécuté."""
        del self.pending[order.ticket]
        if order.placed and order.intent.order_type is OrderType.LIMIT:
            self.limit_counts["missed"] += 1
            self.limit_counts["missed_touched"] += order.touched

    def _limit_fill_price(self, order: _Pending, bar: Bar, spread: Decimal) -> Decimal | None:
        """Prix demandé, sans amélioration, si le cours dépasse l'ordre d'un pas de cotation au moins. Un ordre
        seulement touché attend : d'autres étaient peut-être servis avant lui."""
        entry = order.intent.entry_price
        assert entry is not None  # noqa: S101 (contrat)
        beyond = entry - (bar.low + spread) if order.intent.side is Side.BUY else bar.high - entry
        order.touched = order.touched or beyond >= 0
        return entry if beyond >= self.engine.instruments[order.intent.symbol].tick_size.value else None

    @staticmethod
    def _stop_fill_price(intent: TradeIntent, bar: Bar, spread: Decimal, slip: Decimal) -> Decimal | None:
        entry = intent.entry_price
        assert entry is not None  # noqa: S101 (contrat)
        if intent.side is Side.BUY:
            return max(entry, bar.open + spread) + slip if bar.high + spread >= entry else None
        return min(entry, bar.open) - slip if bar.low <= entry else None

    def _check_exits(self, position: _Position, bar: Bar, spread: Decimal, slip: Decimal) -> None:
        buy = position.intent.side is Side.BUY
        stop, target = position.stop_loss, position.take_profit
        stop_hit = bar.low <= stop if buy else bar.high + spread >= stop
        tick = self.engine.instruments[position.intent.symbol].tick_size.value
        needed = tick if self.engine.target_rule == "ONE_TICK_THROUGH" else ZERO
        target_hit = (
            target is not None
            and bar.open_time_utc >= position.target_allowed_from
            and (bar.high - target if buy else target - (bar.low + spread)) >= needed
        )
        end = close_time(bar)
        if stop_hit:
            if bar.open < stop if buy else bar.open + spread > stop:
                self.execution_counts["gap_fills"] += 1  # ouverture au-delà du stop (H-BT-05)
            price = min(stop, bar.open) - slip if buy else max(stop, bar.open + spread) + slip
            self._close(
                position,
                price,
                end,
                reason="STOP",
                volume=position.volume,
                spread=spread,
                slip=slip,
                swap_through=bar.open_time_utc,
            )
        elif target_hit:
            assert target is not None  # noqa: S101 (vérifié)
            self._close(
                position,
                target,
                end,
                reason="TARGET",
                volume=position.volume,
                spread=spread,
                slip=ZERO,
                swap_through=bar.open_time_utc,
            )

    # --- positions ------------------------------------------------------------------------------------------------

    def _open(
        self,
        intent: TradeIntent,
        bar: Bar,
        price: Decimal,
        at: datetime,
        *,
        spread: Decimal,
        slip: Decimal,
        from_pending: bool,
    ) -> None:
        symbol = intent.symbol
        parameters = self.engine.instruments[symbol]
        buy = intent.side is Side.BUY
        stop = intent.stop_loss
        refused = self._entry_problem(intent, price, parameters)
        if refused:
            self._event(at, intent.intent_id, refused[0], symbol, refused[1])
            return
        unit = parameters.money_per_price_unit
        distance = abs(price - stop)
        capital = self.balance
        if self.sizing.sizing_capital_cap is not None:
            capital = min(capital, self.sizing.sizing_capital_cap)
        fraction = min(
            intent.requested_risk_fraction or self.sizing.default_risk_fraction, self.sizing.max_risk_fraction
        )
        step = parameters.volume_step.value
        volume = min(
            _floor_to_step(capital * fraction / (distance * unit), step) if capital > 0 else ZERO,
            _floor_to_step(parameters.volume_max.value, step),
        )
        if volume < parameters.volume_min.value:
            self._event(at, intent.intent_id, "REFUSED_MIN_VOLUME", symbol, f"volume calculé {volume}")
            return
        requested = volume
        liquidity = parameters.liquidity_lots_per_fill
        if liquidity is not None:
            volume = min(volume, _floor_to_step(liquidity.value, step))
            if volume < parameters.volume_min.value:
                self._event(at, intent.intent_id, "REFUSED_LIQUIDITY", symbol, f"liquidité {liquidity.value}")
                return
        margin = price * parameters.margin_rate.value * unit * volume
        used = sum((p.margin for p in self.positions.values()), ZERO)
        if used + margin > self.sizing.max_margin_fraction * self._equity():
            self._event(at, intent.intent_id, "REFUSED_MARGIN", symbol, f"marge {used + margin}")
            return
        ticket = self._ticket()
        market_like = not (from_pending and intent.order_type is OrderType.LIMIT)
        self.positions[ticket] = _Position(
            ticket=ticket,
            intent=intent,
            requested_volume=requested,
            volume=volume,
            partial_fill=volume < requested,
            entry_price=price,
            stop_loss=stop,
            take_profit=intent.take_profit,
            opened_at=at,
            target_allowed_from=close_time(bar) if from_pending else bar.open_time_utc,
            risk_money=distance * unit * volume,
            margin=margin,
            commission=-self.scenario.commission(parameters, volume),
            spread_cost=spread * unit * volume if buy else ZERO,
            slippage_cost=slip * unit * volume if market_like else ZERO,
            swap_until=at,
        )
        kind: EventKind = "PARTIALLY_FILLED" if volume < requested else "FILLED"
        self._event(at, intent.intent_id, kind, symbol, f"{volume} lots à {price}")
        self._count_fill(liquidity_capped=volume < requested)

    def _count_fill(self, *, liquidity_capped: bool = False) -> None:
        if liquidity_capped:
            self.execution_counts["liquidity_capped_fills"] += 1  # liquidité déclarée ou mesurée, jamais observée ici
        if self.after_data_gap:
            self.execution_counts["fills_after_data_gap"] += 1  # première barre après un trou (reprise, manque)

    def _entry_problem(
        self, intent: TradeIntent, price: Decimal, parameters: InstrumentParameters
    ) -> tuple[EventKind, str] | None:
        buy = intent.side is Side.BUY
        stop, target = intent.stop_loss, intent.take_profit
        if price <= 0:
            return "REFUSED_INVALID", "prix d'exécution nul ou négatif"
        if (stop >= price) if buy else (stop <= price):
            return "REFUSED_INVALID", "stop du mauvais côté du prix d'exécution"
        if target is not None and ((target <= price) if buy else (target >= price)):
            return "REFUSED_INVALID", "objectif du mauvais côté du prix d'exécution"
        if abs(price - stop) < parameters.stops_level_points.value * parameters.point.value:
            return "REFUSED_STOPS_LEVEL", "stop plus proche que la distance minimale"
        return None

    def _close(
        self,
        position: _Position,
        price: Decimal,
        at: datetime,
        *,
        reason: ExitReason,
        volume: Decimal,
        spread: Decimal,
        slip: Decimal,
        swap_through: datetime,
    ) -> None:
        symbol = position.intent.symbol
        parameters = self.engine.instruments[symbol]
        unit = parameters.money_per_price_unit
        buy = position.intent.side is Side.BUY
        self._accrue_swap(position, swap_through)
        if at > swap_through:  # sortie dans la barre : un débit de swap y est compté, jamais un crédit (prudence)
            self._accrue_swap(position, at, debit_only=True)
        share = volume / position.volume
        direction = 1 if buy else -1
        record = TradeRecord(
            ticket=position.ticket,
            intent_id=position.intent.intent_id,
            symbol=symbol,
            side=position.intent.side,
            order_type=position.intent.order_type,
            requested_volume=position.requested_volume * share,
            volume=volume,
            partial_fill=position.partial_fill,
            opened_at=position.opened_at,
            entry_price=position.entry_price,
            initial_stop=position.intent.stop_loss,
            take_profit=position.take_profit,
            closed_at=at,
            exit_price=price,
            exit_reason=reason,
            risk_money=position.risk_money * share,
            price_pnl=(price - position.entry_price) * direction * unit * volume,
            spread_cost=position.spread_cost * share + (ZERO if buy else spread * unit * volume),
            slippage_cost=position.slippage_cost * share + slip * unit * volume,
            commission=position.commission * share - self.scenario.commission(parameters, volume),
            swap=position.swap * share,
        )
        self.trades.append(record)
        self._count_fill()
        self.balance += record.net_pnl
        if volume >= position.volume:
            del self.positions[position.ticket]
            return
        keep = 1 - share
        position.volume -= volume
        position.requested_volume *= keep
        position.risk_money *= keep
        position.margin *= keep
        position.commission *= keep
        position.spread_cost *= keep
        position.slippage_cost *= keep
        position.swap *= keep

    def _accrue_swap(self, position: _Position, through: datetime, *, debit_only: bool = False) -> None:
        start = position.swap_until
        if start is None or through <= start:
            return
        parameters = self.engine.instruments[position.intent.symbol]
        points = (
            parameters.swap_long_points.value
            if position.intent.side is Side.BUY
            else parameters.swap_short_points.value
        )
        night = points * parameters.point.value * parameters.money_per_price_unit * position.volume
        if debit_only and night >= 0:
            position.swap_until = through  # crédit non compté, jamais reporté
            return
        triple = int(parameters.swap_triple_weekday.value)
        total = ZERO
        for moment in rollover_moments(start, through, int(parameters.rollover_utc_minute.value)):
            weekday = _mt5_weekday(moment)
            if 1 <= weekday <= 5:  # lundi à vendredi (H-BT-04)
                total += self.scenario.swap(night * (3 if weekday == triple else 1))
        position.swap += total
        position.swap_until = through

    # --- équité et fin ----------------------------------------------------------------------------------------------

    def _floating(self, position: _Position) -> Decimal:
        symbol = position.intent.symbol
        last = self.last_bar.get(symbol)
        if last is None:
            return ZERO
        parameters = self.engine.instruments[symbol]
        unit = parameters.money_per_price_unit
        if position.intent.side is Side.BUY:
            move = last.close - position.entry_price
        else:
            ask = last.close + self.scenario.spread_points(parameters, last.spread_points) * parameters.point.value
            move = position.entry_price - ask
        return move * unit * position.volume + position.commission + position.swap

    def _equity(self) -> Decimal:
        return self.balance + sum((self._floating(p) for p in self.positions.values()), ZERO)

    def _mark_equity(self) -> None:
        equity = self._equity()
        self.peak_equity = max(self.peak_equity, equity)
        drawdown = self.peak_equity - equity
        if drawdown > self.max_drawdown:
            self.max_drawdown = drawdown
            self.max_drawdown_fraction = drawdown / self.peak_equity

    def _finish(self) -> None:
        self.after_data_gap = False  # fin des données : aucune barre exécutée
        for position in sorted(self.positions.values(), key=lambda p: p.ticket):
            symbol = position.intent.symbol
            last = self.last_bar[symbol]
            parameters = self.engine.instruments[symbol]
            point = parameters.point.value
            spread = self.scenario.spread_points(parameters, last.spread_points) * point
            slip = self.scenario.slippage_points(parameters) * point
            buy = position.intent.side is Side.BUY
            price = last.close - slip if buy else last.close + spread + slip
            end = close_time(last)
            self._close(
                position,
                price,
                end,
                reason="END_OF_DATA",
                volume=position.volume,
                spread=spread,
                slip=slip,
                swap_through=end,
            )
        for order in sorted(self.pending.values(), key=lambda o: o.ticket):
            end = close_time(self.last_bar[order.intent.symbol])
            self._event(end, order.intent.intent_id, "CANCELLED", order.intent.symbol, "fin des données")
            self._drop_pending(order)
        for symbol, items in sorted(self.queued.items()):
            end = close_time(self.last_bar[symbol])
            for item in items:
                self._event(end, item.intent_id, "EXPIRED", symbol, "fin des données")
        self.queued.clear()
