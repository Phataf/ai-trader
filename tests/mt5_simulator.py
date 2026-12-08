"""Module MetaTrader5 SIMULÉ pour les tests de l'adaptateur, adossé au ``FakeBroker``.

Il expose les fonctions du paquet officiel avec ses conventions (objets aux noms d'attributs MT5, flottants, 0 pour
« absent », ``None`` et ``last_error()`` en cas d'échec, tableaux de lignes pour ticks et barres) : l'adaptateur est
ainsi exercé sans terminal. Ce n'est pas le paquet officiel : l'adaptateur le reconnaît et sert ``SIMULATED``.

Injection de pannes : ``fail_next(fonction, code)`` (réponse vide et code ``last_error``), ``raise_on_send``
(exception pendant ``order_send``), ``refuse_initialize(code)``. Le mot de passe reçu n'est jamais conservé : seul le
fait qu'il a été reçu non vide est noté.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from traderia.core.ports import (
    BrokerConnectionError,
    BrokerDisconnectedError,
    BrokerOrderType,
    BrokerOutcomeUnknownError,
    BrokerRequest,
    BrokerSymbolError,
    BrokerSymbolInfo,
    FillingPolicy,
    SecretValue,
    TimePolicy,
    TradeAction,
)
from traderia.mt5.adapter import TIMEFRAME_CODES
from traderia.mt5.errors import Mt5LastError
from traderia.mt5.fake_broker import FakeBroker

_TIMEFRAME_BY_CODE = {code: name for name, code in TIMEFRAME_CODES.items()}


def _f(value: Decimal | None) -> float:
    return 0.0 if value is None else float(value)


def _d(value: float) -> Decimal:
    return Decimal(repr(float(value)))


def symbol_namespace(info: BrokerSymbolInfo) -> SimpleNamespace:
    return SimpleNamespace(
        name=info.name,
        description=info.description,
        path=info.path,
        currency_base=info.currency_base,
        currency_profit=info.currency_profit,
        currency_margin=info.currency_margin,
        digits=info.digits,
        point=float(info.point),
        trade_contract_size=float(info.contract_size),
        trade_tick_size=float(info.tick_size),
        trade_tick_value=float(info.tick_value),
        volume_min=float(info.volume_min),
        volume_max=float(info.volume_max),
        volume_step=float(info.volume_step),
        trade_stops_level=info.stops_level_points,
        trade_freeze_level=info.freeze_level_points,
        trade_mode=info.trade_mode,
        trade_exemode=info.execution_mode_raw,
        filling_mode=info.filling_flags_raw,
        expiration_mode=info.expiration_flags_raw,
        order_mode=info.order_flags_raw,
        trade_calc_mode=info.calc_mode_raw,
        spread=info.spread_points,
        spread_float=info.spread_floating,
        margin_initial=float(info.margin_initial),
        margin_maintenance=float(info.margin_maintenance),
        swap_long=float(info.swap_long),
        swap_short=float(info.swap_short),
        swap_mode=info.swap_mode,
        swap_rollover3days=info.swap_rollover3days_raw,
        visible=info.visible,
    )


def request_from_mt5(payload: dict[str, Any]) -> BrokerRequest:
    """Inverse de ``request_to_mt5`` : reconstruit la demande vue par le faux terminal."""
    sl, tp = payload.get("sl", 0.0), payload.get("tp", 0.0)
    return BrokerRequest(
        action=TradeAction(payload["action"]),
        symbol=payload["symbol"],
        order_type=BrokerOrderType(payload["type"]) if "type" in payload else None,
        volume=_d(payload["volume"]) if "volume" in payload else None,
        price=_d(payload["price"]) if "price" in payload else None,
        stop_loss=_d(sl) if sl else None,
        take_profit=_d(tp) if tp else None,
        deviation_points=payload.get("deviation", 0),
        magic=payload.get("magic", 0),
        comment=payload.get("comment", ""),
        filling=FillingPolicy(payload.get("type_filling", 0)),
        time_policy=TimePolicy(payload.get("type_time", 0)),
        expiration=payload.get("expiration"),
        position_ticket=payload.get("position"),
        order_ticket=payload.get("order"),
    )


@dataclass
class SimulatedMt5:
    """Module simulé : mêmes fonctions que ``MetaTrader5`` (sous-ensemble utilisé par l'adaptateur)."""

    broker: FakeBroker
    stopout_mode: int = 0
    calls: list[str] = field(default_factory=list)
    initialize_args: list[dict[str, Any]] = field(default_factory=list)
    sent: list[dict[str, Any]] = field(default_factory=list)
    shutdown_count: int = 0
    raise_on_send: BaseException | None = None
    account_override: dict[str, Any] = field(default_factory=dict)  # compte changé à la main dans le terminal
    _error: tuple[int, str] = (int(Mt5LastError.RES_S_OK), "Success")
    _fail_next: dict[str, int] = field(default_factory=dict)
    _refuse_initialize: int | None = None

    # ------------------------------------------------------------------------------------------- pannes

    def fail_next(self, function: str, code: int) -> None:
        self._fail_next[function] = code

    def refuse_initialize(self, code: int | None) -> None:
        self._refuse_initialize = code

    def _set_error(self, code: int, message: str = "simulated") -> None:
        self._error = (code, message)

    def _guard(self, name: str, fn: Any) -> Any:
        self.calls.append(name)
        if name in self._fail_next:
            self._set_error(self._fail_next.pop(name))
            return None
        try:
            result = fn()
        except BrokerDisconnectedError:
            self._set_error(int(Mt5LastError.RES_E_INTERNAL_FAIL_CONNECT), "IPC")
            return None
        except BrokerSymbolError:
            self._set_error(int(Mt5LastError.RES_E_INVALID_PARAMS), "Invalid params")
            return None
        self._set_error(int(Mt5LastError.RES_S_OK), "Success")
        return result

    # ------------------------------------------------------------------------------------------ session

    def initialize(self, path: str, **kwargs: Any) -> bool:
        self.calls.append("initialize")
        password = kwargs.get("password")
        self.initialize_args.append(
            {
                "path": path,
                "login": kwargs.get("login"),
                "server": kwargs.get("server"),
                "timeout": kwargs.get("timeout"),
                "portable": kwargs.get("portable"),
                "password_received": isinstance(password, str) and bool(password),
            }
        )
        if self._refuse_initialize is not None:
            self._set_error(self._refuse_initialize, "refused")
            return False
        try:
            self.broker.connect(int(kwargs["login"]), str(kwargs["server"]), SecretValue(str(password)))
        except BrokerConnectionError:
            self._set_error(int(Mt5LastError.RES_E_AUTH_FAILED), "Authorization failed")
            return False
        self._set_error(int(Mt5LastError.RES_S_OK), "Success")
        return True

    def shutdown(self) -> None:
        self.calls.append("shutdown")
        self.shutdown_count += 1
        self.broker.disconnect()

    def last_error(self) -> tuple[int, str]:
        return self._error

    def version(self) -> tuple[int, int, str]:
        return (500, 5000, "01 Jan 2027")

    # -------------------------------------------------------------------------------------------- compte

    def account_info(self) -> Any:
        def build() -> SimpleNamespace:
            a = self.broker.account_info()
            ns = SimpleNamespace(
                login=a.login,
                server=a.server,
                currency=a.currency,
                leverage=a.leverage,
                trade_mode=a.trade_mode_raw,
                margin_mode=a.margin_mode_raw,
                margin_so_mode=self.stopout_mode,
                balance=float(a.balance),
                equity=float(a.equity),
                margin=float(a.margin),
                margin_free=float(a.free_margin),
                margin_level=_f(a.margin_level_pct),
                margin_so_call=float(a.margin_so_call_pct),
                margin_so_so=float(a.margin_so_so_pct),
                trade_allowed=a.trade_allowed,
                trade_expert=a.trade_expert,
                limit_orders=a.limit_orders,
            )
            vars(ns).update(self.account_override)
            return ns

        return self._guard("account_info", build)

    def terminal_info(self) -> Any:
        def build() -> SimpleNamespace:
            t = self.broker.terminal_info()
            return SimpleNamespace(connected=t.connected, trade_allowed=t.trade_allowed, build=t.build)

        return self._guard("terminal_info", build)

    # -------------------------------------------------------------------------------------------- marché

    def symbols_get(self) -> Any:
        return self._guard(
            "symbols_get",
            lambda: tuple(symbol_namespace(self.broker.symbol_info(n)) for n in self.broker.symbol_names()),
        )

    def symbol_info(self, symbol: str) -> Any:
        return self._guard("symbol_info", lambda: symbol_namespace(self.broker.symbol_info(symbol)))

    def symbol_select(self, symbol: str, enable: bool) -> bool:
        return self._guard("symbol_select", lambda: symbol in self.broker.symbol_names()) is True

    def symbol_info_tick(self, symbol: str) -> Any:
        def build() -> SimpleNamespace:
            t = self.broker.last_tick(symbol)
            return SimpleNamespace(
                time=t.time_msc // 1000,
                bid=float(t.bid),
                ask=float(t.ask),
                last=_f(t.last),
                volume=0,
                time_msc=t.time_msc,
                flags=t.flags,
                volume_real=_f(t.volume),
            )

        return self._guard("symbol_info_tick", build)

    def copy_ticks_range(self, symbol: str, date_from: int, date_to: int, flags: int) -> Any:
        def build() -> list[dict[str, Any]]:
            cols = self.broker.ticks_range(symbol, date_from * 1000, (date_to + 1) * 1000)
            return [
                {"time": m // 1000, "time_msc": m, "bid": float(b), "ask": float(a), "flags": f}
                for m, b, a, f in zip(cols.time_msc, cols.bid, cols.ask, cols.flags, strict=True)
            ]

        return self._guard("copy_ticks_range", build)

    def copy_rates_range(self, symbol: str, timeframe: int, date_from: int, date_to: int) -> Any:
        def build() -> list[dict[str, Any]]:
            cols = self.broker.bars_range(symbol, _TIMEFRAME_BY_CODE[timeframe], date_from, date_to + 1)  # type: ignore[arg-type]
            return [
                {
                    "time": cols.open_time[i],
                    "open": float(cols.open[i]),
                    "high": float(cols.high[i]),
                    "low": float(cols.low[i]),
                    "close": float(cols.close[i]),
                    "tick_volume": cols.tick_volume[i],
                    "spread": cols.spread_points[i],
                    "real_volume": cols.real_volume[i],
                }
                for i in range(len(cols))
            ]

        return self._guard("copy_rates_range", build)

    def order_calc_margin(self, action: int, symbol: str, volume: float, price: float) -> Any:
        return self._guard(
            "order_calc_margin",
            lambda: float(self.broker.calc_margin(BrokerOrderType(action), symbol, _d(volume), _d(price))),
        )

    # ---------------------------------------------------------------------------- positions et historique

    def positions_get(self, **kwargs: Any) -> Any:
        def build() -> tuple[SimpleNamespace, ...]:
            return tuple(
                SimpleNamespace(
                    ticket=p.ticket,
                    identifier=p.identifier,
                    symbol=p.symbol,
                    type=0 if p.side.value == "BUY" else 1,
                    volume=float(p.volume),
                    price_open=float(p.open_price),
                    price_current=float(p.current_price),
                    sl=_f(p.stop_loss),
                    tp=_f(p.take_profit),
                    time=p.open_time_msc // 1000,
                    time_msc=p.open_time_msc,
                    magic=p.magic,
                    comment=p.comment,
                    profit=float(p.profit),
                    swap=float(p.swap),
                    reason=p.reason_raw,
                )
                for p in self.broker.positions(symbol=kwargs.get("symbol"))
            )

        return self._guard("positions_get", build)

    @staticmethod
    def _order(o: Any) -> SimpleNamespace:
        return SimpleNamespace(
            ticket=o.ticket,
            symbol=o.symbol,
            type=int(o.order_type),
            state=int(o.state),
            volume_initial=float(o.volume_initial),
            volume_current=float(o.volume_current),
            price_open=float(o.price_open),
            sl=_f(o.stop_loss),
            tp=_f(o.take_profit),
            time_setup_msc=o.setup_time_msc,
            time_done_msc=o.done_time_msc or 0,
            type_time=int(o.time_policy),
            time_expiration=o.expiration or 0,
            type_filling=int(o.filling),
            magic=o.magic,
            comment=o.comment,
            position_id=o.position_ticket or 0,
            reason=o.reason_raw,
        )

    def orders_get(self, **kwargs: Any) -> Any:
        return self._guard(
            "orders_get", lambda: tuple(self._order(o) for o in self.broker.open_orders(symbol=kwargs.get("symbol")))
        )

    def history_orders_get(self, date_from: int, date_to: int, **kwargs: Any) -> Any:
        return self._guard(
            "history_orders_get",
            lambda: tuple(self._order(o) for o in self.broker.history_orders(date_from, date_to + 1)),
        )

    def history_deals_get(self, date_from: int, date_to: int, **kwargs: Any) -> Any:
        def build() -> tuple[SimpleNamespace, ...]:
            return tuple(
                SimpleNamespace(
                    ticket=d.ticket,
                    order=d.order_ticket or 0,
                    position_id=d.position_ticket or 0,
                    time=d.time_msc // 1000,
                    time_msc=d.time_msc,
                    type=d.type_raw,
                    entry=d.entry_raw,
                    reason=d.reason_raw,
                    symbol=d.symbol,
                    volume=float(d.volume),
                    price=float(d.price),
                    profit=float(d.profit),
                    commission=float(d.commission),
                    swap=float(d.swap),
                    fee=float(d.fee),
                    magic=d.magic,
                    comment=d.comment,
                )
                for d in self.broker.history_deals(date_from, date_to + 1)
            )

        return self._guard("history_deals_get", build)

    # ----------------------------------------------------------------------------------- vérification et envoi

    def order_check(self, request: dict[str, Any]) -> Any:
        def build() -> SimpleNamespace:
            r = self.broker.check(request_from_mt5(request))
            return SimpleNamespace(
                retcode=r.retcode, comment=r.comment, margin=float(r.margin), margin_free=float(r.margin_free_after)
            )

        return self._guard("order_check", build)

    def order_send(self, request: dict[str, Any]) -> Any:
        self.calls.append("order_send")
        self.sent.append(dict(request))
        if self.raise_on_send is not None:
            raise self.raise_on_send
        if "order_send" in self._fail_next:
            self._set_error(self._fail_next.pop("order_send"))
            return None
        try:
            r = self.broker.send(request_from_mt5(request))
        except BrokerDisconnectedError:
            # Le vrai paquet ne distingue pas « avant » et « pendant » : réponse vide et erreur de liaison.
            self._set_error(int(Mt5LastError.RES_E_INTERNAL_FAIL_SEND), "IPC send failed")
            return None
        except BrokerOutcomeUnknownError:
            self._set_error(int(Mt5LastError.RES_E_INTERNAL_FAIL_TIMEOUT), "IPC timeout")
            return None
        self._set_error(int(Mt5LastError.RES_S_OK), "Success")
        return SimpleNamespace(
            retcode=r.retcode,
            deal=r.deal_ticket or 0,
            order=r.order_ticket or 0,
            volume=_f(r.volume),
            price=_f(r.price),
            bid=_f(r.bid),
            ask=_f(r.ask),
            comment=r.comment,
            request_id=1,
            retcode_external=0,
        )
