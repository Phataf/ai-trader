"""Traduit une commande signée en demande au courtier (jalon 1.7). **Ne lit rien et n'envoie rien.**

Fonction pure : l'appelant fournit ce qu'il vient de lire dans le terminal (``Readings``). Elle rend une
``BrokerRequest`` ou lève ``PreparationRefusedError`` avec un code.

- Ce qui est signé n'est jamais ajusté : volume, sens, prix d'un ordre en attente, écart autorisé
  (``max_deviation_points``). Seuls le stop et l'objectif s'arrondissent au pas de cotation, et seulement vers le prix.
- Une lecture absente, périmée, d'un autre compte ou d'un autre symbole refuse la commande, annulation comprise. Aucune
  valeur par défaut.
- L'âge de la **lecture** compte toujours ; l'âge de la **cotation** ne compte que pour une entrée. Sur un marché calme,
  relire rend le même vieux prix : l'exiger récent retiendrait une fermeture ou un stop plus serré, donc garderait un
  risque plus grand. Le serveur juge lui aussi ces demandes sur la dernière cotation.
- **Prix sans heure** (``UndatedPrice``) : l'heure du serveur est refusée. Une fermeture part quand même, si le prix est
  prouvé vivant : son repère brut a changé depuis moins que l'âge admis. Une entrée ou un déplacement de stop est
  refusé ; l'ancien stop reste chez le courtier.
- **Fermer au dernier prix connu** (``close_at_last_price``, ADR 0058, § 8) : option donnée à la construction d'un
  service. Une fermeture part alors même si le prix du symbole est immobile et sans heure ; sans aucun prix du symbole,
  elle part au dernier prix de la position, lu avec elle. Un prix de position nul, négatif ou non fini est un refus
  nommé. Entrées et déplacements de stop gardent leurs refus. Sans l'option, rien ne change.
- L'échéance d'un ordre en attente s'écrit à l'heure du serveur, avec l'écart d'aujourd'hui. Si l'heure change avant
  elle, aux États-Unis ou en Europe, l'ordre est refusé ; il n'est jamais remplacé par un ordre sans échéance.
- Une entrée que le symbole ne permettrait pas de fermer au marché est refusée, ordre en attente compris.
- La position est comparée à celle que le contrôle a signée. Le stop ne compte que pour un déplacement de stop : un stop
  changé ne doit jamais retenir une fermeture.

**Réservé aux données ``SIMULATED``** : toute autre provenance est refusée, et aucun point d'entrée n'appelle ce module.
Lever ce refus est une décision à part, après la revue de la coordination et l'accord du propriétaire.

Limite : la commande signée ne porte ni le prix vu par le Risk Engine ni le risque approuvé. Si le prix s'éloigne du
stop entre la décision et l'envoi, le risque réel dépasse celui qui a été approuvé, et rien ici ne peut le voir.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final

from traderia.core.clock_changes import ClockRulesMissingError, crosses_clock_change
from traderia.core.contracts import DataOrigin, ManagementCommand, OrderCommand, Side, SymbolSpec, Tick
from traderia.core.contracts.enums import ExpirationMode, FillingMode, ManagementAction, OrderType
from traderia.core.ports import (
    BrokerOrder,
    BrokerOrderType,
    BrokerPosition,
    BrokerRequest,
    FillingPolicy,
    OrderState,
    TimePolicy,
    TradeAction,
)

ZERO: Final = Decimal(0)
_LONG_ONLY, _SHORT_ONLY, _FULL = 1, 2, 4  # SYMBOL_TRADE_MODE ; 0 fermé, 3 clôtures seulement
_ENTRY_SIDES: Final = {
    _LONG_ONLY: frozenset({Side.BUY}),
    _SHORT_ONLY: frozenset({Side.SELL}),
    _FULL: frozenset({Side.BUY, Side.SELL}),
}
_MARKET: Final = {Side.BUY: BrokerOrderType.BUY, Side.SELL: BrokerOrderType.SELL}
_PENDING: Final = {
    (Side.BUY, OrderType.LIMIT): BrokerOrderType.BUY_LIMIT,
    (Side.BUY, OrderType.STOP): BrokerOrderType.BUY_STOP,
    (Side.SELL, OrderType.LIMIT): BrokerOrderType.SELL_LIMIT,
    (Side.SELL, OrderType.STOP): BrokerOrderType.SELL_STOP,
}
_BELOW_PRICE: Final = frozenset({BrokerOrderType.BUY_LIMIT, BrokerOrderType.SELL_STOP})
_ACTIVE: Final = frozenset({OrderState.STARTED, OrderState.PLACED, OrderState.PARTIAL})
_CLOSES: Final = frozenset({ManagementAction.CLOSE, ManagementAction.PARTIAL_CLOSE})


class PreparationRefusedError(ValueError):
    """Commande impossible à traduire sans rien inventer ; rien n'a été transmis. Le message n'a aucune valeur lue."""

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        super().__init__(f"{code} : {detail}")


@dataclass(frozen=True, slots=True, kw_only=True)
class PreparationLimits:
    """Âges admis, donnés par la configuration : aucun n'a de valeur par défaut."""

    read_max_age_seconds: int  # âge de la lecture du terminal, exigé pour toute action
    quote_max_age_seconds: int  # âge de la dernière cotation, exigé pour une entrée, ou d'une fermeture sans heure
    spec_max_age_seconds: int
    clock_skew_seconds: int

    def __post_init__(self) -> None:
        for name, low, high in (
            ("read_max_age_seconds", 1, 30),
            ("quote_max_age_seconds", 1, 60),
            ("spec_max_age_seconds", 1, 86_400),
            ("clock_skew_seconds", 0, 10),
        ):
            if not low <= getattr(self, name) <= high:
                raise ValueError(f"{name} hors bornes [{low}, {high}]")


@dataclass(frozen=True, slots=True, kw_only=True)
class UndatedPrice:
    """Dernier prix d'un symbole dont l'heure est refusée. Il ne sert qu'à fermer."""

    account_ref: str
    symbol: str
    bid: Decimal
    ask: Decimal
    data_origin: DataOrigin
    unchanged_seconds: float | None  # depuis le dernier changement du repère brut ; ``None`` : jamais vu changer

    def __post_init__(self) -> None:
        """Les contrôles d'un prix daté (``Tick``) : l'heure manque, le prix doit rester possible."""
        if not (self.bid.is_finite() and self.ask.is_finite()) or self.bid <= 0 or self.ask < self.bid:
            raise ValueError("prix sans heure impossible : nul, négatif, non fini ou croisé")

    def lives(self, max_age_seconds: int) -> bool:
        return self.unchanged_seconds is not None and 0 <= self.unchanged_seconds <= max_age_seconds


@dataclass(frozen=True, slots=True, kw_only=True)
class Readings:
    """Ce que l'appelant vient de lire dans le terminal ; ``None`` : lecture absente ou en échec, jamais « vide »."""

    now: datetime
    read_at: datetime  # instant de la plus ancienne des lectures ci-dessous, à l'horloge de l'appelant
    account_ref: str  # compte, identifiant et serveur constatés par la session qui a lu
    login: int
    server: str
    data_origin: DataOrigin
    spec: SymbolSpec | None
    tick: Tick | None
    positions: tuple[BrokerPosition, ...] | None
    orders: tuple[BrokerOrder, ...] | None
    undated: UndatedPrice | None = None  # le prix, quand son heure est refusée ; ``tick`` est alors ``None``


def prepare_request(
    command: OrderCommand | ManagementCommand,
    readings: Readings,
    limits: PreparationLimits,
    *,
    close_at_last_price: bool = False,
) -> BrokerRequest:
    if readings.data_origin is not DataOrigin.SIMULATED:
        raise _not_simulated()
    _check_session(command, readings, limits)
    if isinstance(command, ManagementCommand) and command.action is ManagementAction.CANCEL_PENDING:
        return _cancellation(command, readings)  # ni prix ni caractéristiques : rien ne doit retenir une annulation
    market = _market(command, readings, limits, last_price=close_at_last_price and _closes(command))
    if isinstance(command, OrderCommand):
        tick = _dated(market)
        if not _recent(tick.time_utc, readings.now, limits.quote_max_age_seconds, limits):
            raise PreparationRefusedError("QUOTE_STALE", "dernière cotation trop ancienne pour une entrée")
        return _entry(command, market, tick, readings.now)
    position = _position(command, readings)
    if command.action is ManagementAction.MOVE_STOP:
        _dated(market)
        return _stop_move(command, position, market)
    return _close(command, position, market)


# --- lectures -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Market:
    """Prix et caractéristiques vérifiés : présents, du bon compte et du bon symbole. Seul l'âge du prix est à part."""

    spec: SymbolSpec
    tick: Tick | UndatedPrice

    @property
    def minimum_distance(self) -> Decimal:
        """Distance minimale d'un stop ; l'écart des prix si le symbole n'en annonce pas (H-XM-LIM-STOPS-ZERO)."""
        announced = self.spec.stops_level_points * self.spec.point
        return announced if announced > ZERO else self.tick.ask - self.tick.bid

    def to_open(self, side: Side) -> Decimal:
        return self.tick.ask if side is Side.BUY else self.tick.bid

    def to_close(self, side: Side) -> Decimal:
        """Prix de fermeture d'une position de ce sens : celui qui déclenche aussi son stop et son objectif."""
        return self.tick.bid if side is Side.BUY else self.tick.ask


def _not_simulated() -> PreparationRefusedError:
    return PreparationRefusedError("NOT_SIMULATED", "préparation réservée aux données simulées")


def _recent(at: datetime, now: datetime, max_age_seconds: int, limits: PreparationLimits) -> bool:
    return -timedelta(seconds=limits.clock_skew_seconds) <= now - at <= timedelta(seconds=max_age_seconds)


def _check_session(command: OrderCommand | ManagementCommand, readings: Readings, limits: PreparationLimits) -> None:
    """Positions et ordres ne portent ni compte ni date : c'est la session qui les a lus qui en répond."""
    read_by = (readings.account_ref, readings.login, readings.server)
    if read_by != (command.account_ref, command.expected_login, command.expected_server):
        raise PreparationRefusedError("SESSION_FOREIGN", "lectures d'un autre compte ou serveur")
    if not _recent(readings.read_at, readings.now, limits.read_max_age_seconds, limits):
        raise PreparationRefusedError("READ_STALE", "lecture du terminal périmée ou datée dans le futur")


def _market(
    command: OrderCommand | ManagementCommand, readings: Readings, limits: PreparationLimits, *, last_price: bool
) -> _Market:
    """``last_price`` : le dernier prix connu suffit, sinon celui de la position. Les caractéristiques se jugent avant
    ce dernier : leur absence est le motif le plus grave."""
    spec, tick = readings.spec, readings.tick or readings.undated
    if spec is None:
        raise PreparationRefusedError("SPEC_MISSING", "caractéristiques du symbole absentes")
    if tick is None and not last_price:
        raise PreparationRefusedError("PRICE_MISSING", "prix absent")
    target = (command.account_ref, command.symbol)
    if (spec.account_ref, spec.symbol) != target or spec.server != command.expected_server:
        raise PreparationRefusedError("SPEC_FOREIGN", "caractéristiques d'un autre compte, serveur ou symbole")
    if tick is not None and (tick.account_ref, tick.symbol) != target:
        raise PreparationRefusedError("PRICE_FOREIGN", "prix d'un autre compte ou symbole")
    if {read.data_origin for read in (spec, tick) if read is not None} != {readings.data_origin}:
        raise _not_simulated()
    if not _recent(spec.captured_at, readings.now, limits.spec_max_age_seconds, limits):
        raise PreparationRefusedError("SPEC_STALE", "caractéristiques périmées ou datées dans le futur")
    if tick is None:
        return _Market(spec, _last_price_of_the_position(command, readings))
    proven = last_price or not isinstance(tick, UndatedPrice) or tick.lives(limits.quote_max_age_seconds)
    if _closes(command) and not proven:
        raise PreparationRefusedError("PRICE_UNPROVEN", "prix sans heure, dont aucun changement récent n'est constaté")
    return _Market(spec, tick)


def _last_price_of_the_position(command: OrderCommand | ManagementCommand, readings: Readings) -> UndatedPrice:
    """Le terminal donne avec chaque position le prix qui la fermerait. Il n'a pas d'heure, et sert des deux côtés."""
    if not isinstance(command, ManagementCommand):  # une entrée n'a pas de position
        raise PreparationRefusedError("PRICE_MISSING", "prix absent")
    price = _position(command, readings).current_price
    if not price.is_finite() or price <= ZERO:
        raise PreparationRefusedError("POSITION_PRICE_MISSING", "ni prix du symbole, ni prix de la position")
    return UndatedPrice(
        account_ref=command.account_ref,
        symbol=command.symbol,
        bid=price,
        ask=price,
        data_origin=readings.data_origin,
        unchanged_seconds=None,
    )


def _closes(command: OrderCommand | ManagementCommand) -> bool:
    return isinstance(command, ManagementCommand) and command.action in _CLOSES


def _dated(market: _Market) -> Tick:
    if isinstance(market.tick, UndatedPrice):
        raise PreparationRefusedError("PRICE_UNDATED", "heure du prix refusée : seule une fermeture peut partir")
    return market.tick


def _position(command: ManagementCommand, readings: Readings) -> BrokerPosition:
    if readings.positions is None:
        raise PreparationRefusedError("POSITIONS_UNREAD", "positions non lues")
    for position in readings.positions:
        if (position.ticket, position.symbol) == (command.position_ticket, command.symbol):
            break
    else:
        raise PreparationRefusedError("POSITION_NOT_FOUND", "position visée absente du terminal")
    if (position.side, position.volume) != (command.position_side, command.position_volume_lots):
        raise PreparationRefusedError("POSITION_CHANGED", "sens ou volume différent de la commande signée")
    return position


# --- prix et volumes ------------------------------------------------------------------------------------------------


def _toward(price: Decimal, *, upward: bool, spec: SymbolSpec) -> Decimal:
    """Pas de cotation le plus proche dans le sens demandé. Un pas que le symbole ne peut pas écrire est refusé."""
    beyond = price % spec.tick_size
    rounded = price if beyond == ZERO else price - beyond + (spec.tick_size if upward else ZERO)
    if rounded != round(rounded, spec.digits):
        raise PreparationRefusedError("SPEC_INCOHERENT", "pas de cotation plus fin que les décimales du symbole")
    return rounded


def _checked_stop(side: Side, signed: Decimal, reference: Decimal, market: _Market) -> Decimal:
    """Stop arrondi vers le prix, relu ensuite : jamais plus large que le stop signé, jamais trop près du prix."""
    buy = side is Side.BUY
    stop = _toward(signed, upward=buy, spec=market.spec)
    if stop < signed if buy else stop > signed:
        raise PreparationRefusedError("STOP_WIDENED", "l'arrondi éloignerait le stop")
    gap = reference - stop if buy else stop - reference
    if gap <= ZERO or gap < market.minimum_distance:
        raise PreparationRefusedError("STOP_TOO_CLOSE", "stop sous la distance minimale, ou du mauvais côté")
    return stop


def _checked_target(side: Side, signed: Decimal | None, reference: Decimal, market: _Market) -> Decimal | None:
    if signed is None:
        return None
    buy = side is Side.BUY
    target = _toward(signed, upward=not buy, spec=market.spec)
    gap = target - reference if buy else reference - target
    if gap <= ZERO or gap < market.minimum_distance:
        raise PreparationRefusedError("TARGET_TOO_CLOSE", "objectif sous la distance minimale, ou du mauvais côté")
    return target


def _check_volume(volume: Decimal, spec: SymbolSpec, *, ceiling: bool = True) -> None:
    if volume % spec.volume_step != ZERO:
        raise PreparationRefusedError("VOLUME_OFF_STEP", "volume non multiple du pas")
    if volume < spec.volume_min or (ceiling and volume > spec.volume_max):
        raise PreparationRefusedError("VOLUME_OUT_OF_RANGE", "volume hors des bornes du symbole")


def _market_filling(spec: SymbolSpec) -> FillingPolicy:
    """Tout ou rien de préférence : une exécution partielle laisse un volume à traiter."""
    if FillingMode.FOK in spec.filling_modes:
        return FillingPolicy.FOK
    if FillingMode.IOC in spec.filling_modes:
        return FillingPolicy.IOC
    raise PreparationRefusedError("FILLING_UNAVAILABLE", "ni FOK ni IOC annoncé par le symbole")


# --- entrées --------------------------------------------------------------------------------------------------------


def _entry(command: OrderCommand, market: _Market, tick: Tick, now: datetime) -> BrokerRequest:
    if command.side not in _ENTRY_SIDES.get(market.spec.trade_mode, frozenset()):
        raise PreparationRefusedError("ENTRY_NOT_ALLOWED", "entrée interdite par le mode de négociation du symbole")
    _check_volume(command.volume_lots, market.spec)
    filling = _market_filling(market.spec)  # même pour un ordre en attente : il faudra pouvoir fermer au marché
    if command.order_type is not OrderType.MARKET:
        return _pending(command, market, tick, now)
    reference = market.to_close(command.side)
    return BrokerRequest(
        action=TradeAction.DEAL,
        symbol=command.symbol,
        order_type=_MARKET[command.side],
        volume=command.volume_lots,
        price=market.to_open(command.side),
        stop_loss=_checked_stop(command.side, command.stop_loss, reference, market),
        take_profit=_checked_target(command.side, command.take_profit, reference, market),
        deviation_points=command.max_deviation_points,
        magic=command.magic,
        comment=command.comment,
        filling=filling,
    )


def _pending(command: OrderCommand, market: _Market, tick: Tick, now: datetime) -> BrokerRequest:
    assert command.price is not None  # noqa: S101 (garanti par OrderCommand)
    price, order_type = command.price, _PENDING[command.side, command.order_type]
    if _toward(price, upward=False, spec=market.spec) != price:
        raise PreparationRefusedError("PRICE_OFF_GRID", "prix signé entre deux pas de cotation")
    current = market.to_open(command.side)
    gap = current - price if order_type in _BELOW_PRICE else price - current
    if gap <= ZERO or gap < market.minimum_distance:
        raise PreparationRefusedError("PRICE_TOO_CLOSE", "prix d'entrée dépassé ou sous la distance minimale")
    time_policy, expiration = _expiry(command, market.spec, tick, now)
    return BrokerRequest(
        action=TradeAction.PENDING,
        symbol=command.symbol,
        order_type=order_type,
        volume=command.volume_lots,
        price=price,
        stop_loss=_checked_stop(command.side, command.stop_loss, price, market),
        take_profit=_checked_target(command.side, command.take_profit, price, market),
        deviation_points=command.max_deviation_points,
        magic=command.magic,
        comment=command.comment,
        filling=FillingPolicy.RETURN,  # seul mode d'un ordre en attente (H-SYM-02)
        time_policy=time_policy,
        expiration=expiration,
    )


def _expiry(command: OrderCommand, spec: SymbolSpec, tick: Tick, now: datetime) -> tuple[TimePolicy, int | None]:
    """Échéance en heure du serveur, dont le décalage vient du prix lui-même (heure brute et heure UTC). Il ne vaut que
    jusqu'au prochain changement d'heure."""
    assert command.pending_expires_at is not None  # noqa: S101 (garanti par OrderCommand)
    if spec.accepts_server_side_expiry:
        _check_no_clock_change(now, command.pending_expires_at)
        offset = round(tick.time_msc / 1000 - tick.time_utc.timestamp())
        return TimePolicy.SPECIFIED, int(command.pending_expires_at.timestamp()) + offset
    if ExpirationMode.GTC in spec.expiration_modes:
        return TimePolicy.GTC, None  # le système l'annulera lui-même (ManagementReason.PENDING_EXPIRY)
    raise PreparationRefusedError("EXPIRY_UNAVAILABLE", "aucune échéance utilisable pour un ordre en attente")


def _check_no_clock_change(now: datetime, expires_at: datetime) -> None:
    try:
        crosses = crosses_clock_change(now, expires_at)
    except ClockRulesMissingError as error:
        raise PreparationRefusedError("EXPIRY_CLOCK_UNKNOWN", "changements d'heure inconnus sur ce poste") from error
    if crosses:
        raise PreparationRefusedError(
            "EXPIRY_CROSSES_CLOCK_CHANGE", "échéance après un changement d'heure aux États-Unis ou en Europe"
        )


# --- gestion --------------------------------------------------------------------------------------------------------


def _close(command: ManagementCommand, position: BrokerPosition, market: _Market) -> BrokerRequest:
    volume = position.volume
    if command.action is ManagementAction.PARTIAL_CLOSE:
        assert command.close_volume_lots is not None  # noqa: S101 (garanti par ManagementCommand)
        volume = command.close_volume_lots
        for part in (volume, position.volume - volume):  # ce qui part, et ce qui reste
            _check_volume(part, market.spec, ceiling=False)
    side = Side.SELL if position.side is Side.BUY else Side.BUY
    return BrokerRequest(
        action=TradeAction.DEAL,
        symbol=command.symbol,
        order_type=_MARKET[side],
        volume=volume,
        price=market.to_close(position.side),
        deviation_points=command.max_deviation_points,
        magic=command.magic,
        comment=command.comment,
        filling=_market_filling(market.spec),
        position_ticket=position.ticket,
    )


def _stop_move(command: ManagementCommand, position: BrokerPosition, market: _Market) -> BrokerRequest:
    assert command.new_stop_loss is not None  # noqa: S101 (garanti par ManagementCommand)
    if position.stop_loss is None or position.stop_loss != command.current_stop_loss:
        raise PreparationRefusedError("POSITION_CHANGED", "stop différent de la commande signée")
    # la commande garantit un nouveau stop plus proche que le stop signé, et l'arrondi ne l'éloigne pas
    return BrokerRequest(
        action=TradeAction.SLTP,
        symbol=command.symbol,
        position_ticket=position.ticket,
        stop_loss=_checked_stop(position.side, command.new_stop_loss, market.to_close(position.side), market),
        take_profit=position.take_profit,  # sinon le serveur l'effacerait
        magic=command.magic,
        comment=command.comment,
    )


def _cancellation(command: ManagementCommand, readings: Readings) -> BrokerRequest:
    if readings.orders is None:
        raise PreparationRefusedError("ORDERS_UNREAD", "ordres en attente non lus")
    found = any(
        (order.ticket, order.symbol) == (command.order_ticket, command.symbol) and order.state in _ACTIVE
        for order in readings.orders
    )
    if not found:
        raise PreparationRefusedError("ORDER_NOT_FOUND", "ordre visé absent ou terminé")
    return BrokerRequest(
        action=TradeAction.REMOVE,
        symbol=command.symbol,
        order_ticket=command.order_ticket,
        magic=command.magic,
        comment=command.comment,
    )
