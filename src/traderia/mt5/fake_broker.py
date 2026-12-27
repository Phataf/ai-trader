"""Faux terminal MT5 (``FakeBroker``) : implémentation programmable du port courtier, en mémoire, pour les tests
d'intégration et de pannes (docs/TESTING.md §4). Il n'importe pas MetaTrader5 et tourne sous Linux comme sous Windows.

Ce qu'il simule, au plus près de ce que fait le serveur (et non de ce que le système veut) :

- un compte (démo, concours ou réel simulé pour tester les refus ; couverture ou compensation déclarées) et le bouton
  « Algo Trading » du terminal ;
- des symboles aux caractéristiques fournies par le test (aucun nom de symbole ni aucune valeur XM ici) ;
- des prix poussés un à un ou rejoués depuis un fichier CSV de test, l'historique des ticks et les barres agrégées ;
- l'exécution au marché avec glissement, les ordres en attente (limite, stop, échéance), les positions en couverture,
  les stops et objectifs déclenchés par les prix, le stop-out du courtier, les commissions et les swaps nocturnes
  (triple swap au jour déclaré par le symbole, aucun swap les nuits du samedi et du dimanche) ;
- les refus du serveur : volume, remplissage, stops, prix, échéance, marché fermé, marge, trading désactivé (compte,
  programme, terminal, symbole), position close, aucune modification, niveau de gel ;
- des scénarios d'envoi : code de retour imposé, latence, glissement, exécution partielle, réponse perdue après
  exécution, délai dépassé avec ou sans exécution, terminal perdu avant l'appel (``BrokerDisconnectedError``, seul cas
  certain de non-transmission) ou pendant l'appel (issue inconnue) ; déconnexions programmées.

Le faux terminal n'est PAS une reproduction fidèle de XM : ses comportements sont ceux documentés de MT5 et des choix
de simulation nommés ``H-FAKE-*`` dans ``docs/runbook/xm-facts.md``, à confirmer en démo avant d'être tenus pour vrais.

Simplifications assumées (chacune à confronter à la démo, puis à transformer en scénario si elle diffère) : les
positions sont toujours tenues en couverture, même si le compte se déclare en compensation (seule la photographie du
compte compte alors : le système refuse ce mode, H-ACC-01) ; une exécution partielle annule le reste, quelle que soit
la politique IOC ou RETURN ; en exécution instantanée, une demande s'exécute au prix de son arrivée si l'écart avec le
prix demandé le permet, et un prix devenu meilleur au-delà de cet écart est refusé aussi (``H-FAKE-06``) ; le mode sur
demande n'est pas simulé ; la marge d'un ordre en attente n'est contrôlée qu'à son déclenchement ; la marge par lot
et la valeur du tick sont fixes, fournies par le test.

Les données servies portent la provenance ``SIMULATED`` : rien de ce qui sort d'ici n'est une mesure XM. Aucune
méthode ne modifie le solde, ne dépose, ne retire ni ne transfère de fonds (règle absolue 1) : le solde ne bouge que
par les transactions de trading. Le mot de passe passé à ``connect`` n'est ni lu ni conservé.
"""

from __future__ import annotations

import csv
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Final

from traderia.core.contracts.enums import DataOrigin, Side
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import (
    CHECK_OK,
    TIMEFRAME_SECONDS,
    BarColumns,
    BrokerAccountInfo,
    BrokerCheckResult,
    BrokerConnectionError,
    BrokerDeal,
    BrokerDisconnectedError,
    BrokerError,
    BrokerOrder,
    BrokerOrderType,
    BrokerOutcomeUnknownError,
    BrokerPosition,
    BrokerRequest,
    BrokerSymbolError,
    BrokerSymbolInfo,
    BrokerTerminalInfo,
    BrokerTick,
    BrokerTradeResult,
    Clock,
    DealEntryRaw,
    DealReasonRaw,
    DealTypeRaw,
    FillingPolicy,
    OrderState,
    SecretValue,
    SwapMode,
    SymbolTradeMode,
    TickColumns,
    TimePolicy,
    TradeAction,
    TradeRetcode,
)

MONEY: Final = Decimal("0.01")
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_MS: Final = timedelta(milliseconds=1)
_FILLING_FLAG: Final = {FillingPolicy.FOK: 1, FillingPolicy.IOC: 2, FillingPolicy.BOC: 4}
_EXPIRATION_FLAG: Final = {TimePolicy.GTC: 1, TimePolicy.DAY: 2, TimePolicy.SPECIFIED: 4, TimePolicy.SPECIFIED_DAY: 8}
_EXECUTION_INSTANT: Final = 1
_EXECUTION_MARKET: Final = 2
_SUPPORTED_SWAP_MODES: Final = frozenset({SwapMode.DISABLED, SwapMode.POINTS, SwapMode.CURRENCY_DEPOSIT})
_MT5_SATURDAY: Final = 6
_MT5_SUNDAY: Final = 0


class FakeBrokerConfigError(ValueError):
    """Configuration du faux terminal incohérente (erreur du test, pas du système)."""


def _money(value: Decimal) -> Decimal:
    return value.quantize(MONEY, rounding=ROUND_HALF_UP)


def _mt5_weekday(day: date) -> int:
    """``ENUM_DAY_OF_WEEK`` : dimanche = 0 ... samedi = 6."""
    return (day.weekday() + 1) % 7


# --------------------------------------------------------------------------------------------------------- scénarios


@dataclass(frozen=True, slots=True)
class ForceRetcode:
    """Le serveur répond ce code sans rien exécuter (requote, prix changé, trop de requêtes, refus...)."""

    retcode: int
    comment: str = "scripted"


@dataclass(frozen=True, slots=True)
class Latency:
    """Délai de réponse : appelle le crochet de latence (par exemple ``FixedClock.advance``) et le rapporte."""

    ms: int


@dataclass(frozen=True, slots=True)
class Slippage:
    """Glissement défavorable, en points, à l'exécution au marché."""

    points: int


@dataclass(frozen=True, slots=True)
class PartialFill:
    """Seul ce volume est exécuté ; le reste est annulé. Sous FOK, la demande est refusée entière."""

    volume: Decimal


@dataclass(frozen=True, slots=True)
class LoseResponse:
    """La demande est exécutée, puis la réponse se perd : ``BrokerOutcomeUnknownError``."""


@dataclass(frozen=True, slots=True)
class Timeout:
    """Le serveur répond ``TIMEOUT`` ; la demande a été exécutée ou non selon ``executed``."""

    executed: bool = False


@dataclass(frozen=True, slots=True)
class RefusalAfterExecution:
    """Refus accompagné d'une exécution (texte n° 11) : le serveur exécute la demande, puis répond ce code. Sert à
    prouver hors ligne qu'un code ambigu n'est jamais pris pour un refus certain. Ne prouve rien sur XM."""

    retcode: int
    comment: str = "scripted"


@dataclass(frozen=True, slots=True)
class DisconnectBeforeSend:
    """Le terminal est perdu, et cela est constaté avant tout appel : rien n'est transmis,
    ``BrokerDisconnectedError`` (seul cas où « rien transmis » est certain)."""


@dataclass(frozen=True, slots=True)
class DisconnectDuringSend:
    """Le terminal est perdu pendant l'appel : la demande a été exécutée ou non selon ``executed``, et l'appelant ne
    peut pas le savoir : ``BrokerOutcomeUnknownError`` dans les deux cas."""

    executed: bool


SendStep = (
    ForceRetcode
    | Latency
    | Slippage
    | PartialFill
    | LoseResponse
    | Timeout
    | DisconnectBeforeSend
    | DisconnectDuringSend
    | RefusalAfterExecution
)


# ------------------------------------------------------------------------------------------------------ configuration


@dataclass(frozen=True, slots=True, kw_only=True)
class FakeSession:
    """Séance de trading en heure du serveur : jour MT5 (dimanche = 0), minutes depuis minuit, fin exclue."""

    day: int
    start_minute: int
    end_minute: int

    def __post_init__(self) -> None:
        if not (0 <= self.day <= _MT5_SATURDAY and 0 <= self.start_minute < self.end_minute <= 1440):
            raise FakeBrokerConfigError("séance invalide")


@dataclass(frozen=True, slots=True, kw_only=True)
class FakeSymbol:
    """Symbole du faux terminal. ``trade_sessions`` absent : marché toujours ouvert. ``return_filling_allowed`` absent :
    RETURN permis sauf en exécution au marché (hypothèse H-SYM-02, à confirmer en démo). ``price_required`` : en
    exécution instantanée, une demande sans prix est refusée ; sinon elle s'exécute sans aucun plafond."""

    info: BrokerSymbolInfo
    margin_per_lot: Decimal
    commission_per_lot: Decimal = Decimal(0)
    trade_sessions: tuple[FakeSession, ...] | None = None
    return_filling_allowed: bool | None = None
    price_required: bool = False

    def __post_init__(self) -> None:
        if self.margin_per_lot < 0 or self.commission_per_lot < 0:
            raise FakeBrokerConfigError("marge et commission positives ou nulles")
        try:
            mode = SwapMode(self.info.swap_mode)
        except ValueError as exc:
            raise FakeBrokerConfigError("mode de swap inconnu") from exc
        if mode not in _SUPPORTED_SWAP_MODES:
            raise FakeBrokerConfigError("mode de swap non simulé")

    @property
    def name(self) -> str:
        return self.info.name


@dataclass(frozen=True, slots=True, kw_only=True)
class FakeAccount:
    """Compte du faux terminal. ``trade_mode_raw`` : 0 démo, 1 concours, 2 réel (simulé, pour tester les refus)."""

    login: int
    server: str
    balance: Decimal
    currency: str = "USD"
    leverage: int = 100
    trade_mode_raw: int = 0
    margin_mode_raw: int = 2
    trade_allowed: bool = True
    trade_expert: bool = True
    margin_so_call_pct: Decimal = Decimal(100)
    margin_so_so_pct: Decimal = Decimal(50)
    limit_orders: int = 200


# ------------------------------------------------------------------------------------------------------- état interne


@dataclass(slots=True, kw_only=True)
class _Position:
    ticket: int
    identifier: int  # ordre d'ouverture ; ne change jamais, contrairement au ticket
    symbol: str
    side: Side
    volume: Decimal
    open_price: Decimal
    stop_loss: Decimal | None
    take_profit: Decimal | None
    open_time_msc: int
    magic: int
    comment: str
    swap: Decimal
    reason: DealReasonRaw


@dataclass(slots=True, kw_only=True)
class _Order:
    ticket: int
    symbol: str
    order_type: BrokerOrderType
    state: OrderState
    volume_initial: Decimal
    volume_current: Decimal
    price_open: Decimal
    stop_loss: Decimal | None
    take_profit: Decimal | None
    setup_time_msc: int
    done_time_msc: int | None
    time_policy: TimePolicy
    expiration: int | None
    filling: FillingPolicy
    magic: int
    comment: str
    position_ticket: int | None
    reason: DealReasonRaw

    def frozen(self) -> BrokerOrder:
        return BrokerOrder(
            ticket=self.ticket,
            symbol=self.symbol,
            order_type=self.order_type,
            state=self.state,
            volume_initial=self.volume_initial,
            volume_current=self.volume_current,
            price_open=self.price_open,
            stop_loss=self.stop_loss,
            take_profit=self.take_profit,
            setup_time_msc=self.setup_time_msc,
            done_time_msc=self.done_time_msc,
            time_policy=self.time_policy,
            expiration=self.expiration,
            filling=self.filling,
            magic=self.magic,
            comment=self.comment,
            position_ticket=self.position_ticket,
            reason_raw=int(self.reason),
        )


@dataclass(slots=True)
class _Plan:
    """Scénario appliqué à un envoi."""

    latency_ms: int = 0
    disconnect: bool = False
    forced: ForceRetcode | None = None
    slippage_points: int = 0
    partial: Decimal | None = None
    lose_response: bool = False
    timeout: Timeout | None = None
    during: DisconnectDuringSend | None = None
    after: RefusalAfterExecution | None = None


class _Refusal(Exception):  # noqa: N818 - signal interne, jamais propagé hors du faux terminal
    def __init__(self, retcode: TradeRetcode, comment: str) -> None:
        super().__init__(comment)
        self.retcode = retcode
        self.comment = comment


def read_tick_csv(path: Path) -> list[tuple[int, Decimal, Decimal]]:
    """Lit un fichier de ticks de test (en-tête ``time_msc,bid,ask``), pour ``FakeBroker.replay``."""
    with path.open(encoding="utf-8", newline="") as handle:
        return [(int(row["time_msc"]), Decimal(row["bid"]), Decimal(row["ask"])) for row in csv.DictReader(handle)]


# ---------------------------------------------------------------------------------------------------- faux terminal


class FakeBroker:
    """Faux terminal MT5. Voir le docstring du module pour le périmètre et les simplifications."""

    def __init__(
        self,
        *,
        clock: Clock,
        account: FakeAccount,
        symbols: Iterable[FakeSymbol],
        server_offset_seconds: int = 0,
        algo_trading_enabled: bool = True,
        comment_max_length: int = 31,
        terminal_build: int = 5000,
        latency_hook: Callable[[int], None] | None = None,
        first_order_ticket: int = 1000,
        first_deal_ticket: int = 2_000_000,
    ) -> None:
        self._clock = clock
        self._account = account
        self._balance = account.balance
        self._symbols: dict[str, FakeSymbol] = {}
        for symbol in symbols:
            if symbol.name in self._symbols:
                raise FakeBrokerConfigError("symbole en double")
            self._symbols[symbol.name] = symbol
        self._offset_ms = server_offset_seconds * 1000
        self._algo_trading = algo_trading_enabled
        self._comment_max = comment_max_length
        self._build = terminal_build
        self._latency_hook = latency_hook
        self._next_order = first_order_ticket
        self._next_deal = first_deal_ticket
        self._terminal_running = True
        self._session_open = False
        self._server_link = True
        self._refuse_connect = False
        self._scheduled_losses: list[tuple[int, str]] = []
        self._send_script: deque[tuple[SendStep, ...]] = deque()
        self._ticks: dict[str, list[BrokerTick]] = {name: [] for name in self._symbols}
        self._positions: dict[int, _Position] = {}
        self._orders: dict[int, _Order] = {}
        self._history_orders: list[_Order] = []
        self._deals: list[BrokerDeal] = []
        self._last_server_day = self._server_day(self._server_msc())
        self.send_count = 0

    # ------------------------------------------------------------------------------------------ pilotage des tests

    def script_send(self, *steps: SendStep) -> None:
        """Programme le prochain envoi non encore programmé (un appel = un envoi)."""
        if any(isinstance(s, ForceRetcode) and s.retcode in (TradeRetcode.DONE, TradeRetcode.PLACED) for s in steps):
            raise FakeBrokerConfigError("un code imposé ne simule qu'un refus")
        self._send_script.append(steps)

    def push_tick(self, symbol: str, bid: Decimal, ask: Decimal, *, time_msc: int | None = None) -> BrokerTick:
        """Nouveau prix : historique, déclenchements (ordres en attente, stops, objectifs) et stop-out."""
        self._spec(symbol)
        if ask < bid or bid <= 0:
            raise FakeBrokerConfigError("tick incohérent")
        stamp = self._server_msc() if time_msc is None else time_msc
        history = self._ticks[symbol]
        if history and stamp < history[-1].time_msc:
            raise FakeBrokerConfigError("ticks dans le désordre")
        tick = BrokerTick(time_msc=stamp, bid=bid, ask=ask, flags=6)
        history.append(tick)
        self._process_time()
        self._on_price(symbol)
        return tick

    def replay(self, symbol: str, rows: Iterable[tuple[int, Decimal, Decimal]]) -> int:
        """Rejoue des ticks horodatés (par exemple ``read_tick_csv``) ; rend leur nombre."""
        count = 0
        for time_msc, bid, ask in rows:
            self.push_tick(symbol, bid, ask, time_msc=time_msc)
            count += 1
        return count

    def sync(self) -> None:
        """Applique les événements datés échus (déconnexions programmées, échéances, swaps) sans nouveau prix."""
        self._process_time()

    def lose_terminal(self) -> None:
        """Le terminal ne répond plus : tout appel lève ``BrokerDisconnectedError`` jusqu'à ``connect``."""
        self._terminal_running = False

    def lose_server_link(self) -> None:
        """Le terminal répond mais n'est plus relié au serveur : envois refusés (``CONNECTION``), données figées."""
        self._server_link = False

    def restore_server_link(self) -> None:
        self._server_link = True

    def disconnect_at(self, server_time: int, *, kind: str = "terminal") -> None:
        """Programme une perte (``terminal`` ou ``server_link``) à l'heure du serveur donnée, en secondes."""
        if kind not in ("terminal", "server_link"):
            raise FakeBrokerConfigError("perte : terminal ou server_link")
        self._scheduled_losses.append((server_time * 1000, kind))

    def refuse_connections(self, refuse: bool = True) -> None:
        self._refuse_connect = refuse

    def set_algo_trading(self, enabled: bool) -> None:
        """Bouton « Algo Trading » du terminal."""
        self._algo_trading = enabled

    def set_account_permissions(self, *, trade_allowed: bool, trade_expert: bool) -> None:
        """Droits de trading du compte, tels que le courtier les rapporte (le solde n'est jamais modifiable)."""
        self._account = replace(self._account, trade_allowed=trade_allowed, trade_expert=trade_expert)

    def set_symbol(self, symbol: FakeSymbol) -> None:
        """Remplace les caractéristiques d'un symbole (changement de spécification chez le courtier)."""
        self._spec(symbol.name)
        self._symbols[symbol.name] = symbol

    def inject_position(
        self,
        symbol: str,
        side: Side,
        volume: Decimal,
        *,
        stop_loss: Decimal | None = None,
        take_profit: Decimal | None = None,
        magic: int = 0,
        comment: str = "",
        reason: DealReasonRaw = DealReasonRaw.CLIENT,
    ) -> int:
        """Position ouverte hors du système (le propriétaire depuis le terminal, par exemple), au prix courant, sans
        aucun contrôle : sert à tester la découverte d'une position sans stop ou d'une origine manuelle."""
        tick = self._require_tick(symbol)
        price = tick.ask if side is Side.BUY else tick.bid
        order_type = BrokerOrderType.BUY if side is Side.BUY else BrokerOrderType.SELL
        order = self._new_order(
            symbol=symbol,
            order_type=order_type,
            volume=volume,
            price=price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            magic=magic,
            comment=comment,
            filling=FillingPolicy.FOK,
            reason=reason,
        )
        return self._open_position(order, volume, price, reason)

    # ---------------------------------------------------------------------------------------------- port : session

    @property
    def data_origin(self) -> DataOrigin:
        return DataOrigin.SIMULATED

    def connect(self, login: int, server: str, password: SecretValue) -> None:
        if not isinstance(password, SecretValue):
            raise TypeError("mot de passe : SecretValue obligatoire")
        if self._refuse_connect:
            raise BrokerConnectionError("terminal injoignable")
        if login != self._account.login or server != self._account.server:
            raise BrokerConnectionError("compte ou serveur refusé")
        self._terminal_running = True
        self._server_link = True
        self._session_open = True

    def disconnect(self) -> None:
        self._session_open = False

    def account_info(self) -> BrokerAccountInfo:
        self._require_session()
        equity = self._equity()
        margin = self._used_margin()
        acc = self._account
        return BrokerAccountInfo(
            login=acc.login,
            server=acc.server,
            currency=acc.currency,
            leverage=acc.leverage,
            trade_mode_raw=acc.trade_mode_raw,
            margin_mode_raw=acc.margin_mode_raw,
            balance=self._balance,
            equity=equity,
            margin=margin,
            free_margin=equity - margin,
            margin_level_pct=_money(equity / margin * 100) if margin > 0 else None,
            margin_so_call_pct=acc.margin_so_call_pct,
            margin_so_so_pct=acc.margin_so_so_pct,
            trade_allowed=acc.trade_allowed,
            trade_expert=acc.trade_expert,
            limit_orders=acc.limit_orders,
        )

    def terminal_info(self) -> BrokerTerminalInfo:
        self._require_session()
        return BrokerTerminalInfo(connected=self._server_link, trade_allowed=self._algo_trading, build=self._build)

    # ------------------------------------------------------------------------------------------------ port : marché

    def server_time(self) -> int:
        self._require_session()
        return self._server_msc() // 1000

    def symbol_names(self) -> tuple[str, ...]:
        self._require_session()
        return tuple(self._symbols)

    def symbol_info(self, symbol: str) -> BrokerSymbolInfo:
        self._require_session()
        info = self._spec(symbol).info
        history = self._ticks[symbol]
        if history:
            info = replace(info, spread_points=self._spread_points(symbol, history[-1]))
        return info

    def last_tick(self, symbol: str) -> BrokerTick:
        self._require_session()
        return self._require_tick(symbol)

    def ticks_range(self, symbol: str, start_msc: int, end_msc: int) -> TickColumns:
        self._require_session()
        self._spec(symbol)
        selected = [t for t in self._ticks[symbol] if start_msc <= t.time_msc < end_msc]
        return TickColumns(
            time_msc=tuple(t.time_msc for t in selected),
            bid=tuple(t.bid for t in selected),
            ask=tuple(t.ask for t in selected),
            flags=tuple(t.flags for t in selected),
        )

    def bars_range(self, symbol: str, timeframe: Timeframe, start: int, end: int) -> BarColumns:
        """Barres agrégées depuis les ticks (prix bid, comme MT5) ; spread minimal de la barre."""
        self._require_session()
        self._spec(symbol)
        step = TIMEFRAME_SECONDS[timeframe]
        buckets: dict[int, list[BrokerTick]] = {}
        for tick in self._ticks[symbol]:
            second = tick.time_msc // 1000
            if start <= second < end:
                buckets.setdefault(second - second % step, []).append(tick)
        times = sorted(buckets)
        return BarColumns(
            open_time=tuple(times),
            open=tuple(buckets[t][0].bid for t in times),
            high=tuple(max(k.bid for k in buckets[t]) for t in times),
            low=tuple(min(k.bid for k in buckets[t]) for t in times),
            close=tuple(buckets[t][-1].bid for t in times),
            tick_volume=tuple(len(buckets[t]) for t in times),
            spread_points=tuple(min(self._spread_points(symbol, k) for k in buckets[t]) for t in times),
            real_volume=tuple(0 for _ in times),
        )

    def calc_margin(self, order_type: BrokerOrderType, symbol: str, volume: Decimal, price: Decimal) -> Decimal:
        self._require_session()
        return _money(self._spec(symbol).margin_per_lot * volume)

    # ------------------------------------------------------------------------------------- port : positions, ordres

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        self._require_session()
        return tuple(
            self._frozen_position(p)
            for p in self._positions.values()
            if _matches(item=(p.symbol, p.magic, p.comment), symbol=symbol, magic=magic, comment=comment)
        )

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        self._require_session()
        return tuple(
            o.frozen()
            for o in self._orders.values()
            if _matches(item=(o.symbol, o.magic, o.comment), symbol=symbol, magic=magic, comment=comment)
        )

    def history_orders(
        self, start: int, end: int, *, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        self._require_session()
        return tuple(
            o.frozen()
            for o in self._history_orders
            if o.done_time_msc is not None
            and start * 1000 <= o.done_time_msc < end * 1000
            and _matches(item=(o.symbol, o.magic, o.comment), symbol=None, magic=magic, comment=comment)
        )

    def history_deals(
        self,
        start: int,
        end: int,
        *,
        magic: int | None = None,
        comment: str | None = None,
        position_ticket: int | None = None,
    ) -> tuple[BrokerDeal, ...]:
        self._require_session()
        return tuple(
            d
            for d in self._deals
            if start * 1000 <= d.time_msc < end * 1000
            and _matches(item=(d.symbol, d.magic, d.comment), symbol=None, magic=magic, comment=comment)
            and (position_ticket is None or d.position_ticket == position_ticket)
        )

    # ---------------------------------------------------------------------------------------- port : vérification

    def check(self, request: BrokerRequest) -> BrokerCheckResult:
        self._require_session()
        required = Decimal(0)
        try:
            required = self._validate(request)
        except _Refusal as refusal:
            return BrokerCheckResult(
                retcode=int(refusal.retcode),
                comment=refusal.comment,
                margin=required,
                margin_free_after=self._free_margin(),
            )
        return BrokerCheckResult(
            retcode=CHECK_OK, comment="Done", margin=required, margin_free_after=self._free_margin() - required
        )

    # ----------------------------------------------------------------------------------------------- port : envoi

    def send(self, request: BrokerRequest) -> BrokerTradeResult:
        self._require_session()
        self.send_count += 1
        plan = self._next_plan()
        if plan.latency_ms and self._latency_hook is not None:
            self._latency_hook(plan.latency_ms)
        if plan.disconnect:
            self._terminal_running = False
            raise BrokerDisconnectedError("terminal perdu avant transmission")
        if plan.during is not None and not plan.during.executed:
            self._terminal_running = False
            raise BrokerOutcomeUnknownError("terminal perdu pendant l'envoi")
        if plan.forced is not None:
            return self._result(plan.forced.retcode, plan.forced.comment, plan)
        if plan.timeout is not None and not plan.timeout.executed:
            return self._result(TradeRetcode.TIMEOUT, "Request timed out", plan)
        try:
            self._validate(request)
            result = self._execute(request, plan)
        except _Refusal as refusal:
            return self._result(refusal.retcode, refusal.comment, plan)
        if plan.during is not None:
            self._terminal_running = False
            raise BrokerOutcomeUnknownError("terminal perdu pendant l'envoi")
        if plan.lose_response:
            raise BrokerOutcomeUnknownError("réponse perdue après transmission")
        if plan.timeout is not None:
            return self._result(TradeRetcode.TIMEOUT, "Request timed out", plan)
        if plan.after is not None:
            return self._result(plan.after.retcode, plan.after.comment, plan)
        return result

    # ------------------------------------------------------------------------------------------------ validation

    def _validate(self, request: BrokerRequest) -> Decimal:
        """Lève ``_Refusal`` au premier motif de refus du serveur ; rend la marge exigée."""
        if not self._server_link:
            raise _Refusal(TradeRetcode.CONNECTION, "No connection")
        if not self._algo_trading:
            raise _Refusal(TradeRetcode.CLIENT_DISABLES_AT, "AutoTrading disabled by client")
        if not self._account.trade_expert:
            raise _Refusal(TradeRetcode.SERVER_DISABLES_AT, "AutoTrading disabled by server")
        if not self._account.trade_allowed:
            raise _Refusal(TradeRetcode.TRADE_DISABLED, "Trade disabled")
        if request.symbol not in self._symbols:
            raise _Refusal(TradeRetcode.INVALID, "Invalid request")
        match request.action:
            case TradeAction.DEAL if request.position_ticket is None:
                return self._validate_open(request)
            case TradeAction.DEAL:
                self._validate_close(request)
            case TradeAction.PENDING:
                self._validate_pending(request)
            case TradeAction.SLTP:
                self._validate_sltp(request)
            case TradeAction.REMOVE:
                self._validate_remove(request)
        return Decimal(0)

    def _validate_open(self, request: BrokerRequest) -> Decimal:
        spec = self._spec(request.symbol)
        assert request.order_type is not None and request.volume is not None  # noqa: S101 - garanti par BrokerRequest
        side = request.order_type.side
        self._check_symbol_trade_mode(spec, side)
        self._check_market_open(spec)
        tick = self._tick_or_refusal(request.symbol)
        self._check_price_given(spec, request.price)
        self._check_volume(spec, request.volume)
        self._check_filling(spec, request.filling)
        reference = tick.bid if side is Side.BUY else tick.ask
        self._check_stops(spec, side, reference, request.stop_loss, request.take_profit)
        self._check_limit_orders()
        required = _money(spec.margin_per_lot * request.volume)
        if self._free_margin() - required < 0:
            raise _Refusal(TradeRetcode.NO_MONEY, "No money")
        return required

    def _validate_close(self, request: BrokerRequest) -> None:
        spec = self._spec(request.symbol)
        assert request.order_type is not None and request.volume is not None  # noqa: S101 - garanti par BrokerRequest
        position = self._positions.get(request.position_ticket or 0)
        if position is None:
            raise _Refusal(TradeRetcode.POSITION_CLOSED, "Position doesn't exist")
        if position.symbol != request.symbol or request.order_type.side is position.side:
            raise _Refusal(TradeRetcode.INVALID, "Invalid request")
        if spec.info.trade_mode == SymbolTradeMode.DISABLED:
            raise _Refusal(TradeRetcode.TRADE_DISABLED, "Trade disabled")
        self._check_market_open(spec)
        self._tick_or_refusal(request.symbol)
        self._check_price_given(spec, request.price)
        if request.volume > position.volume:
            raise _Refusal(TradeRetcode.INVALID_CLOSE_VOLUME, "Invalid close volume")
        if request.volume % spec.info.volume_step != 0:
            raise _Refusal(TradeRetcode.INVALID_VOLUME, "Invalid volume")
        self._check_filling(spec, request.filling)

    def _validate_pending(self, request: BrokerRequest) -> None:
        spec = self._spec(request.symbol)
        assert request.order_type is not None and request.volume is not None  # noqa: S101 - garanti par BrokerRequest
        assert request.price is not None  # noqa: S101 - garanti par BrokerRequest
        side = request.order_type.side
        self._check_symbol_trade_mode(spec, side)
        self._check_market_open(spec)
        tick = self._tick_or_refusal(request.symbol)
        self._check_volume(spec, request.volume)
        self._check_expiration(spec, request)
        distance = spec.info.point * spec.info.stops_level_points
        price = request.price
        valid = {
            BrokerOrderType.BUY_LIMIT: price < tick.ask and price <= tick.ask - distance,
            BrokerOrderType.BUY_STOP: price > tick.ask and price >= tick.ask + distance,
            BrokerOrderType.SELL_LIMIT: price > tick.bid and price >= tick.bid + distance,
            BrokerOrderType.SELL_STOP: price < tick.bid and price <= tick.bid - distance,
        }[request.order_type]
        if not valid:
            raise _Refusal(TradeRetcode.INVALID_PRICE, "Invalid price")
        self._check_stops(spec, side, price, request.stop_loss, request.take_profit)
        self._check_limit_orders()

    def _validate_sltp(self, request: BrokerRequest) -> None:
        position = self._positions.get(request.position_ticket or 0)
        if position is None or position.symbol != request.symbol:
            raise _Refusal(TradeRetcode.POSITION_CLOSED, "Position doesn't exist")
        spec = self._spec(request.symbol)
        self._check_market_open(spec)
        tick = self._tick_or_refusal(request.symbol)
        if request.stop_loss == position.stop_loss and request.take_profit == position.take_profit:
            raise _Refusal(TradeRetcode.NO_CHANGES, "No changes")
        reference = tick.bid if position.side is Side.BUY else tick.ask
        freeze = spec.info.point * spec.info.freeze_level_points
        for level in (position.stop_loss, position.take_profit):
            if freeze > 0 and level is not None and abs(reference - level) <= freeze:
                raise _Refusal(TradeRetcode.FROZEN, "Frozen")
        self._check_stops(spec, position.side, reference, request.stop_loss, request.take_profit)

    def _validate_remove(self, request: BrokerRequest) -> None:
        order = self._orders.get(request.order_ticket or 0)
        if order is None or order.symbol != request.symbol:
            raise _Refusal(TradeRetcode.INVALID_ORDER, "Invalid order")
        self._check_market_open(self._spec(request.symbol))

    @staticmethod
    def _check_symbol_trade_mode(spec: FakeSymbol, side: Side) -> None:
        mode = spec.info.trade_mode
        if mode == SymbolTradeMode.DISABLED:
            raise _Refusal(TradeRetcode.TRADE_DISABLED, "Trade disabled")
        if mode == SymbolTradeMode.CLOSEONLY:
            raise _Refusal(TradeRetcode.CLOSE_ONLY, "Close only")
        if mode == SymbolTradeMode.LONGONLY and side is Side.SELL:
            raise _Refusal(TradeRetcode.LONG_ONLY, "Long only")
        if mode == SymbolTradeMode.SHORTONLY and side is Side.BUY:
            raise _Refusal(TradeRetcode.SHORT_ONLY, "Short only")

    def _check_market_open(self, spec: FakeSymbol) -> None:
        if not self._market_open(spec, self._server_msc()):
            raise _Refusal(TradeRetcode.MARKET_CLOSED, "Market closed")

    @staticmethod
    def _check_price_given(spec: FakeSymbol, price: Decimal | None) -> None:
        if spec.price_required and spec.info.execution_mode_raw == _EXECUTION_INSTANT and price is None:
            raise _Refusal(TradeRetcode.INVALID_PRICE, "Invalid price")

    @staticmethod
    def _check_volume(spec: FakeSymbol, volume: Decimal) -> None:
        info = spec.info
        if volume < info.volume_min or volume > info.volume_max or volume % info.volume_step != 0:
            raise _Refusal(TradeRetcode.INVALID_VOLUME, "Invalid volume")

    @staticmethod
    def _check_filling(spec: FakeSymbol, filling: FillingPolicy) -> None:
        if filling is FillingPolicy.RETURN:
            allowed = spec.return_filling_allowed
            if allowed is None:
                allowed = spec.info.execution_mode_raw != _EXECUTION_MARKET
        else:
            allowed = bool(spec.info.filling_flags_raw & _FILLING_FLAG[filling])
        if not allowed:
            raise _Refusal(TradeRetcode.INVALID_FILL, "Unsupported filling mode")

    def _check_expiration(self, spec: FakeSymbol, request: BrokerRequest) -> None:
        if not spec.info.expiration_flags_raw & _EXPIRATION_FLAG[request.time_policy]:
            raise _Refusal(TradeRetcode.INVALID_EXPIRATION, "Invalid expiration")
        if request.expiration is not None and request.expiration * 1000 <= self._server_msc():
            raise _Refusal(TradeRetcode.INVALID_EXPIRATION, "Invalid expiration")

    @staticmethod
    def _check_stops(
        spec: FakeSymbol, side: Side, reference: Decimal, stop_loss: Decimal | None, take_profit: Decimal | None
    ) -> None:
        """Stop et objectif du bon côté du prix de référence, à la distance minimale du symbole au moins."""
        distance = spec.info.point * spec.info.stops_level_points
        if side is Side.BUY:
            bad_sl = stop_loss is not None and not (stop_loss < reference and stop_loss <= reference - distance)
            bad_tp = take_profit is not None and not (take_profit > reference and take_profit >= reference + distance)
        else:
            bad_sl = stop_loss is not None and not (stop_loss > reference and stop_loss >= reference + distance)
            bad_tp = take_profit is not None and not (take_profit < reference and take_profit <= reference - distance)
        if bad_sl or bad_tp:
            raise _Refusal(TradeRetcode.INVALID_STOPS, "Invalid stops")

    def _check_limit_orders(self) -> None:
        if len(self._positions) + len(self._orders) >= self._account.limit_orders:
            raise _Refusal(TradeRetcode.LIMIT_ORDERS, "Limit orders")

    # -------------------------------------------------------------------------------------------------- exécution

    def _execute(self, request: BrokerRequest, plan: _Plan) -> BrokerTradeResult:
        match request.action:
            case TradeAction.DEAL:
                return self._execute_deal(request, plan)
            case TradeAction.PENDING:
                return self._execute_pending(request, plan)
            case TradeAction.SLTP:
                position = self._positions[request.position_ticket or 0]
                position.stop_loss = request.stop_loss
                position.take_profit = request.take_profit
                return self._result(TradeRetcode.DONE, "Request executed", plan)
            case TradeAction.REMOVE:
                order = self._orders.pop(request.order_ticket or 0)
                self._finish_order(order, OrderState.CANCELED)
                return self._result(TradeRetcode.DONE, "Request executed", plan, order_ticket=order.ticket)

    def _execute_deal(self, request: BrokerRequest, plan: _Plan) -> BrokerTradeResult:
        assert request.order_type is not None and request.volume is not None  # noqa: S101 - garanti par BrokerRequest
        spec = self._spec(request.symbol)
        tick = self._require_tick(request.symbol)
        side = request.order_type.side
        quoted = tick.ask if side is Side.BUY else tick.bid
        slip = spec.info.point * plan.slippage_points
        price = quoted + slip if side is Side.BUY else quoted - slip
        if (
            spec.info.execution_mode_raw == _EXECUTION_INSTANT
            and request.price is not None
            and abs(price - request.price) > spec.info.point * request.deviation_points
        ):
            raise _Refusal(TradeRetcode.REQUOTE, "Requote")
        volume = request.volume
        if plan.partial is not None and plan.partial < volume:
            if request.filling is FillingPolicy.FOK:
                raise _Refusal(TradeRetcode.REJECT, "Request rejected")
            volume = plan.partial
        retcode = TradeRetcode.DONE if volume == request.volume else TradeRetcode.DONE_PARTIAL
        reason = DealReasonRaw.EXPERT
        order = self._new_order(
            symbol=request.symbol,
            order_type=request.order_type,
            volume=request.volume,
            price=price,
            stop_loss=request.stop_loss,
            take_profit=request.take_profit,
            magic=request.magic,
            comment=request.comment,
            filling=request.filling,
            reason=reason,
            position_ticket=request.position_ticket,
        )
        if request.position_ticket is None:
            self._open_position(order, volume, price, reason)
        else:
            self._close_position(self._positions[request.position_ticket], volume, price, order, reason)
        order.volume_current = request.volume - volume
        return self._result(
            retcode,
            "Request executed" if retcode is TradeRetcode.DONE else "Request executed partially",
            plan,
            order_ticket=order.ticket,
            deal_ticket=self._deals[-1].ticket,
            volume=volume,
            price=price,
        )

    def _execute_pending(self, request: BrokerRequest, plan: _Plan) -> BrokerTradeResult:
        assert request.order_type is not None and request.volume is not None  # noqa: S101 - garanti par BrokerRequest
        assert request.price is not None  # noqa: S101 - garanti par BrokerRequest
        order = _Order(
            ticket=self._take_order_ticket(),
            symbol=request.symbol,
            order_type=request.order_type,
            state=OrderState.PLACED,
            volume_initial=request.volume,
            volume_current=request.volume,
            price_open=request.price,
            stop_loss=request.stop_loss,
            take_profit=request.take_profit,
            setup_time_msc=self._server_msc(),
            done_time_msc=None,
            time_policy=request.time_policy,
            expiration=request.expiration,
            filling=request.filling,
            magic=request.magic,
            comment=request.comment[: self._comment_max],
            position_ticket=None,
            reason=DealReasonRaw.EXPERT,
        )
        self._orders[order.ticket] = order
        return self._result(TradeRetcode.PLACED, "Request placed", plan, order_ticket=order.ticket)

    def change_ticket(self, ticket: int) -> int:
        """Le serveur donne un autre ticket à une position ouverte ; l'identifiant reste. MetaTrader 5 l'admet lors
        d'une opération du serveur ; que XM le fasse n'est pas établi (``H-XM-POSITION-TICKET``)."""
        position = self._positions.pop(ticket)
        position.ticket = self._take_order_ticket()
        self._positions[position.ticket] = position
        return position.ticket

    def reopen_position(self, ticket: int, *, comment: str = "") -> int:
        """Le serveur ferme la position et la rouvre aussitôt : autre ticket, autre identifiant, même exposition. Rien
        ne relie les deux chez le courtier, sauf ``comment`` s'il le garde."""
        old = self._positions[ticket]
        kept = replace(old)
        tick = self._require_tick(old.symbol)
        self._close_by_server(old, tick.bid if old.side is Side.BUY else tick.ask, DealReasonRaw.ROLLOVER, "")
        return self.inject_position(
            kept.symbol,
            kept.side,
            kept.volume,
            stop_loss=kept.stop_loss,
            take_profit=kept.take_profit,
            magic=kept.magic,
            comment=comment,
            reason=DealReasonRaw.ROLLOVER,
        )

    def _new_order(
        self,
        *,
        symbol: str,
        order_type: BrokerOrderType,
        volume: Decimal,
        price: Decimal,
        stop_loss: Decimal | None,
        take_profit: Decimal | None,
        magic: int,
        comment: str,
        filling: FillingPolicy,
        reason: DealReasonRaw,
        position_ticket: int | None = None,
    ) -> _Order:
        now = self._server_msc()
        order = _Order(
            ticket=self._take_order_ticket(),
            symbol=symbol,
            order_type=order_type,
            state=OrderState.FILLED,
            volume_initial=volume,
            volume_current=Decimal(0),
            price_open=price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            setup_time_msc=now,
            done_time_msc=now,
            time_policy=TimePolicy.GTC,
            expiration=None,
            filling=filling,
            magic=magic,
            comment=comment[: self._comment_max],
            position_ticket=position_ticket,
            reason=reason,
        )
        self._history_orders.append(order)
        return order

    def _open_position(self, order: _Order, volume: Decimal, price: Decimal, reason: DealReasonRaw) -> int:
        spec = self._spec(order.symbol)
        side = order.order_type.side
        now = self._server_msc()
        position = _Position(
            ticket=order.ticket,
            identifier=order.ticket,
            symbol=order.symbol,
            side=side,
            volume=volume,
            open_price=price,
            stop_loss=order.stop_loss,
            take_profit=order.take_profit,
            open_time_msc=now,
            magic=order.magic,
            comment=order.comment,
            swap=Decimal(0),
            reason=reason,
        )
        order.position_ticket = position.identifier
        self._positions[position.ticket] = position
        commission = -_money(spec.commission_per_lot * volume)
        self._record_deal(
            order=order,
            position=position,
            side=side,
            entry=DealEntryRaw.IN,
            reason=reason,
            volume=volume,
            price=price,
            profit=Decimal(0),
            commission=commission,
            time_msc=now,
        )
        return position.ticket

    def _close_position(
        self, position: _Position, volume: Decimal, price: Decimal, order: _Order, reason: DealReasonRaw
    ) -> None:
        spec = self._spec(position.symbol)
        profit = self._profit(spec, position.side, position.open_price, price, volume)
        swap = _money(position.swap * volume / position.volume)
        commission = -_money(spec.commission_per_lot * volume)
        closing_side = Side.SELL if position.side is Side.BUY else Side.BUY
        order.position_ticket = position.identifier
        self._record_deal(
            order=order,
            position=position,
            side=closing_side,
            entry=DealEntryRaw.OUT,
            reason=reason,
            volume=volume,
            price=price,
            profit=profit,
            commission=commission,
            time_msc=None,
            swap=swap,
        )
        position.volume -= volume
        position.swap -= swap
        if position.volume == 0:
            del self._positions[position.ticket]

    def _record_deal(
        self,
        *,
        order: _Order,
        position: _Position,
        side: Side,
        entry: DealEntryRaw,
        reason: DealReasonRaw,
        volume: Decimal,
        price: Decimal,
        profit: Decimal,
        commission: Decimal,
        time_msc: int | None,
        swap: Decimal = Decimal(0),
    ) -> None:
        deal = BrokerDeal(
            ticket=self._next_deal,
            order_ticket=order.ticket,
            position_ticket=position.identifier,  # une transaction porte l'identifiant, jamais le ticket
            time_msc=self._server_msc() if time_msc is None else time_msc,
            type_raw=int(DealTypeRaw.BUY if side is Side.BUY else DealTypeRaw.SELL),
            entry_raw=int(entry),
            reason_raw=int(reason),
            symbol=position.symbol,
            volume=volume,
            price=price,
            profit=profit,
            commission=commission,
            swap=swap,
            fee=Decimal(0),
            magic=order.magic,
            comment=order.comment,
        )
        self._next_deal += 1
        self._deals.append(deal)
        self._balance += profit + commission + swap

    def _finish_order(self, order: _Order, state: OrderState) -> None:
        order.state = state
        order.done_time_msc = self._server_msc()
        self._history_orders.append(order)

    # ----------------------------------------------------------------------------------- événements du serveur

    def _process_time(self) -> None:
        now = self._server_msc()
        for when, kind in list(self._scheduled_losses):
            if when <= now:
                self._scheduled_losses.remove((when, kind))
                if kind == "terminal":
                    self._terminal_running = False
                else:
                    self._server_link = False
        self._expire_orders(now)
        self._apply_rollovers(now)

    def _expire_orders(self, now: int) -> None:
        today = self._server_day(now)
        for order in list(self._orders.values()):
            expired = (order.expiration is not None and order.expiration * 1000 <= now) or (
                order.time_policy is TimePolicy.DAY and self._server_day(order.setup_time_msc) < today
            )
            if expired:
                del self._orders[order.ticket]
                self._finish_order(order, OrderState.EXPIRED)

    def _apply_rollovers(self, now: int) -> None:
        """Swaps nocturnes : à chaque minuit du serveur franchi, pour la nuit qui suit un jour du lundi au vendredi ;
        triple au jour ``swap_rollover3days`` du symbole. Positions ouvertes avant minuit seulement."""
        today = self._server_day(now)
        while self._last_server_day < today:
            closed_day = self._last_server_day
            self._last_server_day = closed_day + timedelta(days=1)
            weekday = _mt5_weekday(closed_day)
            if weekday in (_MT5_SATURDAY, _MT5_SUNDAY):
                continue
            boundary = (datetime.combine(self._last_server_day, datetime.min.time(), UTC) - _EPOCH) // _MS
            for position in self._positions.values():
                if position.open_time_msc >= boundary:
                    continue
                spec = self._spec(position.symbol)
                factor = 3 if weekday == spec.info.swap_rollover3days_raw else 1
                position.swap += self._nightly_swap(spec, position) * factor

    @staticmethod
    def _nightly_swap(spec: FakeSymbol, position: _Position) -> Decimal:
        info = spec.info
        rate = info.swap_long if position.side is Side.BUY else info.swap_short
        mode = SwapMode(info.swap_mode)
        if mode is SwapMode.POINTS:
            return _money(rate * info.point / info.tick_size * info.tick_value * position.volume)
        if mode is SwapMode.CURRENCY_DEPOSIT:
            return _money(rate * position.volume)
        return Decimal(0)

    def _on_price(self, symbol: str) -> None:
        spec = self._spec(symbol)
        if not self._market_open(spec, self._server_msc()):
            return
        tick = self._ticks[symbol][-1]
        self._trigger_pending(spec, tick)
        self._trigger_stops(spec, tick)
        self._broker_stop_out()

    def _trigger_pending(self, spec: FakeSymbol, tick: BrokerTick) -> None:
        for order in sorted(self._orders.values(), key=lambda o: o.ticket):
            if order.symbol != spec.name:
                continue
            price = order.price_open
            hit = {
                BrokerOrderType.BUY_LIMIT: tick.ask <= price,
                BrokerOrderType.BUY_STOP: tick.ask >= price,
                BrokerOrderType.SELL_LIMIT: tick.bid >= price,
                BrokerOrderType.SELL_STOP: tick.bid <= price,
            }.get(order.order_type, False)
            if not hit:
                continue
            del self._orders[order.ticket]
            if self._free_margin() - _money(spec.margin_per_lot * order.volume_current) < 0:
                self._finish_order(order, OrderState.REJECTED)
                continue
            fill = tick.ask if order.order_type.side is Side.BUY else tick.bid
            volume = order.volume_current
            order.volume_current = Decimal(0)
            self._finish_order(order, OrderState.FILLED)
            self._open_position(order, volume, fill, DealReasonRaw.EXPERT)

    def _trigger_stops(self, spec: FakeSymbol, tick: BrokerTick) -> None:
        for position in list(self._positions.values()):
            if position.symbol != spec.name:
                continue
            close = tick.bid if position.side is Side.BUY else tick.ask
            buy = position.side is Side.BUY
            sl, tp = position.stop_loss, position.take_profit
            if sl is not None and ((buy and close <= sl) or (not buy and close >= sl)):
                self._close_by_server(position, close, DealReasonRaw.SL, f"[sl {sl}]")
            elif tp is not None and ((buy and close >= tp) or (not buy and close <= tp)):
                self._close_by_server(position, close, DealReasonRaw.TP, f"[tp {tp}]")

    def _broker_stop_out(self) -> None:
        """Stop-out du courtier : tant que le niveau de marge est au plus au seuil, la position la plus perdante est
        fermée (raison SO)."""
        while self._positions:
            margin = self._used_margin()
            if margin <= 0:
                return
            level = self._equity() / margin * 100
            if level > self._account.margin_so_so_pct:
                return
            worst = min(self._positions.values(), key=self._position_profit)
            close = self._require_tick(worst.symbol)
            price = close.bid if worst.side is Side.BUY else close.ask
            self._close_by_server(worst, price, DealReasonRaw.SO, f"[so {_money(level)}%]")

    def _close_by_server(self, position: _Position, price: Decimal, reason: DealReasonRaw, comment: str) -> None:
        closing = BrokerOrderType.SELL if position.side is Side.BUY else BrokerOrderType.BUY
        order = self._new_order(
            symbol=position.symbol,
            order_type=closing,
            volume=position.volume,
            price=price,
            stop_loss=None,
            take_profit=None,
            magic=position.magic,
            comment=comment,
            filling=FillingPolicy.FOK,
            reason=reason,
            position_ticket=position.identifier,
        )
        self._close_position(position, position.volume, price, order, reason)

    # ------------------------------------------------------------------------------------------------- calculs

    def _profit(self, spec: FakeSymbol, side: Side, open_price: Decimal, close: Decimal, volume: Decimal) -> Decimal:
        diff = close - open_price if side is Side.BUY else open_price - close
        return _money(diff / spec.info.tick_size * spec.info.tick_value * volume)

    def _position_profit(self, position: _Position) -> Decimal:
        tick = self._ticks[position.symbol][-1]
        close = tick.bid if position.side is Side.BUY else tick.ask
        return self._profit(self._spec(position.symbol), position.side, position.open_price, close, position.volume)

    def _equity(self) -> Decimal:
        return self._balance + sum(
            (self._position_profit(p) + p.swap for p in self._positions.values()), start=Decimal(0)
        )

    def _used_margin(self) -> Decimal:
        return sum(
            (_money(self._spec(p.symbol).margin_per_lot * p.volume) for p in self._positions.values()),
            start=Decimal(0),
        )

    def _free_margin(self) -> Decimal:
        return self._equity() - self._used_margin()

    def _frozen_position(self, position: _Position) -> BrokerPosition:
        tick = self._ticks[position.symbol][-1]
        return BrokerPosition(
            ticket=position.ticket,
            identifier=position.identifier,
            symbol=position.symbol,
            side=position.side,
            volume=position.volume,
            open_price=position.open_price,
            current_price=tick.bid if position.side is Side.BUY else tick.ask,
            stop_loss=position.stop_loss,
            take_profit=position.take_profit,
            open_time_msc=position.open_time_msc,
            magic=position.magic,
            comment=position.comment,
            profit=self._position_profit(position),
            swap=position.swap,
            reason_raw=int(position.reason),
        )

    # ------------------------------------------------------------------------------------------------ utilitaires

    def _server_msc(self) -> int:
        return (self._clock.now() - _EPOCH) // _MS + self._offset_ms

    @staticmethod
    def _server_day(server_msc: int) -> date:
        return (_EPOCH + server_msc * _MS).date()

    def _market_open(self, spec: FakeSymbol, server_msc: int) -> bool:
        if spec.trade_sessions is None:
            return True
        moment = _EPOCH + server_msc * _MS
        weekday = _mt5_weekday(moment.date())
        minute = moment.hour * 60 + moment.minute
        return any(s.day == weekday and s.start_minute <= minute < s.end_minute for s in spec.trade_sessions)

    def _spec(self, symbol: str) -> FakeSymbol:
        try:
            return self._symbols[symbol]
        except KeyError:
            raise BrokerSymbolError("symbole inconnu du terminal") from None

    def _require_tick(self, symbol: str) -> BrokerTick:
        self._spec(symbol)
        history = self._ticks[symbol]
        if not history:
            raise BrokerError("aucun prix reçu pour ce symbole")
        return history[-1]

    def _tick_or_refusal(self, symbol: str) -> BrokerTick:
        history = self._ticks[symbol]
        if not history:
            raise _Refusal(TradeRetcode.PRICE_OFF, "No prices")
        return history[-1]

    def _spread_points(self, symbol: str, tick: BrokerTick) -> int:
        return int((tick.ask - tick.bid) / self._spec(symbol).info.point)

    def _require_session(self) -> None:
        self._process_time()
        if not self._terminal_running or not self._session_open:
            raise BrokerDisconnectedError("terminal non connecté")

    def _take_order_ticket(self) -> int:
        ticket = self._next_order
        self._next_order += 1
        return ticket

    def _next_plan(self) -> _Plan:
        plan = _Plan()
        steps = self._send_script.popleft() if self._send_script else ()
        for step in steps:
            match step:
                case Latency(ms=ms):
                    plan.latency_ms = ms
                case DisconnectBeforeSend():
                    plan.disconnect = True
                case ForceRetcode():
                    plan.forced = step
                case Slippage(points=points):
                    plan.slippage_points = points
                case PartialFill(volume=volume):
                    plan.partial = volume
                case LoseResponse():
                    plan.lose_response = True
                case Timeout():
                    plan.timeout = step
                case DisconnectDuringSend():
                    plan.during = step
                case RefusalAfterExecution():
                    plan.after = step
        return plan

    def _result(
        self,
        retcode: int,
        comment: str,
        plan: _Plan,
        *,
        order_ticket: int | None = None,
        deal_ticket: int | None = None,
        volume: Decimal | None = None,
        price: Decimal | None = None,
    ) -> BrokerTradeResult:
        tick = None
        for history in self._ticks.values():
            if history and (tick is None or history[-1].time_msc > tick.time_msc):
                tick = history[-1]
        return BrokerTradeResult(
            retcode=int(retcode),
            comment=comment,
            order_ticket=order_ticket,
            deal_ticket=deal_ticket,
            volume=volume,
            price=price,
            bid=tick.bid if tick is not None else None,
            ask=tick.ask if tick is not None else None,
            latency_ms=plan.latency_ms,
        )


def _matches(*, item: tuple[str, int, str], symbol: str | None, magic: int | None, comment: str | None) -> bool:
    item_symbol, item_magic, item_comment = item
    return (
        (symbol is None or item_symbol == symbol)
        and (magic is None or item_magic == magic)
        and (comment is None or item_comment == comment)
    )
