"""Adaptateur MetaTrader 5 : implémentation du port courtier sur le paquet officiel ``MetaTrader5`` (ADR 0003).

Le module MetaTrader5 est INJECTÉ (``load_official_module()`` en production, module simulé dans les tests) : la
logique se teste sans terminal. Ce que l'adaptateur garantit :

- **compte vérifié avant tout** : ``connect`` refuse un numéro ou un serveur absents de la configuration de démo
  avant même d'appeler ``initialize`` ; juste après, il compare le compte rapporté (mode DÉMO, numéro, serveur, devise,
  levier, couverture, stop-out en pourcentage) et ferme la session au moindre écart. Un compte réel est toujours
  refusé (ADR 0006, 0026) ; aucune requête de marché ou de trading avant la vérification ;
- **provenance authentique** (ADR 0034) : ``XM_DEMO`` seulement si le module est le paquet officiel installé ET le
  compte vérifié ; un module simulé donne ``SIMULATED`` ;
- **lecture seule par défaut** : ``check`` et ``send`` sont refusés, avant tout appel, tant que l'adaptateur n'a pas
  été construit avec ``trading_enabled=True`` (aucun test de connexion ne transmet d'ordre) ;
- **non-transmission certaine ou issue inconnue** : ``send`` ne lève ``BrokerDisconnectedError`` que si la session
  est constatée perdue AVANT l'appel à ``order_send`` (session fermée, ou ``terminal_info`` sans réponse ou sans
  liaison au serveur juste avant). Une exception ou une réponse vide d'``order_send`` donne une issue INCONNUE ;
- **codes de retour conservés** : ``retcode`` brut et commentaire du serveur repris tels quels, ``retcode_external``
  journalisé ; code ``last_error`` conservé dans chaque erreur ;
- **limites de requêtes** appliquées avant chaque appel (``RateLimiter``) ;
- **valeurs brutes** : heures du serveur non converties, flottants convertis en ``Decimal`` par leur écriture la plus
  courte (``repr``), 0 de MT5 pour « absent » traduit en ``None``.

Aucune méthode ne retire, ne dépose, ne transfère de fonds ni ne modifie le compte (règle absolue 1) ; aucune requête
MT5 complète ni aucun identifiant secret n'est journalisé. Les traductions en contrats (``SymbolSpec``,
``AccountSnapshot``, ``DealRecord``...) attendent les contrats v2 (ADR 0034) et ne sont pas ici.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from enum import IntEnum
from typing import Any, Final, Protocol

from traderia.config.loading import ConfigError
from traderia.control.exits import ExitDuty
from traderia.control.keys import HmacKeyRing
from traderia.core.contracts.account import TRADE_MODE_BY_RAW
from traderia.core.contracts.enums import DataOrigin, ReportedTradeMode, RequestCategory, Side
from traderia.core.contracts.market import Timeframe
from traderia.core.contracts.orders import ManagementCommand, OrderCommand
from traderia.core.ports import (
    BarColumns,
    BrokerAccountInfo,
    BrokerCheckResult,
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
    FillingPolicy,
    OrderState,
    SecretValue,
    TickColumns,
    TimePolicy,
)
from traderia.core.signing import SignatureError
from traderia.observability.logging import get_logger

from .accounts import DemoAccountConfig, check_account
from .errors import (
    AccountVerificationError,
    AttestationError,
    ErrorKind,
    Mt5ConnectionError,
    Mt5Error,
    Mt5LastError,
    NotVerifiedError,
    UnknownOrder,
    UnknownOrdersError,
    UnsupportedBrokerValueError,
    WrongThreadError,
)
from .lease_window import LeaseProof, lease_fresh_at
from .official import is_official_module
from .rate_limit import RateLimiter, declares_exit, is_exit_request

_log = get_logger(__name__)

# Constantes du paquet MetaTrader5 (vérifiées contre le paquet officiel par tests/unit/test_mt5_official.py).
COPY_TICKS_ALL: Final = -1
TIMEFRAME_CODES: Final[dict[str, int]] = {"M1": 1, "M5": 5, "M15": 15, "H1": 16385, "D1": 16408}
ACCOUNT_STOPOUT_MODE_PERCENT: Final = 0
POSITION_TYPE_BUY: Final = 0
DEFAULT_TIMEOUT_MS: Final = 60_000


class Mt5Module(Protocol):
    """Fonctions du paquet MetaTrader5 utilisées par l'adaptateur (paquet officiel ou module simulé)."""

    def initialize(self, path: str, **kwargs: Any) -> bool: ...
    def shutdown(self) -> None: ...
    def last_error(self) -> tuple[int, str]: ...
    def version(self) -> Any: ...
    def account_info(self) -> Any: ...
    def terminal_info(self) -> Any: ...
    def symbols_get(self) -> Any: ...
    def symbol_info(self, symbol: str) -> Any: ...
    def symbol_select(self, symbol: str, enable: bool) -> bool: ...
    def symbol_info_tick(self, symbol: str) -> Any: ...
    def copy_ticks_range(self, symbol: str, date_from: int, date_to: int, flags: int) -> Any: ...
    def copy_rates_range(self, symbol: str, timeframe: int, date_from: int, date_to: int) -> Any: ...
    def order_calc_margin(self, action: int, symbol: str, volume: float, price: float) -> Any: ...
    def positions_get(self, **kwargs: Any) -> Any: ...
    def orders_get(self, **kwargs: Any) -> Any: ...
    def history_orders_get(self, date_from: int, date_to: int, **kwargs: Any) -> Any: ...
    def history_deals_get(self, date_from: int, date_to: int, **kwargs: Any) -> Any: ...
    def order_check(self, request: dict[str, Any]) -> Any: ...
    def order_send(self, request: dict[str, Any]) -> Any: ...


class TradingDisabledError(BrokerError):
    """``check`` ou ``send`` sur un adaptateur en lecture seule : refusé avant tout appel, rien n'a été transmis."""


class Mt5OutcomeUnknownError(BrokerOutcomeUnknownError):
    """Issue inconnue d'un ``order_send`` ; conserve le code ``last_error`` quand il existe."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message if code is None else f"{message} (code {code})")
        self.code = code


class ExitReadsError(RuntimeError):
    """Bloc de lectures, d'une sortie ou d'une entrée, ouvert dans un autre : une erreur de code, jamais un état du
    marché."""


@dataclass(slots=True)
class _EntryReads:
    """Un bloc ``entry_reads`` ouvert."""

    stopped_by: int | None = None  # code du premier échec passager


def dec(value: float) -> Decimal:
    """Flottant MT5 en ``Decimal`` par son écriture la plus courte (``1.10234`` et non ``1.1023399999...``)."""
    return Decimal(repr(float(value)))


def _opt_dec(value: float) -> Decimal | None:
    return None if float(value) == 0.0 else dec(value)


def _opt_int(value: int) -> int | None:
    return None if int(value) == 0 else int(value)


def _matches(item_magic: int, item_comment: str, magic: int | None, comment: str | None) -> bool:
    return (magic is None or item_magic == magic) and (comment is None or item_comment == comment)


def _enum[E](enum_type: Callable[[int], E], value: int, what: str, ticket: int) -> E:
    try:
        return enum_type(int(value))
    except ValueError as exc:
        raise UnsupportedBrokerValueError(f"{what} {value} non pris en charge (ticket {ticket})") from exc


# ----------------------------------------------------------------------------------------------------- conversions


def account_from_mt5(raw: Any) -> BrokerAccountInfo:
    margin = dec(raw.margin)
    return BrokerAccountInfo(
        login=int(raw.login),
        server=str(raw.server),
        currency=str(raw.currency),
        leverage=int(raw.leverage),
        trade_mode_raw=int(raw.trade_mode),
        margin_mode_raw=int(raw.margin_mode),
        balance=dec(raw.balance),
        equity=dec(raw.equity),
        margin=margin,
        free_margin=dec(raw.margin_free),
        margin_level_pct=None if margin == 0 else dec(raw.margin_level),
        margin_so_call_pct=dec(raw.margin_so_call),
        margin_so_so_pct=dec(raw.margin_so_so),
        trade_allowed=bool(raw.trade_allowed),
        trade_expert=bool(raw.trade_expert),
        limit_orders=int(raw.limit_orders),
    )


def terminal_from_mt5(raw: Any) -> BrokerTerminalInfo:
    return BrokerTerminalInfo(
        connected=bool(raw.connected), trade_allowed=bool(raw.trade_allowed), build=int(raw.build)
    )


def symbol_from_mt5(raw: Any) -> BrokerSymbolInfo:
    return BrokerSymbolInfo(
        name=str(raw.name),
        description=str(raw.description),
        path=str(raw.path),
        currency_base=str(raw.currency_base),
        currency_profit=str(raw.currency_profit),
        currency_margin=str(raw.currency_margin),
        digits=int(raw.digits),
        point=dec(raw.point),
        contract_size=dec(raw.trade_contract_size),
        tick_size=dec(raw.trade_tick_size),
        tick_value=dec(raw.trade_tick_value),
        volume_min=dec(raw.volume_min),
        volume_max=dec(raw.volume_max),
        volume_step=dec(raw.volume_step),
        stops_level_points=int(raw.trade_stops_level),
        freeze_level_points=int(raw.trade_freeze_level),
        trade_mode=int(raw.trade_mode),
        execution_mode_raw=int(raw.trade_exemode),
        filling_flags_raw=int(raw.filling_mode),
        expiration_flags_raw=int(raw.expiration_mode),
        order_flags_raw=int(raw.order_mode),
        calc_mode_raw=int(raw.trade_calc_mode),
        spread_points=int(raw.spread),
        spread_floating=bool(raw.spread_float),
        margin_initial=dec(raw.margin_initial),
        margin_maintenance=dec(raw.margin_maintenance),
        swap_long=dec(raw.swap_long),
        swap_short=dec(raw.swap_short),
        swap_mode=int(raw.swap_mode),
        swap_rollover3days_raw=int(raw.swap_rollover3days),
        visible=bool(raw.visible),
    )


def tick_from_mt5(raw: Any) -> BrokerTick:
    return BrokerTick(
        time_msc=int(raw.time_msc),
        bid=dec(raw.bid),
        ask=dec(raw.ask),
        last=_opt_dec(raw.last),
        volume=_opt_dec(raw.volume_real),
        flags=int(raw.flags),
    )


def position_from_mt5(raw: Any) -> BrokerPosition:
    return BrokerPosition(
        ticket=int(raw.ticket),
        identifier=int(raw.identifier),
        symbol=str(raw.symbol),
        side=Side.BUY if int(raw.type) == POSITION_TYPE_BUY else Side.SELL,
        volume=dec(raw.volume),
        open_price=dec(raw.price_open),
        current_price=dec(raw.price_current),
        stop_loss=_opt_dec(raw.sl),
        take_profit=_opt_dec(raw.tp),
        open_time_msc=int(raw.time_msc),
        magic=int(raw.magic),
        comment=str(raw.comment),
        profit=dec(raw.profit),
        swap=dec(raw.swap),
        reason_raw=int(raw.reason),
    )


def order_from_mt5(raw: Any) -> BrokerOrder:
    ticket = int(raw.ticket)
    return BrokerOrder(
        ticket=ticket,
        symbol=str(raw.symbol),
        order_type=_enum(BrokerOrderType, raw.type, "type d'ordre", ticket),
        state=_enum(OrderState, raw.state, "état d'ordre", ticket),
        volume_initial=dec(raw.volume_initial),
        volume_current=dec(raw.volume_current),
        price_open=dec(raw.price_open),
        stop_loss=_opt_dec(raw.sl),
        take_profit=_opt_dec(raw.tp),
        setup_time_msc=int(raw.time_setup_msc),
        done_time_msc=_opt_int(raw.time_done_msc),
        time_policy=_enum(TimePolicy, raw.type_time, "durée de validité", ticket),
        expiration=_opt_int(raw.time_expiration),
        filling=_enum(FillingPolicy, raw.type_filling, "politique de remplissage", ticket),
        magic=int(raw.magic),
        comment=str(raw.comment),
        position_ticket=_opt_int(raw.position_id),
        reason_raw=int(raw.reason),
    )


_STRANGE_TYPES: Final = {6: UnknownOrder.STOP_LIMIT, 7: UnknownOrder.STOP_LIMIT, 8: UnknownOrder.CLOSE_BY}
_STRANGE_STATES: Final = dict.fromkeys((7, 8, 9), UnknownOrder.CHANGING)


def _why_unknown(raw: Any) -> UnknownOrder:
    """Plusieurs valeurs inconnues : celle que personne n'attend l'emporte, puis le type sur l'état, qui passe."""
    fields: tuple[tuple[type[IntEnum], Any, Mapping[int, UnknownOrder]], ...] = (
        (BrokerOrderType, raw.type, _STRANGE_TYPES),
        (OrderState, raw.state, _STRANGE_STATES),
        (TimePolicy, raw.type_time, {}),
        (FillingPolicy, raw.type_filling, {}),
    )
    causes = [
        strange.get(int(value), UnknownOrder.OTHER) for known, value, strange in fields if int(value) not in known
    ]
    return UnknownOrder.OTHER if UnknownOrder.OTHER in causes else next(iter(causes), UnknownOrder.OTHER)


def deal_from_mt5(raw: Any) -> BrokerDeal:
    return BrokerDeal(
        ticket=int(raw.ticket),
        order_ticket=_opt_int(raw.order),
        position_ticket=_opt_int(raw.position_id),
        time_msc=int(raw.time_msc),
        type_raw=int(raw.type),
        entry_raw=int(raw.entry),
        reason_raw=int(raw.reason),
        symbol=str(raw.symbol),
        volume=dec(raw.volume),
        price=dec(raw.price),
        profit=dec(raw.profit),
        commission=dec(raw.commission),
        swap=dec(raw.swap),
        fee=dec(raw.fee),
        magic=int(raw.magic),
        comment=str(raw.comment),
    )


def request_to_mt5(request: BrokerRequest) -> dict[str, Any]:
    """``MqlTradeRequest`` du paquet : seuls les champs renseignés ; ``sl``/``tp`` à 0 = absents (MT5)."""
    payload: dict[str, Any] = {
        "action": int(request.action),
        "symbol": request.symbol,
        "magic": request.magic,
        "comment": request.comment,
        "deviation": request.deviation_points,
        "type_filling": int(request.filling),
        "type_time": int(request.time_policy),
        "sl": float(request.stop_loss) if request.stop_loss is not None else 0.0,
        "tp": float(request.take_profit) if request.take_profit is not None else 0.0,
    }
    if request.order_type is not None:
        payload["type"] = int(request.order_type)
    if request.volume is not None:
        payload["volume"] = float(request.volume)
    if request.price is not None:
        payload["price"] = float(request.price)
    if request.expiration is not None:
        payload["expiration"] = request.expiration
    if request.position_ticket is not None:
        payload["position"] = request.position_ticket
    if request.order_ticket is not None:
        payload["order"] = request.order_ticket
    return payload


def _rows(raw: Any) -> Iterable[Any]:
    return () if raw is None else raw


# ------------------------------------------------------------------------------------------------------ adaptateur


@dataclass(frozen=True, slots=True)
class SessionProvenance:
    """Attestation d'une lecture : provenance du port, compte, session vérifiée, terminal et paquet."""

    data_origin: DataOrigin
    account_ref: str
    session_epoch: int
    terminal_build: int
    module_version: str


class Mt5Broker:
    """Port courtier sur un module MetaTrader5 injecté, pour UN compte de démo configuré (ADR 0003)."""

    def __init__(
        self,
        module: Mt5Module,
        expected: DemoAccountConfig,
        limiter: RateLimiter,
        *,
        trading_enabled: bool = False,
        timeout_ms: int = DEFAULT_TIMEOUT_MS,
        monotonic: Callable[[], float] = time.monotonic,
        lease: LeaseProof | None = None,
    ) -> None:
        """``lease`` : preuve du bail du terminal, sur la même horloge que ``monotonic``. En trading, sans elle, aucun
        envoi ne part (risque A) ; hors trading, rien ne s'envoie et elle peut manquer."""
        if not isinstance(expected, DemoAccountConfig):  # mypy ne protège pas un appelant non typé
            raise ConfigError("compte simulé, ou type inconnu : le connecteur XM exige un compte de démo XM")
        self._mt5 = module
        self._expected = expected.require_filled()
        self._limiter = limiter
        self._trading_enabled = trading_enabled
        self._timeout_ms = timeout_ms
        self._monotonic = monotonic
        self._lease = lease
        self._official = is_official_module(module)
        self._session_open = False
        self._verified = False
        self._last_server_msc = 0
        self._epoch = 0
        self._build = 0
        self._thread: int | None = None
        self._entry_reads: _EntryReads | None = None  # None : hors du bloc des lectures d'une entrée
        self._exit_reads: bool | None = None  # None : hors bloc ; sinon, les lectures du bloc prennent-elles la réserve

    # ------------------------------------------------------------------------------------------------ état

    @property
    def official(self) -> bool:
        return self._official

    @property
    def session_open(self) -> bool:
        return self._session_open

    @property
    def verified(self) -> bool:
        return self._verified

    @property
    def trading_enabled(self) -> bool:
        return self._trading_enabled

    @property
    def session_epoch(self) -> int:
        """Numéro de la session vérifiée en cours : il change à chaque connexion vérifiée (et une session perdue ne
        se « reprend » jamais sous le même numéro)."""
        return self._epoch

    @property
    def account_ref(self) -> str:
        return self._expected.account_ref

    @property
    def terminal_build(self) -> int:
        """Version du terminal relevée à la dernière vérification (0 avant)."""
        return self._build

    @property
    def module_version(self) -> str:
        return str(getattr(self._mt5, "__version__", ""))

    def bind_call_thread(self) -> None:
        """Réserve le terminal au fil courant (ADR 0003) : tout appel venu d'un autre fil est refusé."""
        self._thread = threading.get_ident()

    def _check_thread(self) -> None:
        if self._thread is not None and threading.get_ident() != self._thread:
            raise WrongThreadError("appel au terminal hors du fil unique du connecteur")

    @property
    def data_origin(self) -> DataOrigin:
        """``SIMULATED`` pour un module qui n'est pas le paquet officiel ; ``XM_DEMO`` pour le paquet officiel sur un
        compte de démo vérifié ; aucune provenance tant que le compte n'est pas vérifié."""
        if not self._official:
            return DataOrigin.SIMULATED
        if not self._verified:
            raise NotVerifiedError("provenance indéterminée : compte non vérifié")
        return DataOrigin.XM_DEMO

    # --------------------------------------------------------------------------------------------- session

    def connect(self, login: int, server: str, password: SecretValue) -> None:
        self._check_thread()
        if not isinstance(password, SecretValue):
            raise TypeError("mot de passe : SecretValue obligatoire")
        if login != self._expected.login or server != self._expected.server:
            # Aucun identifiant n'est envoyé à un compte absent de la configuration de démo.
            raise AccountVerificationError(("ACCOUNT_NOT_CONFIGURED",))
        self._session_open = False
        self._verified = False
        ok = self._mt5.initialize(
            self._expected.terminal_path,
            login=login,
            password=password.reveal(),
            server=server,
            timeout=self._timeout_ms,
            portable=self._expected.portable,
        )
        if not ok:
            code = self._last_error_code()
            self._mt5.shutdown()
            _log.warning("mt5_initialize_failed", account_ref=self._expected.account_ref, code=code)
            raise Mt5ConnectionError(code)
        self._session_open = True
        self._verify()

    def _verify(self) -> None:
        """Compare le compte rapporté à la configuration ; ferme la session au moindre écart."""
        raw_account = self._read_for_verification(self._mt5.account_info)
        raw_terminal = self._read_for_verification(self._mt5.terminal_info)
        reasons = list(check_account(account_from_mt5(raw_account), terminal_from_mt5(raw_terminal), self._expected))
        if int(raw_account.margin_so_mode) != ACCOUNT_STOPOUT_MODE_PERCENT:
            reasons.append("STOPOUT_MODE_NOT_PERCENT")
        if reasons:
            self.disconnect()
            _log.error("mt5_account_refused", account_ref=self._expected.account_ref, reasons=reasons)
            raise AccountVerificationError(tuple(reasons))
        self._verified = True
        self._epoch += 1
        self._build = int(raw_terminal.build)
        _log.info(
            "mt5_account_verified",
            account_ref=self._expected.account_ref,
            official=self._official,
            build=int(raw_terminal.build),
            session_epoch=self._epoch,
        )

    def attest(self, epoch: int) -> SessionProvenance:
        """Atteste qu'une lecture commencée sous la session ``epoch`` s'est faite tout entière dans cette session, et
        que le compte connecté est TOUJOURS celui de la configuration (relecture immédiate de ``account_info``).

        Le paquet officiel et la vérification à la connexion sont nécessaires mais pas suffisants : la session peut
        tomber et se rouvrir pendant la lecture, ou le terminal changer de compte (manipulation humaine). Sans
        attestation, une lecture n'est pas enregistrée comme observation XM. La base opérationnelle (ADR 0034 § 3)
        ajoute sa propre barrière.
        """
        self._check_thread()
        if not (self._session_open and self._verified) or epoch != self._epoch or epoch == 0:
            raise AttestationError("lecture non attestable : session perdue ou renouvelée pendant la lecture")
        self._take_read(RequestCategory.INFO)
        raw = self._mt5.account_info()
        if raw is None:
            raise self._failure("account_info")
        account = account_from_mt5(raw)
        mismatch = (
            account.login != self._expected.login
            or account.server != self._expected.server
            or TRADE_MODE_BY_RAW.get(account.trade_mode_raw) is not ReportedTradeMode.DEMO
        )
        if mismatch:
            self.disconnect()
            _log.error("mt5_account_changed", account_ref=self._expected.account_ref, session_epoch=epoch)
            raise AttestationError("le terminal n'est plus connecté au compte vérifié : lecture non attestable")
        return SessionProvenance(
            data_origin=self.data_origin,
            account_ref=self._expected.account_ref,
            session_epoch=epoch,
            terminal_build=self._build,
            module_version=self.module_version,
        )

    def _read_for_verification(self, fn: Callable[[], Any]) -> Any:
        raw = fn()
        if raw is None:
            code = self._last_error_code()  # lu tout de suite : l'appel suivant l'effacerait
            self.disconnect()
            raise Mt5ConnectionError(code)
        return raw

    def disconnect(self) -> None:
        self._check_thread()
        self._session_open = False
        self._verified = False
        self._mt5.shutdown()

    def mark_lost(self) -> None:
        """Le terminal ne répond plus : la session est tenue pour perdue jusqu'à la prochaine connexion vérifiée."""
        self._session_open = False
        self._verified = False

    # ------------------------------------------------------------------------------------------- appels

    def _last_error_code(self) -> int:
        error = self._mt5.last_error()
        return int(error[0]) if error else int(Mt5LastError.RES_E_FAIL)

    def _require_verified(self) -> None:
        if not self._session_open:
            raise BrokerDisconnectedError("session MT5 fermée")
        if not self._verified:
            raise NotVerifiedError("compte non vérifié")

    def _failure(self, operation: str, *, loses_session: bool = True) -> Mt5Error:
        error = Mt5Error(operation, self._last_error_code())
        if loses_session and error.kind is ErrorKind.TRANSIENT:
            self.mark_lost()
        _log.warning("mt5_call_failed", operation=operation, code=error.code, kind=str(error.kind))
        return error

    @contextmanager
    def exit_reads(self, command: OrderCommand | ManagementCommand, keyring: HmacKeyRing) -> Iterator[None]:
        """Les lectures faites dans ce bloc sont celles qu'exige la sortie ``command`` (D4) : elles prennent la réserve
        des sorties si, et seulement si, la commande porte une signature valide (vérifiée ici, localement, sans aucune
        requête au courtier) et déclare une sortie (``declares_exit``). Sinon le bloc ne change rien. Aucune
        imbrication ; la demande de trading reste jugée par ``is_exit_request``, jamais par le bloc."""
        self._check_thread()
        if self._exit_reads is not None or self._entry_reads is not None:
            raise ExitReadsError("bloc de lectures déjà ouvert")
        try:
            keyring.verify(command)
            signed = True
        except SignatureError:
            signed = False
        self._exit_reads = signed and declares_exit(command)
        try:
            yield
        finally:
            self._exit_reads = None

    @contextmanager
    def entry_reads(self) -> Iterator[None]:
        """Les lectures faites dans ce bloc ne servent qu'à une entrée : historique du compte, symbole, prix, marge. Un
        échec passager de l'une d'elles ne fait pas perdre la session, car une fermeture n'a pas à attendre une
        reconnexion pour elles (ADR 0058, § 5). Il **arrête le bloc** : les suivantes échouent sans appeler le terminal,
        qui ne fait donc attendre qu'une fois. Positions, compte et terminal ne sont pas concernés : ils le jugent.

        Le bloc ne raccourcit pas une lecture longue. Aucune imbrication, ni avec celui d'une sortie."""
        self._check_thread()
        if self._exit_reads is not None or self._entry_reads is not None:
            raise ExitReadsError("bloc de lectures déjà ouvert")
        self._entry_reads = _EntryReads()
        try:
            yield
        finally:
            self._entry_reads = None

    def _open_entry_block(self, operation: str) -> _EntryReads | None:
        """Le bloc ouvert, ou ``None``. Déjà arrêté : l'erreur qui l'a arrêté, au nom de cette lecture."""
        block = self._entry_reads
        if block is not None and block.stopped_by is not None:
            raise Mt5Error(operation, block.stopped_by)
        return block

    def _failure_for_entry(self, operation: str, block: _EntryReads | None, *, loses_session: bool) -> Mt5Error:
        error = self._failure(operation, loses_session=loses_session and block is None)
        if block is not None and error.kind is ErrorKind.TRANSIENT:
            block.stopped_by = error.code
        return error

    @contextmanager
    def due_exit_reads(self, duty: ExitDuty) -> Iterator[None]:
        """Avant la signature (ADR 0024, amendement 2) : les lectures de ce bloc sont celles d'une sortie que le carnet
        du contrôle tient pour due (``ExitBook.open_duties``), sur ce compte. Elles prennent la réserve des sorties,
        sauf pendant le blocage d'un journal des quotas illisible, où le bloc ne change rien : la fermeture ne
        partirait pas, faute de prix. Aucune imbrication ; la demande de trading reste jugée par
        ``is_exit_request``."""
        self._check_thread()
        if self._exit_reads is not None or self._entry_reads is not None:
            raise ExitReadsError("bloc de lectures déjà ouvert")
        if type(duty) is not ExitDuty or duty.account_ref != self.account_ref:
            raise ExitReadsError("sortie d'un autre compte, ou que le carnet ne porte pas")
        self._exit_reads = not self._limiter.journal_unread
        try:
            yield
        finally:
            self._exit_reads = None

    def _take_read(self, category: RequestCategory, symbol: str | None = None) -> None:
        """Quota d'une lecture : réserve des sorties dans le bloc d'une sortie, part ordinaire sinon."""
        self._limiter.acquire(category, symbol, for_exit=bool(self._exit_reads))

    def _call(
        self,
        category: RequestCategory,
        operation: str,
        fn: Callable[[], Any],
        symbol: str | None = None,
        *,
        loses_session: bool = True,
        entry_reading: bool = False,
    ) -> Any:
        """``entry_reading`` : cette lecture suit la règle d'``entry_reads`` quand ce bloc est ouvert."""
        self._check_thread()
        self._require_verified()
        block = self._open_entry_block(operation) if entry_reading else None
        self._take_read(category, symbol)
        result = fn()
        if result is None:
            raise self._failure_for_entry(operation, block, loses_session=loses_session)
        return result

    # ------------------------------------------------------------------------------------------- compte

    def account_info(self) -> BrokerAccountInfo:
        return account_from_mt5(self._call(RequestCategory.INFO, "account_info", self._mt5.account_info))

    def terminal_info(self) -> BrokerTerminalInfo:
        return terminal_from_mt5(self._call(RequestCategory.INFO, "terminal_info", self._mt5.terminal_info))

    # ------------------------------------------------------------------------------------------- marché

    def server_time(self) -> int:
        """Valeur brute (secondes) du plus récent tick observé, 0 avant le premier : ni l'heure murale du serveur ni une
        horloge (un tick peut être ancien, marché fermé)."""
        self._require_verified()
        return self._last_server_msc // 1000

    def symbol_names(self) -> tuple[str, ...]:
        raw = self._call(RequestCategory.INFO, "symbols_get", self._mt5.symbols_get)
        return tuple(str(s.name) for s in raw)

    def symbol_info(self, symbol: str) -> BrokerSymbolInfo:
        self._check_thread()
        self._require_verified()
        block = self._open_entry_block("symbol_info")
        self._take_read(RequestCategory.INFO)
        raw = self._mt5.symbol_info(symbol)
        if raw is None:
            error = self._failure_for_entry("symbol_info", block, loses_session=True)
            if error.kind is ErrorKind.TRANSIENT:
                raise error
            raise BrokerSymbolError(f"symbole inconnu du terminal (code {error.code})")
        return symbol_from_mt5(raw)

    def select_symbol(self, symbol: str) -> None:
        """Ajoute le symbole à l'observation du marché (nécessaire aux ticks) ; ne touche pas au compte."""
        self._check_thread()
        self._require_verified()
        self._take_read(RequestCategory.INFO)
        if not self._mt5.symbol_select(symbol, True):
            raise self._failure("symbol_select")

    def last_tick(self, symbol: str) -> BrokerTick:
        raw = self._call(
            RequestCategory.PRICE_POLL,
            "symbol_info_tick",
            lambda: self._mt5.symbol_info_tick(symbol),
            symbol,
            entry_reading=True,
        )
        tick = tick_from_mt5(raw)
        if tick.time_msc <= 0 or tick.bid <= 0 or tick.ask <= 0:
            raise BrokerSymbolError("aucun prix disponible pour ce symbole")
        self._last_server_msc = max(self._last_server_msc, tick.time_msc)
        return tick

    def ticks_range(self, symbol: str, start_msc: int, end_msc: int) -> TickColumns:
        """``copy_ticks_range`` puis filtre exact [début, fin) en ms. Bornes et heures rendues : valeurs brutes de MT5
        (UTC selon la documentation, H-CLK-01), passées en ENTIERS : un ``datetime`` naïf serait lu dans le fuseau local
        du poste (double conversion). La normalisation se fait hors de l'adaptateur (``traderia.mt5.timestamps``)."""
        date_from, date_to = start_msc // 1000, -(-end_msc // 1000)
        raw = self._call(
            RequestCategory.HISTORY,
            "copy_ticks_range",
            lambda: self._mt5.copy_ticks_range(symbol, date_from, date_to, COPY_TICKS_ALL),
            symbol,
        )
        rows = [r for r in raw if start_msc <= int(r["time_msc"]) < end_msc]
        rows.sort(key=lambda r: int(r["time_msc"]))
        return TickColumns(
            time_msc=tuple(int(r["time_msc"]) for r in rows),
            bid=tuple(dec(r["bid"]) for r in rows),
            ask=tuple(dec(r["ask"]) for r in rows),
            flags=tuple(int(r["flags"]) for r in rows),
        )

    def bars_range(self, symbol: str, timeframe: Timeframe, start: int, end: int) -> BarColumns:
        """``copy_rates_range`` (borne de fin incluse chez MT5) puis filtre [début, fin) ; bornes et heures en valeurs
        brutes entières (H-CLK-01), sans conversion ici."""
        code = TIMEFRAME_CODES[timeframe]
        raw = self._call(
            RequestCategory.HISTORY,
            "copy_rates_range",
            lambda: self._mt5.copy_rates_range(symbol, code, start, end),
            symbol,
        )
        rows = sorted((r for r in raw if start <= int(r["time"]) < end), key=lambda r: int(r["time"]))
        return BarColumns(
            open_time=tuple(int(r["time"]) for r in rows),
            open=tuple(dec(r["open"]) for r in rows),
            high=tuple(dec(r["high"]) for r in rows),
            low=tuple(dec(r["low"]) for r in rows),
            close=tuple(dec(r["close"]) for r in rows),
            tick_volume=tuple(int(r["tick_volume"]) for r in rows),
            spread_points=tuple(int(r["spread"]) for r in rows),
            real_volume=tuple(int(r["real_volume"]) for r in rows),
        )

    def calc_margin(self, order_type: BrokerOrderType, symbol: str, volume: Decimal, price: Decimal) -> Decimal:
        """Un échec passager de ce calcul ne fait pas perdre la session : il ne sert qu'aux entrées, une fermeture ne
        l'attend pas (ADR 0058, § 5). La lecture suivante, positions ou compte, juge le terminal."""
        raw = self._call(
            RequestCategory.INFO,
            "order_calc_margin",
            lambda: self._mt5.order_calc_margin(int(order_type), symbol, float(volume), float(price)),
            loses_session=False,
            entry_reading=True,
        )
        return dec(raw)

    # ------------------------------------------------------------------------------- positions et historique

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        kwargs = {} if symbol is None else {"symbol": symbol}
        raw = self._call(RequestCategory.INFO, "positions_get", lambda: self._mt5.positions_get(**kwargs))
        items = (position_from_mt5(r) for r in _rows(raw))
        return tuple(p for p in items if _matches(p.magic, p.comment, magic, comment))

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        """Un ordre inconnu : ``UnknownOrdersError``, qui porte les autres. ``magic`` et ``comment`` ne filtrent que les
        ordres rendus ; un inconnu compte toujours, car rien ne dit à qui il est.

        Un échec passager de cette liste ne fait pas perdre la session : une fermeture n'a pas besoin d'elle (ADR 0058,
        § 5, point 9). La lecture suivante, positions ou compte, juge le terminal."""
        kwargs = {} if symbol is None else {"symbol": symbol}
        raw = self._call(
            RequestCategory.INFO, "orders_get", lambda: self._mt5.orders_get(**kwargs), loses_session=False
        )
        items: list[BrokerOrder] = []
        unknown: dict[int, UnknownOrder] = {}
        for row in _rows(raw):
            try:
                items.append(order_from_mt5(row))
            except UnsupportedBrokerValueError:
                unknown[int(row.ticket)] = _why_unknown(row)
        found = tuple(o for o in items if _matches(o.magic, o.comment, magic, comment))
        if unknown:
            raise UnknownOrdersError(readable=found, unknown=unknown)
        return found

    def history_orders(
        self, start: int, end: int, *, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        """Ordres terminés dont l'heure de fin tombe dans [start, end), heure du serveur en secondes."""
        raw = self._call(
            RequestCategory.HISTORY, "history_orders_get", lambda: self._mt5.history_orders_get(start, end)
        )
        items = (order_from_mt5(r) for r in _rows(raw))
        return tuple(
            o
            for o in items
            if o.done_time_msc is not None
            and start * 1000 <= o.done_time_msc < end * 1000
            and _matches(o.magic, o.comment, magic, comment)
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
        raw = self._call(
            RequestCategory.HISTORY,
            "history_deals_get",
            lambda: self._mt5.history_deals_get(start, end),
            entry_reading=True,
        )
        items = (deal_from_mt5(r) for r in _rows(raw))
        return tuple(
            d
            for d in items
            if start * 1000 <= d.time_msc < end * 1000
            and _matches(d.magic, d.comment, magic, comment)
            and (position_ticket is None or d.position_ticket == position_ticket)
        )

    # --------------------------------------------------------------------------------- vérification et envoi

    def _require_trading(self) -> None:
        if not self._trading_enabled:
            raise TradingDisabledError("adaptateur en lecture seule : aucun ordre n'est vérifié ni transmis")

    def check(self, request: BrokerRequest) -> BrokerCheckResult:
        self._require_trading()
        raw = self._call(
            RequestCategory.ORDER_CHECK, "order_check", lambda: self._mt5.order_check(request_to_mt5(request))
        )
        return BrokerCheckResult(
            retcode=int(raw.retcode),
            comment=str(raw.comment),
            margin=dec(raw.margin),
            margin_free_after=dec(raw.margin_free),
        )

    def _ensure_link_before_send(self, *, for_exit: bool) -> None:
        """Constat AVANT ``order_send`` : une session perdue ici garantit que rien n'a été transmis. Pour une sortie,
        cette lecture est de celles que la sortie exige : elle prend la réserve des sorties (D4)."""
        self._check_thread()
        self._require_verified()
        self._limiter.acquire(RequestCategory.INFO, None, for_exit=for_exit)
        raw = self._mt5.terminal_info()
        if raw is None:
            self._failure("terminal_info")
            raise BrokerDisconnectedError("terminal sans réponse avant l'envoi : rien n'a été transmis")
        if not bool(raw.connected):
            raise BrokerDisconnectedError("terminal sans liaison au serveur avant l'envoi : rien n'a été transmis")

    def send(self, request: BrokerRequest) -> BrokerTradeResult:
        """Envoi du port : toujours ordinaire pour le quota (aucune position relue n'accompagne la demande)."""
        return self.prepare_send(request)()

    def prepare_send(
        self, request: BrokerRequest, *, closing: BrokerPosition | None = None
    ) -> Callable[[], BrokerTradeResult]:
        """Tout ce qui prend du temps, sans rien transmettre : attente du quota, puis vérification de la liaison (dans
        cet ordre : la liaison peut tomber pendant l'attente). L'appel rendu va droit à ``order_send`` ; il sert une
        fois, dans la session qui l'a préparé. Le quota pris reste compté si l'appel n'a jamais lieu.

        ``closing`` : la position que le contrôle a relue pour une fermeture. La demande ne prend la réserve des
        sorties que si ``is_exit_request(request, closing)`` l'établit (REMOVE, ou DEAL qui ferme ou réduit cette
        position) ; sinon elle est ordinaire, quoi que l'appelant passe."""
        self._require_trading()
        self._check_thread()
        self._require_verified()
        payload = request_to_mt5(request)
        for_exit = is_exit_request(request, closing)
        self._limiter.acquire(RequestCategory.TRADE, None, for_exit=for_exit)
        self._ensure_link_before_send(for_exit=for_exit)
        epoch = self._epoch
        used = False

        def call() -> BrokerTradeResult:
            nonlocal used
            self._check_thread()
            if used:
                raise RuntimeError("appel d'envoi déjà utilisé")
            used = True
            if not (self._session_open and self._verified) or self._epoch != epoch:
                raise BrokerDisconnectedError("session perdue ou renouvelée avant l'envoi : rien n'a été transmis")
            if not lease_fresh_at(self._lease, self._monotonic):  # dernière instruction avant order_send (risque A)
                raise BrokerDisconnectedError("bail du terminal non prouvé depuis 20 s : rien n'a été transmis")
            return self._order_send(request, payload)

        return call

    def _order_send(self, request: BrokerRequest, payload: dict[str, Any]) -> BrokerTradeResult:
        started = self._monotonic()
        # À partir d'ici la demande a pu partir : toute défaillance donne une issue INCONNUE.
        try:
            raw = self._mt5.order_send(payload)
        except Exception as exc:  # toute défaillance pendant l'appel : issue inconnue, typée et relevée
            self.mark_lost()
            raise Mt5OutcomeUnknownError(f"order_send interrompu ({type(exc).__name__})") from exc
        latency_ms = max(0, round((self._monotonic() - started) * 1000))
        if raw is None:
            code = self._last_error_code()
            failure = Mt5Error("order_send", code)
            if failure.kind is ErrorKind.TRANSIENT:
                self.mark_lost()
            _log.error("mt5_send_outcome_unknown", code=code, comment=request.comment)
            raise Mt5OutcomeUnknownError("order_send sans réponse", code)
        try:
            result = BrokerTradeResult(
                retcode=int(raw.retcode),
                comment=str(raw.comment),
                order_ticket=_opt_int(raw.order),
                deal_ticket=_opt_int(raw.deal),
                volume=_opt_dec(raw.volume),
                price=_opt_dec(raw.price),
                bid=_opt_dec(raw.bid),
                ask=_opt_dec(raw.ask),
                latency_ms=latency_ms,
            )
            external = int(getattr(raw, "retcode_external", 0))
        except (ValueError, TypeError, AttributeError, ArithmeticError) as exc:
            # Texte n° 11 § 4 : la demande est partie, la réponse ne se lit pas. Issue inconnue, session perdue ; ni la
            # réponse ni le message d'origine ne sont repris.
            self.mark_lost()
            _log.error("mt5_send_answer_unreadable", error=type(exc).__name__, comment=request.comment)
            raise Mt5OutcomeUnknownError(f"order_send : réponse illisible ({type(exc).__name__})") from exc
        _log.info(
            "mt5_send_result",
            retcode=result.retcode,
            retcode_external=external,
            outcome=str(result.outcome),
            order=result.order_ticket,
            deal=result.deal_ticket,
            comment=request.comment,
            latency_ms=latency_ms,
        )
        return result


__all__ = [
    "ACCOUNT_STOPOUT_MODE_PERCENT",
    "COPY_TICKS_ALL",
    "DEFAULT_TIMEOUT_MS",
    "POSITION_TYPE_BUY",
    "TIMEFRAME_CODES",
    "ExitReadsError",
    "Mt5Broker",
    "Mt5Module",
    "Mt5OutcomeUnknownError",
    "SessionProvenance",
    "TradingDisabledError",
    "UnsupportedBrokerValueError",
    "account_from_mt5",
    "deal_from_mt5",
    "dec",
    "order_from_mt5",
    "position_from_mt5",
    "request_to_mt5",
    "symbol_from_mt5",
    "terminal_from_mt5",
    "tick_from_mt5",
]
