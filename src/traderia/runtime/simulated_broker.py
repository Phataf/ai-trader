"""Courtier factice d'une session simulée et cotations qui l'alimentent (ADR 0044).

Adaptation seulement. Les caractéristiques viennent de ``simulation-service.yaml``, le point du marché simulé, la
commission de ``simulation-control.yaml`` et le solde du mandat signé. Un désaccord entre ces fichiers refuse le
démarrage. Le serveur factice est à l'heure UTC : son décalage est zéro, par construction.

``QuotePump`` pousse au courtier toutes les cotations écoulées depuis le passage précédent, dans l'ordre : après une
pause, un stop touché entre-temps s'exécute à son prix, mais la transaction porte l'heure du passage. Marché fermé, trou
ou instant hors du jeu : la source le dit, et le passage n'a pas de prix.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final, Protocol

from traderia.config.accounts import SimulatedAccountConfig
from traderia.config.simulation_control import SimulationControl
from traderia.config.simulation_service import FictitiousBroker, FictitiousSymbol
from traderia.control_service.loop import QuoteReading, Quotes
from traderia.core.contracts import ExecutionMode, ServerClockSample
from traderia.core.ports import BrokerSymbolInfo, Clock, SecretValue
from traderia.mt5.fake_broker import FakeAccount, FakeBroker, FakeSymbol
from traderia.observability.logging import get_logger
from traderia.runtime.simulated_facts import SimulatedFactsRefusedError
from traderia.storage.simulated_quotes import Quote, QuoteSourceError

_log = get_logger(__name__)

_NO_PASSWORD: Final = SecretValue("aucun : courtier factice")
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_MS: Final = timedelta(milliseconds=1)
_EXECUTION_RAW: Final = {ExecutionMode.INSTANT: 1, ExecutionMode.MARKET: 2}


def _fake_symbol(symbol: FictitiousSymbol, *, point: Decimal, commission: Decimal) -> FakeSymbol:
    """Marché ouvert à toute heure pour le courtier : la fermeture du week-end est celle des cotations."""
    if point != Decimal((0, (1,), -symbol.digits)):
        raise SimulatedFactsRefusedError(f"courtier factice : décimales de {symbol.symbol} différentes de son point")
    info = BrokerSymbolInfo(
        name=symbol.symbol,
        description="symbole fictif",
        path="Simulation\\Forex",
        currency_base=symbol.currency_base,
        currency_profit=symbol.currency_profit,
        currency_margin=symbol.currency_base,
        digits=symbol.digits,
        point=point,
        contract_size=symbol.contract_size,
        tick_size=point,
        tick_value=symbol.tick_value,
        volume_min=symbol.volume_min,
        volume_max=symbol.volume_max,
        volume_step=symbol.volume_step,
        stops_level_points=symbol.stops_level_points,
        freeze_level_points=symbol.freeze_level_points,
        trade_mode=4,  # ouvertures et fermetures
        execution_mode_raw=_EXECUTION_RAW[symbol.execution_mode],
        filling_flags_raw=3,  # FOK et IOC
        expiration_flags_raw=15,
        order_flags_raw=127,
        calc_mode_raw=0,  # change
        spread_points=0,
        spread_floating=True,
        margin_initial=Decimal(0),
        margin_maintenance=Decimal(0),
        swap_long=Decimal(0),
        swap_short=Decimal(0),
        swap_mode=0,  # aucun financement de nuit simulé
        swap_rollover3days_raw=3,
        visible=True,
    )
    return FakeSymbol(
        info=info,
        margin_per_lot=symbol.margin_per_lot,
        commission_per_lot=commission,
        price_required=symbol.execution_mode is ExecutionMode.INSTANT,
    )


def fake_symbols(
    broker: FictitiousBroker, *, points: Mapping[str, Decimal], control: SimulationControl
) -> tuple[FakeSymbol, ...]:
    commissions = {cost.symbol: cost.commission_per_lot for cost in control.costs}
    names = {symbol.symbol for symbol in broker.symbols}
    if not names == set(points) == set(commissions):
        raise SimulatedFactsRefusedError("courtier factice : symboles différents de ceux du marché ou des coûts")
    return tuple(
        _fake_symbol(symbol, point=points[symbol.symbol], commission=commissions[symbol.symbol])
        for symbol in broker.symbols
    )


def open_fake_broker(
    symbols: tuple[FakeSymbol, ...], *, account: SimulatedAccountConfig, balance: Decimal, clock: Clock
) -> FakeBroker:
    """Compte neuf, déjà connecté. ``balance`` : capital de référence du mandat de la session."""
    broker = FakeBroker(
        clock=clock,
        account=FakeAccount(
            login=account.login,
            server=account.server,
            balance=balance,
            currency=account.expected_currency,
            leverage=account.expected_leverage,
        ),
        symbols=symbols,
    )
    broker.connect(account.login, account.server, _NO_PASSWORD)
    return broker


def utc_server_clock(account_ref: str, clock: Clock) -> ServerClockSample:
    """L'heure du serveur factice est UTC."""
    now = clock.now()
    return ServerClockSample(
        account_ref=account_ref, measured_at_utc=now, server_time_raw=int(now.timestamp()), offset_seconds=0
    )


class QuoteSource(Protocol):
    def quotes(self, symbol: str, after: datetime, until: datetime) -> tuple[Quote, ...]: ...

    def closed(self, moment: datetime) -> bool: ...


@dataclass(slots=True)
class QuotePump:
    """``push_quotes`` de la boucle. ``first_window`` : ancienneté des cotations lues au premier passage."""

    broker: FakeBroker
    source: QuoteSource
    symbols: tuple[str, ...]
    clock: Clock
    first_window: timedelta
    _until: datetime | None = None
    _last: datetime | None = None

    def push(self) -> QuoteReading:
        now = self.clock.now()
        after = now - self.first_window if self._until is None else self._until
        try:
            found = [
                (at, symbol, bid, ask)
                for symbol in self.symbols
                for at, bid, ask in self.source.quotes(symbol, after, now)
            ]
        except (QuoteSourceError, OSError, RuntimeError) as error:
            _log.error("runtime.quotes_failed", error_type=type(error).__name__)
            return QuoteReading(state=Quotes.FAILED, last_quote_at=self._last)
        for at, symbol, bid, ask in sorted(found, key=lambda quote: quote[0]):
            self.broker.push_tick(symbol, bid, ask, time_msc=(at - _EPOCH) // _MS)
            self._last = at
        self._until = now
        state = Quotes.CLOSED if self.source.closed(now) else Quotes.CURRENT
        return QuoteReading(state=state, last_quote_at=self._last)


__all__ = ["QuotePump", "QuoteSource", "fake_symbols", "open_fake_broker", "utc_server_clock"]
