"""Ports transverses : horloge, coffre-fort de secrets, port courtier (jalon 1.3), passerelle de modèles et lecture du
laboratoire (jalon 3.1). Les implémentations vivent hors du noyau (``traderia.vault`` pour le coffre-fort Windows,
``traderia.mt5`` pour le courtier, ``traderia.models_gateway`` pour les modèles, le stockage du laboratoire pour ses
lectures) ; les versions de test du coffre-fort, de la lecture du laboratoire et la restriction par service sont ici."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import IntEnum, StrEnum
from typing import TYPE_CHECKING, Final, Literal, Protocol
from uuid import UUID

from .contracts.enums import AssetClass, DataOrigin, Side, StrategyHorizon
from .contracts.lab import Claim, KnowledgeEntry, RegimeScope, RegimeState, knowledge_as_of
from .contracts.market import Bar, Timeframe
from .contracts.models import ModelRequest, ModelResponse
from .contracts.orders import TradeIntent
from .contracts.sources import SourceItem, SourceKind

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    from .status_journal import VerifiedStatus

SECRET_NAME_PATTERN: Final = re.compile(r"^[a-z0-9][a-z0-9.\-]{2,80}$")
"""Nom d'une entrée du coffre-fort : ``<portée>.<nom>``, par exemple ``xm-demo-a.password``, ``hmac.order-2026-12``."""


class Clock(Protocol):
    def now(self) -> datetime:
        """Heure courante en UTC (fuseau explicite)."""
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class FixedClock:
    """Horloge de test, avançable à la main."""

    def __init__(self, start: datetime) -> None:
        if start.tzinfo is None:
            raise ValueError("horloge de test : datetime UTC obligatoire")
        self._now = start

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now = self._now + timedelta(seconds=seconds)


class ClockRegressionError(RuntimeError):
    """L'horloge système a reculé au-delà de la tolérance : les délais (24 h avant une hausse de risque, validité des
    documents) ne peuvent plus être comptés de façon sûre. Les registres refusent alors toute écriture."""


class CheckedClock:
    """Horloge monotone : rend l'heure de ``inner`` sans jamais reculer. Un recul inférieur à la tolérance (correction
    NTP) rend la dernière heure servie ; un recul plus grand, ou une heure antérieure au plancher persistant (dernier
    horodatage des registres après un redémarrage), lève ``ClockRegressionError`` (ADR 0023)."""

    def __init__(self, inner: Clock, *, max_backward_seconds: float = 2.0, floor: datetime | None = None) -> None:
        if floor is not None and floor.tzinfo is None:
            raise ValueError("plancher d'horloge : datetime UTC obligatoire")
        self._inner = inner
        self._tolerance = timedelta(seconds=max_backward_seconds)
        self._last = floor

    def now(self) -> datetime:
        current = self._inner.now()
        if current.tzinfo is None:
            raise ClockRegressionError("horloge sans fuseau")
        last = self._last
        if last is not None and current < last:
            if last - current > self._tolerance:
                raise ClockRegressionError("l'horloge système a reculé au-delà de la tolérance")
            return last
        self._last = current
        return current


class SecretValue:
    """Secret enveloppé : jamais affiché par repr, str, format ou les journaux. reveal() est explicite."""

    __slots__ = ("_value",)

    def __init__(self, value: str | bytes) -> None:
        self._value = value

    def reveal(self) -> str | bytes:
        return self._value

    def __repr__(self) -> str:
        return "SecretValue(****)"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return "****"

    def __reduce__(self) -> tuple[object, ...]:
        raise TypeError("un secret ne se sérialise pas")


class SecretAccessDeniedError(PermissionError):
    """Un service a demandé un secret hors de sa portée."""


def check_secret_name(name: str) -> str:
    if not SECRET_NAME_PATTERN.fullmatch(name):
        raise ValueError("nom de secret invalide")
    return name


class SecretStore(Protocol):
    """Lecture seule pour les services. L'écriture passe par la CLI d'administration, saisie au clavier."""

    def get(self, name: str) -> SecretValue: ...

    def exists(self, name: str) -> bool: ...


class ScopedSecretStore:
    """Restreint un coffre-fort aux préfixes d'un service : le connecteur d'un compte ne lit que ``<compte>.*``, le
    contrôle que ``hmac.*`` et ``gate.*``, etc. Seconde barrière derrière la séparation DPAPI par compte de service
    (ADR 0007) : une erreur de configuration ou de code ne suffit pas à lire le secret d'un autre service."""

    def __init__(self, inner: SecretStore, service: str, allowed_prefixes: Iterable[str]) -> None:
        prefixes = tuple(allowed_prefixes)
        if not prefixes or any(not p or not p.endswith(".") for p in prefixes):
            raise ValueError("préfixes de secrets non vides et terminés par un point")
        self._inner = inner
        self._service = service
        self._prefixes = prefixes

    def _check(self, name: str) -> None:
        check_secret_name(name)
        if not name.startswith(self._prefixes):
            raise SecretAccessDeniedError(f"service {self._service} : secret hors de sa portée")

    def get(self, name: str) -> SecretValue:
        self._check(name)
        return self._inner.get(name)

    def exists(self, name: str) -> bool:
        self._check(name)
        return self._inner.exists(name)


class InMemorySecretStore:
    """Pour les tests uniquement."""

    def __init__(self, values: dict[str, str | bytes] | None = None) -> None:
        self._values = {check_secret_name(k): SecretValue(v) for k, v in (values or {}).items()}

    def get(self, name: str) -> SecretValue:
        if name not in self._values:
            raise KeyError("secret absent")
        return self._values[name]

    def exists(self, name: str) -> bool:
        return name in self._values


# ---------------------------------------------------------------------------------------------------------------------
# Port courtier (jalon 1.3, docs/contracts/README.md « Port courtier »)
#
# Interface interne du connecteur, implémentée par l'adaptateur MetaTrader5 (jalon 1.4) et par ``FakeBroker``
# (``traderia.mt5.fake_broker``). Les valeurs y sont typées (Decimal, entiers, énumérations) mais restent au niveau du
# courtier : heure du serveur brute, valeurs brutes de MT5, aucune provenance XM affirmée. Le connecteur et la collecte
# les traduisent en contrats (SymbolSpec, Tick, Bar, AccountSnapshot, DealRecord) en y joignant le compte, le mode et
# la provenance déclarée par le port (``data_origin``). Aucune méthode ne retire, ne dépose, ne transfère de fonds ni
# ne modifie le compte (règle absolue 1).
# ---------------------------------------------------------------------------------------------------------------------


class TradeRetcode(IntEnum):
    """``TRADE_RETCODE_*`` de MT5 (codes de retour du serveur de trading). Un code inconnu reste un entier brut."""

    REQUOTE = 10004
    REJECT = 10006
    CANCEL = 10007
    PLACED = 10008
    DONE = 10009
    DONE_PARTIAL = 10010
    ERROR = 10011
    TIMEOUT = 10012
    INVALID = 10013
    INVALID_VOLUME = 10014
    INVALID_PRICE = 10015
    INVALID_STOPS = 10016
    TRADE_DISABLED = 10017
    MARKET_CLOSED = 10018
    NO_MONEY = 10019
    PRICE_CHANGED = 10020
    PRICE_OFF = 10021
    INVALID_EXPIRATION = 10022
    ORDER_CHANGED = 10023
    TOO_MANY_REQUESTS = 10024
    NO_CHANGES = 10025
    SERVER_DISABLES_AT = 10026
    CLIENT_DISABLES_AT = 10027
    LOCKED = 10028
    FROZEN = 10029
    INVALID_FILL = 10030
    CONNECTION = 10031
    ONLY_REAL = 10032
    LIMIT_ORDERS = 10033
    LIMIT_VOLUME = 10034
    INVALID_ORDER = 10035
    POSITION_CLOSED = 10036
    INVALID_CLOSE_VOLUME = 10038
    CLOSE_ORDER_EXIST = 10039
    LIMIT_POSITIONS = 10040
    REJECT_CANCEL = 10041
    LONG_ONLY = 10042
    SHORT_ONLY = 10043
    CLOSE_ONLY = 10044
    FIFO_CLOSE = 10045


CHECK_OK: Final = 0
"""Code de retour d'``order_check`` quand la demande est recevable."""
EXECUTED_RETCODES: Final = frozenset({TradeRetcode.DONE, TradeRetcode.DONE_PARTIAL, TradeRetcode.PLACED})
"""Codes après lesquels le serveur a exécuté ou enregistré la demande."""
REFUSED_RETCODES: Final = frozenset(
    {
        TradeRetcode.REQUOTE,
        TradeRetcode.REJECT,
        TradeRetcode.INVALID,
        TradeRetcode.INVALID_VOLUME,
        TradeRetcode.INVALID_PRICE,
        TradeRetcode.INVALID_STOPS,
        TradeRetcode.TRADE_DISABLED,
        TradeRetcode.MARKET_CLOSED,
        TradeRetcode.NO_MONEY,
        TradeRetcode.PRICE_CHANGED,
        TradeRetcode.PRICE_OFF,
        TradeRetcode.INVALID_EXPIRATION,
        TradeRetcode.TOO_MANY_REQUESTS,
        TradeRetcode.NO_CHANGES,
        TradeRetcode.SERVER_DISABLES_AT,
        TradeRetcode.CLIENT_DISABLES_AT,
        TradeRetcode.FROZEN,
        TradeRetcode.INVALID_FILL,
        TradeRetcode.ONLY_REAL,
        TradeRetcode.LIMIT_ORDERS,
        TradeRetcode.LIMIT_VOLUME,
        TradeRetcode.INVALID_ORDER,
        TradeRetcode.INVALID_CLOSE_VOLUME,
        TradeRetcode.LIMIT_POSITIONS,
        TradeRetcode.REJECT_CANCEL,
        TradeRetcode.LONG_ONLY,
        TradeRetcode.SHORT_ONLY,
        TradeRetcode.CLOSE_ONLY,
        TradeRetcode.FIFO_CLOSE,
    }
)
"""Codes d'un refus certain : le serveur a reçu la demande et n'a rien exécuté. Liste fermée : tout code hors de
``EXECUTED_RETCODES`` et de cette liste (``TIMEOUT``, ``ERROR``, ``CONNECTION``, code inconnu) donne une issue
INCONNUE (hypothèse H-MT5-03, ``docs/runbook/xm-facts.md``). Un code n'y entre qu'avec un texte qui montre qu'il prouve
l'absence d'exécution.

Texte n° 11 (approuvé) : ``CANCEL``, ``ORDER_CHANGED``, ``POSITION_CLOSED``, ``CLOSE_ORDER_EXIST`` et ``LOCKED`` n'y
sont plus ; une exécution a pu avoir lieu. ``REJECT_CANCEL`` y reste tant que les entrées limite et stop sont refusées
(texte n° 1, 1-a)."""


class SendOutcome(StrEnum):
    """Issue d'un envoi, du point de vue de la passerelle. Dans le doute : ``UNKNOWN``, réconciliation obligatoire
    avant toute nouvelle tentative, jamais de renvoi automatique."""

    EXECUTED = "EXECUTED"  # exécuté ou enregistré par le serveur
    REFUSED = "REFUSED"  # refus certain : rien n'a été exécuté
    UNKNOWN = "UNKNOWN"  # issue incertaine


def classify_retcode(retcode: int) -> SendOutcome:
    """Classe un code de retour reçu. Seuls les codes listés sont certains ; tout autre code est ``UNKNOWN``."""
    if retcode in EXECUTED_RETCODES:
        return SendOutcome.EXECUTED
    if retcode in REFUSED_RETCODES:
        return SendOutcome.REFUSED
    return SendOutcome.UNKNOWN


class TradeAction(IntEnum):
    """``TRADE_ACTION_*`` retenues. Pas de ``CLOSE_BY`` ni de modification d'un ordre en attente : la passerelle annule
    et remplace."""

    DEAL = 1  # ouverture au marché, ou fermeture si position_ticket est donné
    PENDING = 5  # ordre en attente (limite ou stop)
    SLTP = 6  # modification du stop et de l'objectif d'une position
    REMOVE = 8  # annulation d'un ordre en attente


class BrokerOrderType(IntEnum):
    """``ORDER_TYPE_*`` retenus (pas de stop-limit ni de ``CLOSE_BY``)."""

    BUY = 0
    SELL = 1
    BUY_LIMIT = 2
    SELL_LIMIT = 3
    BUY_STOP = 4
    SELL_STOP = 5

    @property
    def side(self) -> Side:
        buys = (BrokerOrderType.BUY, BrokerOrderType.BUY_LIMIT, BrokerOrderType.BUY_STOP)
        return Side.BUY if self in buys else Side.SELL

    @property
    def is_market(self) -> bool:
        return self in (BrokerOrderType.BUY, BrokerOrderType.SELL)


class FillingPolicy(IntEnum):
    """``ORDER_FILLING_*`` (valeur de la demande, à ne pas confondre avec les drapeaux du symbole)."""

    FOK = 0
    IOC = 1
    RETURN = 2
    BOC = 3


class TimePolicy(IntEnum):
    """``ORDER_TIME_*``."""

    GTC = 0
    DAY = 1
    SPECIFIED = 2
    SPECIFIED_DAY = 3


class OrderState(IntEnum):
    """``ORDER_STATE_*``."""

    STARTED = 0
    PLACED = 1
    CANCELED = 2
    PARTIAL = 3
    FILLED = 4
    REJECTED = 5
    EXPIRED = 6


class DealTypeRaw(IntEnum):
    """``DEAL_TYPE_*`` utiles au faux terminal et à la traduction en ``DealKind`` (valeurs MT5)."""

    BUY = 0
    SELL = 1
    BALANCE = 2
    CREDIT = 3
    CHARGE = 4
    CORRECTION = 5
    BONUS = 6
    COMMISSION = 7


class DealEntryRaw(IntEnum):
    """``DEAL_ENTRY_*``."""

    IN = 0
    OUT = 1
    INOUT = 2
    OUT_BY = 3


class DealReasonRaw(IntEnum):
    """``DEAL_REASON_*`` (et ``ORDER_REASON_*``, mêmes valeurs pour 0 à 6)."""

    CLIENT = 0
    MOBILE = 1
    WEB = 2
    EXPERT = 3
    SL = 4
    TP = 5
    SO = 6
    ROLLOVER = 7
    VMARGIN = 8
    SPLIT = 9


class SymbolTradeMode(IntEnum):
    """``SYMBOL_TRADE_MODE_*``."""

    DISABLED = 0
    LONGONLY = 1
    SHORTONLY = 2
    CLOSEONLY = 3
    FULL = 4


class SwapMode(IntEnum):
    """``SYMBOL_SWAP_MODE_*``."""

    DISABLED = 0
    POINTS = 1
    CURRENCY_SYMBOL = 2
    CURRENCY_MARGIN = 3
    CURRENCY_DEPOSIT = 4
    INTEREST_CURRENT = 5
    INTEREST_OPEN = 6
    REOPEN_CURRENT = 7
    REOPEN_BID = 8


TIMEFRAME_SECONDS: Final[dict[str, int]] = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600, "D1": 86400}


class BrokerError(RuntimeError):
    """Erreur du port courtier. Les messages ne contiennent jamais d'identifiant secret."""


class BrokerConnectionError(BrokerError):
    """Connexion impossible : terminal absent, identifiants refusés, serveur injoignable."""


class BrokerDisconnectedError(BrokerError):
    """Le terminal est indisponible et l'appel n'a CERTAINEMENT PAS été transmis.

    Garantie exigée de toute implémentation : cette erreur n'est levée par ``send`` que si l'indisponibilité a été
    constatée AVANT tout appel au terminal pour cette demande (session absente ou fermée, terminal déjà perdu). Dès que
    l'appel au terminal a commencé, toute défaillance lève ``BrokerOutcomeUnknownError``. Dans le doute : inconnue."""


class BrokerOutcomeUnknownError(BrokerError):
    """L'issue de l'envoi est inconnue : la demande a pu être transmise et exécutée (réponse perdue, terminal perdu
    pendant l'appel, réponse vide ou illisible). La passerelle passe la commande en ``UNKNOWN`` et réconcilie par le
    commentaire avant toute nouvelle tentative ; elle ne renvoie jamais automatiquement."""


class BrokerSymbolError(BrokerError):
    """Symbole inconnu du terminal."""


class BrokerClockError(BrokerError):
    """L'heure du serveur n'est pas connue sur tout l'intervalle demandé : rien n'est rendu. La source reste joignable,
    et une autre lecture, sur un intervalle dont l'heure est connue, peut aboutir."""


@dataclass(frozen=True, slots=True, kw_only=True)
class BrokerAccountInfo:
    """``account_info()`` : valeurs brutes (modes), montants dans la devise du compte."""

    login: int
    server: str
    currency: str
    leverage: int
    trade_mode_raw: int
    margin_mode_raw: int
    balance: Decimal
    equity: Decimal
    margin: Decimal
    free_margin: Decimal
    margin_level_pct: Decimal | None
    margin_so_call_pct: Decimal
    margin_so_so_pct: Decimal
    trade_allowed: bool
    trade_expert: bool
    limit_orders: int


@dataclass(frozen=True, slots=True, kw_only=True)
class BrokerTerminalInfo:
    """``terminal_info()`` : liaison au serveur et bouton « Algo Trading »."""

    connected: bool
    trade_allowed: bool
    build: int


@dataclass(frozen=True, slots=True, kw_only=True)
class BrokerSymbolInfo:
    """``symbol_info()`` : valeurs brutes, sans décodage. Le connecteur en tire ``SymbolSpec``."""

    name: str
    description: str
    path: str
    currency_base: str
    currency_profit: str
    currency_margin: str
    digits: int
    point: Decimal
    contract_size: Decimal
    tick_size: Decimal
    tick_value: Decimal
    volume_min: Decimal
    volume_max: Decimal
    volume_step: Decimal
    stops_level_points: int
    freeze_level_points: int
    trade_mode: int
    execution_mode_raw: int
    filling_flags_raw: int
    expiration_flags_raw: int
    order_flags_raw: int
    calc_mode_raw: int
    spread_points: int
    spread_floating: bool
    margin_initial: Decimal
    margin_maintenance: Decimal
    swap_long: Decimal
    swap_short: Decimal
    swap_mode: int
    swap_rollover3days_raw: int
    visible: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class BrokerTick:
    """Dernier tick : heure du serveur brute en millisecondes."""

    time_msc: int
    bid: Decimal
    ask: Decimal
    last: Decimal | None = None
    volume: Decimal | None = None
    flags: int = 0


def _same_lengths(owner: str, columns: Iterable[Sequence[object]]) -> None:
    if len({len(c) for c in columns}) > 1:
        raise ValueError(f"{owner} : colonnes de longueurs différentes")


@dataclass(frozen=True, slots=True, kw_only=True)
class TickColumns:
    """Ticks d'un intervalle, en colonnes (volumes importants). Heure du serveur brute, ordre croissant."""

    time_msc: tuple[int, ...] = ()
    bid: tuple[Decimal, ...] = ()
    ask: tuple[Decimal, ...] = ()
    flags: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        _same_lengths("TickColumns", (self.time_msc, self.bid, self.ask, self.flags))

    def __len__(self) -> int:
        return len(self.time_msc)


@dataclass(frozen=True, slots=True, kw_only=True)
class BarColumns:
    """Barres d'un intervalle, en colonnes. ``open_time`` : heure du serveur brute en secondes, ordre croissant."""

    open_time: tuple[int, ...] = ()
    open: tuple[Decimal, ...] = ()
    high: tuple[Decimal, ...] = ()
    low: tuple[Decimal, ...] = ()
    close: tuple[Decimal, ...] = ()
    tick_volume: tuple[int, ...] = ()
    spread_points: tuple[int, ...] = ()
    real_volume: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        _same_lengths(
            "BarColumns",
            (
                self.open_time,
                self.open,
                self.high,
                self.low,
                self.close,
                self.tick_volume,
                self.spread_points,
                self.real_volume,
            ),
        )

    def __len__(self) -> int:
        return len(self.open_time)


@dataclass(frozen=True, slots=True, kw_only=True)
class BrokerPosition:
    """``positions_get()``. ``stop_loss`` absent = position sans stop (incident critique pour le système)."""

    ticket: int
    identifier: int
    symbol: str
    side: Side
    volume: Decimal
    open_price: Decimal
    current_price: Decimal
    stop_loss: Decimal | None
    take_profit: Decimal | None
    open_time_msc: int
    magic: int
    comment: str
    profit: Decimal
    swap: Decimal
    reason_raw: int


@dataclass(frozen=True, slots=True, kw_only=True)
class BrokerOrder:
    """Ordre en attente (``orders_get``) ou de l'historique (``history_orders_get``)."""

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
    expiration: int | None  # heure du serveur brute, secondes
    filling: FillingPolicy
    magic: int
    comment: str
    position_ticket: int | None
    reason_raw: int


@dataclass(frozen=True, slots=True, kw_only=True)
class BrokerDeal:
    """Transaction de l'historique (``history_deals_get``). Montants dans la devise du compte."""

    ticket: int
    order_ticket: int | None
    position_ticket: int | None
    time_msc: int
    type_raw: int
    entry_raw: int
    reason_raw: int
    symbol: str
    volume: Decimal
    price: Decimal
    profit: Decimal
    commission: Decimal
    swap: Decimal
    fee: Decimal
    magic: int
    comment: str


@dataclass(frozen=True, slots=True, kw_only=True)
class BrokerRequest:
    """Demande au serveur de trading (``MqlTradeRequest`` restreinte). Sa forme est vérifiée à la construction ; sa
    recevabilité, par le serveur (``check`` puis ``send``)."""

    action: TradeAction
    symbol: str
    order_type: BrokerOrderType | None = None
    volume: Decimal | None = None
    price: Decimal | None = None
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    deviation_points: int = 0
    magic: int = 0
    comment: str = ""
    filling: FillingPolicy = FillingPolicy.FOK
    time_policy: TimePolicy = TimePolicy.GTC
    expiration: int | None = None  # heure du serveur brute, secondes (TimePolicy.SPECIFIED)
    position_ticket: int | None = None  # fermeture (DEAL) ou modification (SLTP)
    order_ticket: int | None = None  # annulation (REMOVE)

    def __post_init__(self) -> None:
        self._check_values()
        self._check_action()

    def _check_values(self) -> None:
        for name in ("volume", "price", "stop_loss", "take_profit"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, Decimal) or not value.is_finite() or value <= 0):
                raise ValueError(f"BrokerRequest.{name} : Decimal fini et positif")
        if self.deviation_points < 0 or self.magic < 0:
            raise ValueError("BrokerRequest : déviation et numéro magique positifs ou nuls")
        if (self.time_policy is TimePolicy.SPECIFIED) != (self.expiration is not None):
            raise ValueError("BrokerRequest : une échéance précise exige TimePolicy.SPECIFIED, et réciproquement")

    def _check_action(self) -> None:
        match self.action:
            case TradeAction.DEAL:
                if self.order_type is None or not self.order_type.is_market or self.volume is None:
                    raise ValueError("BrokerRequest DEAL : type au marché et volume obligatoires")
                if self.order_ticket is not None:
                    raise ValueError("BrokerRequest DEAL : pas de ticket d'ordre")
            case TradeAction.PENDING:
                if self.order_type is None or self.order_type.is_market or self.volume is None or self.price is None:
                    raise ValueError("BrokerRequest PENDING : type limite ou stop, volume et prix obligatoires")
                if self.position_ticket is not None or self.order_ticket is not None:
                    raise ValueError("BrokerRequest PENDING : ni position ni ordre visés")
            case TradeAction.SLTP:
                if self.position_ticket is None or self.order_type is not None or self.volume is not None:
                    raise ValueError("BrokerRequest SLTP : position visée seulement, sans type ni volume")
            case TradeAction.REMOVE:
                if self.order_ticket is None or self.order_type is not None or self.volume is not None:
                    raise ValueError("BrokerRequest REMOVE : ordre visé seulement, sans type ni volume")


@dataclass(frozen=True, slots=True, kw_only=True)
class BrokerCheckResult:
    """``order_check()`` : ``retcode`` = ``CHECK_OK`` si la demande est recevable."""

    retcode: int
    comment: str
    margin: Decimal
    margin_free_after: Decimal

    @property
    def ok(self) -> bool:
        return self.retcode == CHECK_OK


@dataclass(frozen=True, slots=True, kw_only=True)
class BrokerTradeResult:
    """``order_send()`` : réponse reçue du serveur. Une réponse perdue lève ``BrokerOutcomeUnknownError``."""

    retcode: int
    comment: str = ""
    order_ticket: int | None = None
    deal_ticket: int | None = None
    volume: Decimal | None = None
    price: Decimal | None = None
    bid: Decimal | None = None
    ask: Decimal | None = None
    latency_ms: int = 0

    @property
    def outcome(self) -> SendOutcome:
        return classify_retcode(self.retcode)

    @property
    def executed(self) -> bool:
        return self.outcome is SendOutcome.EXECUTED

    @property
    def uncertain(self) -> bool:
        """Vrai pour toute issue non certaine (``TIMEOUT``, ``ERROR``, ``CONNECTION``, code inconnu)."""
        return self.outcome is SendOutcome.UNKNOWN

    @property
    def known_retcode(self) -> TradeRetcode | None:
        try:
            return TradeRetcode(self.retcode)
        except ValueError:
            return None


class MarketDataPort(Protocol):
    """Lecture du marché (collecte, découverte). Heures du serveur brutes ; intervalles [début, fin)."""

    @property
    def data_origin(self) -> DataOrigin:
        """Provenance des données servies : ``XM_DEMO`` ou ``XM_REAL`` pour le terminal, ``SIMULATED`` pour un faux."""
        ...

    def server_time(self) -> int:
        """Dernière heure connue du serveur, en secondes (brute)."""
        ...

    def symbol_names(self) -> tuple[str, ...]: ...

    def symbol_info(self, symbol: str) -> BrokerSymbolInfo: ...

    def last_tick(self, symbol: str) -> BrokerTick: ...

    def ticks_range(self, symbol: str, start_msc: int, end_msc: int) -> TickColumns: ...

    def bars_range(self, symbol: str, timeframe: Timeframe, start: int, end: int) -> BarColumns: ...

    def calc_margin(self, order_type: BrokerOrderType, symbol: str, volume: Decimal, price: Decimal) -> Decimal:
        """``order_calc_margin`` : marge exigée, dans la devise du compte."""
        ...


class BrokerPort(MarketDataPort, Protocol):
    """Port complet du connecteur : session, compte, positions, ordres, historique, vérification et envoi."""

    def connect(self, login: int, server: str, password: SecretValue) -> None:
        """Ouvre la session ; le mot de passe n'est révélé qu'au dernier moment et jamais conservé."""
        ...

    def disconnect(self) -> None: ...

    def account_info(self) -> BrokerAccountInfo: ...

    def terminal_info(self) -> BrokerTerminalInfo: ...

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]: ...

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]: ...

    def history_orders(
        self, start: int, end: int, *, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        """Ordres terminés de l'intervalle [start, end) en heure du serveur (secondes)."""
        ...

    def history_deals(
        self,
        start: int,
        end: int,
        *,
        magic: int | None = None,
        comment: str | None = None,
        position_ticket: int | None = None,
    ) -> tuple[BrokerDeal, ...]:
        """Transactions de l'intervalle [start, end) en heure du serveur (secondes)."""
        ...

    def check(self, request: BrokerRequest) -> BrokerCheckResult: ...

    def send(self, request: BrokerRequest) -> BrokerTradeResult:
        """Envoie la demande. ``BrokerDisconnectedError`` : rien n'a été transmis, et c'est certain (constaté avant
        l'appel au terminal). ``BrokerOutcomeUnknownError`` ou ``BrokerTradeResult.outcome`` = ``UNKNOWN`` : issue
        inconnue, réconciliation obligatoire avant toute nouvelle tentative, jamais de renvoi."""
        ...


# ---------------------------------------------------------------------------------------------------------------------
# Passerelle de modèles (jalon 3.1, ADR 0037)
#
# Interface commune à l'AI Trader et au laboratoire (elle remplace le ResearchModelPort prévu au jalon 2.6). Seule la
# passerelle lit les clés des fournisseurs ; l'appelant ne détient jamais de secret.
# ---------------------------------------------------------------------------------------------------------------------


class ModelGatewayPort(Protocol):
    def complete(self, request: ModelRequest) -> ModelResponse:
        """Traite la requête et rend toujours une réponse typée : refus (budget, classe de données, date de
        connaissance, secret, capacité), délai, erreur du fournisseur ou sortie invalide sont des statuts, jamais des
        exceptions. Garanties :

        - idempotence par ``request_id`` : une requête déjà traitée rend la même réponse, sans nouvel appel ni nouvelle
          facturation ; une requête en cours est attendue ;
        - le budget est réservé avant l'appel contre tous les plafonds (requête, jour, rôle, expérience, ombre) et
          régularisé ensuite ; une facturation incertaine impute la réservation entière ;
        - la réponse porte la provenance la plus faible des entrées et la garantie temporelle de son régime.

        Une ``ValueError`` signale seulement une erreur de programmation (même ``request_id`` pour un autre contenu).
        """
        ...


# ---------------------------------------------------------------------------------------------------------------------
# Lecture du laboratoire (jalon 3.1, accord de principe ; signature arrêtée avec le chantier 2 :
# docs/lab/interface-lot3.md)
#
# L'agent lit, n'écrit jamais. Règle de lecture (arbitrage de la coordination du 2026-12-07, option C, complété par la
# migration 0006) : une révision de connaissance ou un état de régime n'est rendu à l'instant t que si les trois termes
# tiennent : il était enregistré en base à t (``recorded_at <= t``, horloge de la base), sa transaction était validée
# et visible à t (``visible_from <= t``, marque posée au moment de la validation) et son contrat l'autorise à t
# (``KnowledgeEntry.usable_at``, ``RegimeState.usable_at``). Le port rend exactement ce que le système savait à t : un
# rejeu ou l'audit d'une décision n'y voit rien d'enregistré ni de validé plus tard ; une transaction annulée n'y laisse
# rien. Une lecture « en direct » trop proche du présent est refusée (``LiveReadTooRecentError``) : t doit précéder
# l'heure de la base d'au moins ``VISIBILITY_MARGIN``. Cette marge est une protection complémentaire ; la preuve que
# tout ce qui est marqué visible avant t est bien validé et lu vient de l'implémentation (barrière de validation de la
# lecture PostgreSQL, docs/lab/registre-schema-0006.md). Le rejeu d'une décision utilise exactement l'instant t de sa
# lecture en direct. La branche « recalculé après coup » de ``RegimeState.usable_at`` reste
# interne au laboratoire (reconstruction à date dans un backtest) et n'est jamais servie par ce port. Les connaissances
# réfutées ou usées restent lisibles ; un état ``INSUFFICIENT_DATA`` est rendu, pas omis.
# ---------------------------------------------------------------------------------------------------------------------


VISIBILITY_MARGIN: Final = timedelta(seconds=5)
"""Écart minimal entre l'instant d'une lecture du laboratoire et l'heure de la base (protection complémentaire)."""


class LiveReadTooRecentError(RuntimeError):
    """Lecture du laboratoire refusée : l'instant demandé tombe dans les ``VISIBILITY_MARGIN`` précédant l'heure de la
    base (ou après elle). Ce qui se valide en ce moment pourrait encore manquer à la lecture et apparaître au rejeu :
    l'appelant relit à un instant plus ancien, jamais en élargissant la marge."""


class LabReadUnavailableError(RuntimeError):
    """Lecture du laboratoire impossible à prouver complète : la preuve de visibilité de l'implémentation (barrière
    de validation de la lecture PostgreSQL) n'a pas pu être établie dans le délai. Échec fermé : rien n'est rendu,
    l'appelant traite la mémoire comme indisponible et réessaie plus tard."""


class StatusJournalPort(Protocol):
    """Lecture vérifiée du statut d'une version de stratégie (ADR 0036, points 6 et 9) : seule source d'un statut pour
    un consommateur (Risk Engine). Le résultat vient de ``traderia.core.status_journal.verify_status_journal`` ;
    ``VerifiedStatus.degraded`` bloque toute nouvelle entrée. Les clés acceptées sont fournies par le consommateur
    (clés publiques ``owner-*`` de ``config/keys``), jamais lues dans le registre."""

    def verified_status(
        self, strategy_id: str, version: str, public_keys: Mapping[str, Ed25519PublicKey]
    ) -> VerifiedStatus: ...


class LabReadPort(Protocol):
    def knowledge_as_of(
        self,
        instant: datetime,
        *,
        claims: frozenset[Claim] | None = None,
        tags: frozenset[str] | None = None,
    ) -> Mapping[UUID, KnowledgeEntry]:
        """Dernière révision enregistrée et visible à ``instant`` et utilisable à cet instant, pour chaque
        connaissance, filtrée par affirmation et étiquettes. ``LiveReadTooRecentError`` si ``instant`` tombe dans la
        marge de visibilité ; ``LabReadUnavailableError`` si la visibilité ne peut être prouvée."""
        ...

    def regime_states(
        self,
        instant: datetime,
        *,
        scope: RegimeScope,
        timeframe: Timeframe,
        symbol: str | None = None,
        asset_class: AssetClass | None = None,
        universe: str | None = None,
        horizon: StrategyHorizon | None = None,
    ) -> tuple[RegimeState, ...]:
        """États enregistrés et visibles à ``instant`` et utilisables à cet instant pour cette portée, du plus récent
        au plus ancien (``available_at``). Un état recalculé après coup n'est jamais rendu avant son enregistrement.
        ``LiveReadTooRecentError`` si ``instant`` tombe dans la marge de visibilité ; ``LabReadUnavailableError`` si la
        visibilité ne peut être prouvée."""
        ...


class InMemoryLabReader:
    """Double de test de ``LabReadPort`` (données ``SIMULATED`` en pratique) et référence de conformité : chaque
    révision et chaque état de régime porte l'instant de son enregistrement (``recorded_at``, horloge de la base) et
    celui où sa transaction est devenue visible (``visible_from``, par défaut ``recorded_at``) ; ce qui est enregistré
    ou rendu visible après ``instant`` est invisible, même si son ``updated_at`` ou son ``available_at`` le précède, et
    même si la branche « recalculé » de ``RegimeState.usable_at`` l'admettrait. L'horloge ``clock`` tient lieu
    d'heure de la base pour le refus des lectures trop récentes (``VISIBILITY_MARGIN``)."""

    def __init__(self, *, clock: Clock) -> None:
        self._clock = clock
        self._knowledge: list[tuple[KnowledgeEntry, datetime, datetime]] = []
        self._regimes: list[tuple[RegimeState, datetime, datetime]] = []

    @staticmethod
    def _visible_from(recorded_at: datetime, visible_from: datetime | None) -> datetime:
        if visible_from is None:
            return recorded_at
        if visible_from < recorded_at:
            raise ValueError("une ligne n'est pas visible avant son enregistrement")
        return visible_from

    def _check_live(self, instant: datetime) -> None:
        if instant > self._clock.now() - VISIBILITY_MARGIN:
            raise LiveReadTooRecentError(
                f"lecture du laboratoire à {instant.isoformat()} refusée : moins de {VISIBILITY_MARGIN} avant l'heure "
                "de la base"
            )

    def add_knowledge(
        self, entry: KnowledgeEntry, recorded_at: datetime, *, visible_from: datetime | None = None
    ) -> None:
        if recorded_at < entry.updated_at:
            raise ValueError("une révision n'est pas enregistrée avant sa date de mise à jour")
        self._knowledge.append((entry, recorded_at, self._visible_from(recorded_at, visible_from)))

    def add_regime(self, state: RegimeState, recorded_at: datetime, *, visible_from: datetime | None = None) -> None:
        if recorded_at < state.available_at:
            raise ValueError("un état de régime n'est pas enregistré avant sa publication")
        self._regimes.append((state, recorded_at, self._visible_from(recorded_at, visible_from)))

    def knowledge_as_of(
        self,
        instant: datetime,
        *,
        claims: frozenset[Claim] | None = None,
        tags: frozenset[str] | None = None,
    ) -> Mapping[UUID, KnowledgeEntry]:
        self._check_live(instant)
        visible = [e for e, recorded, shown in self._knowledge if recorded <= instant and shown <= instant]
        latest = knowledge_as_of(visible, instant)
        return {
            k: e
            for k, e in latest.items()
            if (claims is None or e.claim in claims) and (tags is None or tags & set(e.tags))
        }

    def regime_states(
        self,
        instant: datetime,
        *,
        scope: RegimeScope,
        timeframe: Timeframe,
        symbol: str | None = None,
        asset_class: AssetClass | None = None,
        universe: str | None = None,
        horizon: StrategyHorizon | None = None,
    ) -> tuple[RegimeState, ...]:
        self._check_live(instant)
        found = [
            s
            for s, recorded, shown in self._regimes
            if recorded <= instant
            and shown <= instant
            and s.scope == scope
            and s.timeframe == timeframe
            and s.symbol == symbol
            and s.asset_class == asset_class
            and s.universe == universe
            and (horizon is None or s.horizon == horizon)
            and s.usable_at(instant)
        ]
        return tuple(sorted(found, key=lambda s: s.available_at, reverse=True))


# --- Lecture des contenus de sources selon leurs droits (ADR 0038 § 6, jalon 3.3) -----------------------------------
# Seul chemin par lequel le moteur d'intelligence, l'agent et l'API lisent un contenu collecté. Lecture seule : aucune
# méthode n'écrit, ne déclenche de collecte ni ne touche au contrôle ou au courtier.

SourceReadUse = Literal["ALGORITHMIC_USE", "TRADING_DECISION", "DISPLAY"]
"""Usages servis par le port de lecture. Transformation et transmission à l'IA passent par ``select_for`` avant la
passerelle de modèles ; l'apprentissage par le laboratoire."""

DECISION_USES: Final[frozenset[SourceReadUse]] = frozenset({"ALGORITHMIC_USE", "TRADING_DECISION"})


@dataclass(frozen=True, slots=True)
class SourceRead:
    """Résultat d'une lecture : les contenus servis, et les seuls identifiants de ceux retenus (traçabilité, jamais
    leur contenu). Un contenu servi reste une donnée non fiable, jamais une instruction."""

    items: tuple[SourceItem, ...]
    withheld: tuple[UUID, ...]


class SourceReadUnavailableError(RuntimeError):
    """Lecture des sources impossible à prouver complète, ou base injoignable. Échec fermé : rien n'est rendu, et le
    message ne cite aucun contenu. L'absence de lecture ne veut jamais dire « aucun événement »."""


class SourceReadPort(Protocol):
    """Port du noyau prévu par l'ADR 0038 § 6 (« Qui vérifie quels droits ») : usage algorithmique et décision de
    trading pour le moteur d'intelligence (3.3) et l'agent (3.6), affichage pour l'API (lot 4). Lecture seule, une
    seule méthode ; aucune écriture, aucune collecte."""

    def visible_items(
        self,
        instant: datetime,
        *,
        uses: frozenset[SourceReadUse],
        kind: SourceKind | None = None,
        source_id: str | None = None,
    ) -> SourceRead:
        """Dernière révision de chaque chaîne enregistrée, visible et disponible à ``instant``, servie seulement si
        les droits à la collecte **et** les droits actuels couvrent **tous** les ``uses``. Pour un usage de décision
        (``DECISION_USES``), la source doit en plus être ``ACTIVE`` : une source suspendue, retirée, candidate ou
        inconnue ne contribue à aucune décision. ``LiveReadTooRecentError`` si ``instant`` tombe dans la marge de
        visibilité ; ``SourceReadUnavailableError`` si la visibilité ne peut être prouvée ; ``ValueError`` sans
        usage."""
        ...


# ---------------------------------------------------------------------------------------------------------------------
# Producteur de stratégie en simulation (ADR 0044, amendement 1)
# ---------------------------------------------------------------------------------------------------------------------


class BarSource(Protocol):
    """Barres closes d'une seule provenance, déclarée par la source et jamais par l'appelant."""

    @property
    def data_origin(self) -> DataOrigin: ...

    def closed_bars(self, symbol: str, timeframe: Timeframe, *, until: datetime, count: int) -> tuple[Bar, ...]:
        """Les ``count`` dernières barres closes à ``until`` (UTC), de la plus ancienne à la plus récente ; moins s'il
        en manque. Jamais une barre connue après ``until``."""
        ...


class IntentPublisher(Protocol):
    """Dépôt d'une intention pour le service de contrôle. Une intention ne vaut jamais ordre."""

    def publish(self, intent: TradeIntent) -> None:
        """Enregistre et publie l'intention ensemble, ou pas du tout. Republier la même est sans effet ; un autre
        contenu sous le même ``intent_id`` est refusé."""
        ...
