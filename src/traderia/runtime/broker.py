"""Faits du courtier pour le service de contrôle : implémentation de ``BrokerFactsPort`` (ADR 0044, tâche 4.17a).

Le lecteur lit ``FactsSource``, la part du port du connecteur (``core.ports.BrokerPort``) qui ne fait que lire, et
convertit par ``traderia.mt5.translate``. Il ne décide rien :

- une lecture qui échoue rend ``None`` pour le fait qu'elle porte, jamais une valeur par défaut ; le refus qui en
  découle se décide dans ``control`` ;
- il ne filtre, ne corrige ni ne complète aucune valeur du terminal ;
- il n'envoie rien : il n'appelle ni ``send``, ni ``check``, ni ``connect``, ni ``disconnect``.

Il reçoit une source déjà ouverte et ne lit aucun secret. La racine ne peut pas construire elle-même la connexion
réelle (contrats « MetaTrader5 » et « coffre-fort ») : ce branchement attend un amendement de l'ADR 0044, soumis au
propriétaire.

Erreurs qui rendent ``None``, avec un journal ``runtime.broker_read_failed`` qui ne porte que le type de l'erreur :

- lectures et conversions : ``BrokerError`` et ``ValueError`` (dont ``ClockError``, heure non convertible) ;
- fournisseurs injectés : ``BrokerError``, ``ValueError`` et ``OSError``.

Toute autre exception remonte, ``ProvenanceError`` en tête : une source simulée pour un compte réel n'est jamais un
simple fait manquant.

Limite connue : ``history_deals`` relit tout l'historique du compte à chaque passe, ce qui coûte du budget de requêtes
(D4). Une fenêtre incrémentale viendra avec le branchement réel.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from traderia.control.risk.assemble import MarginReading
from traderia.control_service.ports import BrokerFacts, RestingOrder, RestingOrders, SymbolFacts
from traderia.core.contracts import AccountSnapshot, DealRecord, ServerClockSample, Side, SymbolSpec, Tick, TradingMode
from traderia.core.contracts.enums import DataOrigin
from traderia.core.ids import uuid7
from traderia.core.ports import (
    BrokerAccountInfo,
    BrokerDeal,
    BrokerError,
    BrokerOrder,
    BrokerOrderType,
    BrokerPosition,
    BrokerSymbolInfo,
    BrokerTerminalInfo,
    BrokerTick,
    Clock,
)
from traderia.mt5 import translate
from traderia.mt5.timestamps import TimestampNormalizer
from traderia.observability.logging import get_logger

_log = get_logger(__name__)

ServerClockProvider = Callable[[], ServerClockSample | None]
"""Dernier échantillon de l'horloge du serveur du compte, ou ``None``. Lève ``BrokerError``, ``ValueError`` ou
``OSError`` en cas d'échec ; toute autre exception remonte."""

OtherAccountsProvider = Callable[[frozenset[str]], tuple[AccountSnapshot, ...] | None]
"""Photographies des autres comptes demandés, ou ``None``. Mêmes erreurs que ``ServerClockProvider``."""

_READ_ERRORS: tuple[type[Exception], ...] = (BrokerError, ValueError)
_PROVIDER_ERRORS: tuple[type[Exception], ...] = (BrokerError, ValueError, OSError)

_OPENING = ((Side.BUY, BrokerOrderType.BUY), (Side.SELL, BrokerOrderType.SELL))


class FactsSource(Protocol):
    """Ce que la passe lit, et rien d'autre. ``BrokerPort`` y répond ; le compte XM aussi (``runtime.xm_facts``)."""

    @property
    def data_origin(self) -> DataOrigin: ...

    def open_orders(self) -> tuple[BrokerOrder, ...]: ...

    def account_info(self) -> BrokerAccountInfo: ...

    def terminal_info(self) -> BrokerTerminalInfo: ...

    def positions(self) -> tuple[BrokerPosition, ...]: ...

    def history_deals(self, start: int, end: int, /) -> tuple[BrokerDeal, ...]: ...

    def symbol_info(self, symbol: str, /) -> BrokerSymbolInfo: ...

    def last_tick(self, symbol: str, /) -> BrokerTick: ...

    def calc_margin(self, order_type: BrokerOrderType, symbol: str, volume: Decimal, price: Decimal, /) -> Decimal: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class SymbolReading:
    """Ce que le terminal a dit d'un symbole. ``at`` : l'heure d'avant la première lecture des caractéristiques et des
    marges ; elle vaut pour les deux."""

    at: datetime
    spec: BrokerSymbolInfo | None
    tick: BrokerTick | None
    margins: Mapping[Side, MarginReading] | None


class BrokerFactsReader:
    """Une passe de lecture du courtier pour un compte, dans l'ordre de ``BrokerFactsPort.broker_facts`` : ordres en
    attente, compte, transactions, symboles, puis horloge du serveur et autres comptes. Aucun état entre deux passes."""

    def __init__(
        self,
        *,
        account_ref: str,
        broker: FactsSource,
        clock: Clock,
        mode: TradingMode,
        normalizer: TimestampNormalizer,
        resolve_command: translate.CommandResolver,
        guardian_magic: int | None,
        server_clock: ServerClockProvider | None,
        other_accounts: OtherAccountsProvider | None,
        always_read: frozenset[str] = frozenset(),
        entry_reads: Callable[[], AbstractContextManager[None]] = nullcontext,
        known: Callable[[str], SymbolReading] | None = None,
    ) -> None:
        """``always_read`` : symboles lus à chaque passe. Sans aucun symbole lu, un compte sans position n'a pas d'heure
        du serveur, donc pas de photographie. ``entry_reads`` entoure les seules lectures faites pour l'entrée :
        l'historique, puis les symboles, leurs prix et leurs marges. ``known`` : ce qu'on sait déjà d'un symbole, à la
        place de sa lecture pendant la passe."""
        self._ref = account_ref
        self._broker = broker
        self._clock = clock
        self._mode = mode
        self._normalizer = normalizer
        self._resolve = resolve_command
        self._guardian_magic = guardian_magic
        self._server_clock = server_clock
        self._other_accounts = other_accounts
        self._always_read = always_read
        self._entry_reads = entry_reads
        self._known = known

    def broker_facts(self, account_ref: str, symbol: str | None, others: frozenset[str]) -> BrokerFacts:
        if account_ref != self._ref:
            raise ValueError(f"ce lecteur sert le compte {self._ref}, pas {account_ref}")
        broker = self._broker
        started = self._clock.now()  # avant le premier appel au terminal
        orders = self._guarded("open_orders", broker.open_orders, _READ_ERRORS)
        info = self._guarded("account_info", broker.account_info, _READ_ERRORS)
        terminal = self._guarded("terminal_info", broker.terminal_info, _READ_ERRORS)
        positions = self._guarded("positions", broker.positions, _READ_ERRORS)
        captured = self._clock.now()
        with self._entry_reads():
            raw_deals = self._guarded("history_deals", self._all_deals, _READ_ERRORS)
            symbols, ticks = self._symbols(symbol, orders, positions, info, captured)
        return BrokerFacts(
            resting=None if orders is None else RestingOrders(orders=tuple(map(_resting, orders)), started_at=started),
            account=self._account(info, terminal, positions, ticks, captured),
            deals=self._deals(raw_deals, info, captured),
            symbols=symbols,
            server_clock=self._server_clock_sample(),
            other_accounts=self.read_others(others),
        )

    # ----------------------------------------------------------------------------------------------- lectures

    def _all_deals(self) -> tuple[BrokerDeal, ...]:
        return self._broker.history_deals(0, 2**33)  # tout l'historique, comme l'exige le port

    def _symbols(
        self,
        symbol: str | None,
        orders: tuple[BrokerOrder, ...] | None,
        positions: tuple[BrokerPosition, ...] | None,
        info: BrokerAccountInfo | None,
        captured: datetime,
    ) -> tuple[Mapping[str, SymbolFacts] | None, list[BrokerTick]]:
        """Le symbole jugé, ceux des positions, ceux des ordres en attente et ceux qui sont toujours lus. Sans les
        positions ou sans les ordres, l'ensemble n'est pas connu : ``None``."""
        if orders is None or positions is None:
            return None, []
        names = {p.symbol for p in positions} | {o.symbol for o in orders} | ({symbol} if symbol else set())
        names |= self._always_read
        facts: dict[str, SymbolFacts] = {}
        ticks: list[BrokerTick] = []
        for name in sorted(names):
            seen = self.read_symbol(name, self.read_tick(name), captured) if self._known is None else self._known(name)
            if seen.tick is not None:
                ticks.append(seen.tick)
            facts[name] = SymbolFacts(
                spec=None if seen.spec is None or info is None else self._spec(seen.spec, info, seen.at),
                tick=None if seen.tick is None else self._tick(name, seen.tick),
                margins=seen.margins,
            )
        return facts, ticks

    def read_tick(self, name: str) -> BrokerTick | None:
        return self._guarded("last_tick", _bound(self._broker.last_tick, name), _READ_ERRORS)

    def read_symbol(self, name: str, tick: BrokerTick | None, at: datetime) -> SymbolReading:
        """Ses caractéristiques, puis la marge d'un lot à ce prix. ``at`` : prise avant l'appel. Sans prix, pas de
        marge."""
        spec = self._guarded("symbol_info", _bound(self._broker.symbol_info, name), _READ_ERRORS)
        margins = None if tick is None else self._margins(name, tick, at)
        return SymbolReading(at=at, spec=spec, tick=tick, margins=margins)

    def _margins(self, name: str, raw: BrokerTick, at: datetime) -> Mapping[Side, MarginReading] | None:
        """Marge d'un lot au prix d'ouverture de chaque sens : achat à la demande, vente à l'offre. Un sens illisible :
        aucune marge, jamais une moitié."""
        readings: dict[Side, MarginReading] = {}
        for side, kind in _OPENING:
            price = raw.ask if side is Side.BUY else raw.bid
            per_lot = self._guarded(
                "calc_margin", _bound(self._broker.calc_margin, kind, name, Decimal(1), price), _READ_ERRORS
            )
            if per_lot is None:
                return None
            readings[side] = MarginReading(
                account_ref=self._ref, symbol=name, side=side, per_lot=per_lot, measured_at=at
            )
        return readings

    def _server_clock_sample(self) -> ServerClockSample | None:
        if self._server_clock is None:
            return None
        return self._guarded("server_clock", self._server_clock, _PROVIDER_ERRORS)

    def read_others(self, others: frozenset[str]) -> tuple[AccountSnapshot, ...] | None:
        """Aucun autre compte demandé : réponse vide et exacte, sans lecture. Sinon, le fournisseur ou ``None``."""
        if not others:
            return ()
        if self._other_accounts is None:
            return None
        return self._guarded("other_accounts", _bound(self._other_accounts, others), _PROVIDER_ERRORS)

    # -------------------------------------------------------------------------------------------- conversions

    def _origin(self) -> dict[str, Any]:
        return {"source": self._broker, "mode": self._mode, "account_ref": self._ref}

    def _spec(self, raw: Any, info: BrokerAccountInfo, captured: datetime) -> SymbolSpec | None:
        return self._guarded(
            "symbol_info",
            lambda: translate.symbol_spec(raw, server=info.server, captured_at=captured, **self._origin()),
            _READ_ERRORS,
        )

    def _tick(self, name: str, raw: BrokerTick) -> Tick | None:
        return self._guarded(
            "last_tick",
            lambda: translate.tick(raw, symbol=name, normalizer=self._normalizer, **self._origin()),
            _READ_ERRORS,
        )

    def _account(
        self,
        info: BrokerAccountInfo | None,
        terminal: BrokerTerminalInfo | None,
        positions: tuple[BrokerPosition, ...] | None,
        ticks: list[BrokerTick],
        captured: datetime,
    ) -> AccountSnapshot | None:
        """L'heure du serveur est la valeur brute du plus récent tick lu dans la passe ; sans tick, pas de compte."""
        if info is None or terminal is None or positions is None or not ticks:
            return None
        latest = max(t.time_msc for t in ticks)
        return self._guarded(
            "account",
            lambda: translate.account_snapshot(
                info,
                terminal,
                positions,
                snapshot_id=uuid7(),
                captured_at=captured,
                server_time_raw_msc=latest,
                normalizer=self._normalizer,
                **self._origin(),
            ),
            _READ_ERRORS,
        )

    def _deals(
        self, raw: tuple[BrokerDeal, ...] | None, info: BrokerAccountInfo | None, captured: datetime
    ) -> tuple[DealRecord, ...] | None:
        """Login, serveur et devise du ``account_info`` de la même passe. Une transaction illisible : aucune, car un
        historique partiel cacherait une perte."""
        if raw is None or info is None:
            return None
        return self._guarded(
            "history_deals",
            lambda: tuple(
                translate.deal_record(
                    deal,
                    login=info.login,
                    server=info.server,
                    currency=info.currency,
                    record_id=uuid7(),
                    recorded_at=captured,
                    normalizer=self._normalizer,
                    resolve_command=self._resolve,
                    guardian_magic=self._guardian_magic,
                    **self._origin(),
                )
                for deal in raw
            ),
            _READ_ERRORS,
        )

    # -------------------------------------------------------------------------------------------------- outil

    def _guarded[T](self, piece: str, call: Callable[[], T], errors: tuple[type[Exception], ...]) -> T | None:
        try:
            return call()
        except errors as exc:
            _log.warning("runtime.broker_read_failed", piece=piece, account_ref=self._ref, reason=type(exc).__name__)
            return None


def _bound[T](function: Callable[..., T], *args: Any) -> Callable[[], T]:
    return lambda: function(*args)


def _resting(order: BrokerOrder) -> RestingOrder:
    return RestingOrder(
        ticket=order.ticket,
        symbol=order.symbol,
        side=order.order_type.side,
        volume_lots=order.volume_current,
        price=order.price_open,
        stop_loss=order.stop_loss,
        comment=order.comment,
    )
