"""Mode observation du compte de démo A (docs/reports/2026-12-13-projet-mode-observation-a.md). **Approuvé avec 2-a** :
la règle de la PR n° 41 (droits de négociation actifs : arrêt) reste active jusqu'à la fusion et aux tests de ce mode.
Un seul point d'entrée, ``python -m traderia.mt5.observation_launch``, lancé par le propriétaire après un feu vert
distinct.

Le propriétaire ouvre lui-même son compte dans un terminal réservé à ce compte. Ce module s'y rattache sans identifiant
ni mot de passe, puis lit. Trois barrières, de la plus sûre à la plus faible :

1. **le terminal** : « Algo Trading » coupé et l'option « désactiver le trading par l'API Python » cochée, relus avant
   et après chaque lot ; un champ absent, vide ou d'un autre type vaut un refus ;
2. **la liste fermée** : ce module ne garde que des fonctions de lecture, enveloppées. Le paquet officiel n'est plus
   atteignable par un attribut (ses fonctions le donnent par ``__self__``). Python n'empêche pas un code hostile du même
   processus de le réimporter ;
3. **le constat** : ni position, ni ordre, ni nouvelle ligne d'historique, sinon le lot est jeté et la session fermée.

Toute sortie par exception, prévue ou non, détache Python et arrête l'observation pour de bon, avec un code et jamais le
message d'origine.

Aucun de ces contrôles ne dit quel mot de passe a servi. Les droits du compte sont rapportés tels quels.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import PureWindowsPath
from types import MappingProxyType
from typing import Any, Final, Protocol

import structlog

from traderia.core.contracts.enums import DataOrigin, RequestCategory
from traderia.core.ports import BrokerSymbolInfo, BrokerTerminalInfo, BrokerTick, Clock

from .accounts import DemoAccountConfig, check_account
from .adapter import (
    ACCOUNT_STOPOUT_MODE_PERCENT,
    DEFAULT_TIMEOUT_MS,
    account_from_mt5,
    symbol_from_mt5,
    tick_from_mt5,
)
from .host import ProcessIdentity
from .official import is_official_module
from .rate_limit import RateLimiter

_log = structlog.get_logger(__name__)

OBSERVED_ACCOUNT: Final = "xm-demo-a"

SESSION_FUNCTIONS: Final = ("initialize", "shutdown", "last_error")
STATE_FUNCTIONS: Final = (
    "account_info",
    "terminal_info",
    "positions_get",
    "orders_get",
    "history_orders_get",
    "history_deals_get",
)
MARKET_FUNCTIONS: Final = ("symbols_get", "symbol_info", "symbol_info_tick")
"""Seules fonctions du paquet que ce mode connaît. ``symbol_select`` est exclu : il modifie l'observation du marché."""

AUTHENTICATION: Final = "mot de passe principal déclaré par le propriétaire, non prouvé par l'API"

type Calls = Mapping[str, Callable[..., Any]]


class ObservationStoppedError(RuntimeError):
    """Arrêt définitif de cette observation ; les motifs sont des codes, jamais un identifiant ni une valeur."""

    def __init__(self, *reasons: str) -> None:
        super().__init__("observation arrêtée : " + ", ".join(reasons))
        self.reasons = reasons


class Machine(Protocol):
    """Ce que le poste dit hors du terminal."""

    def open_ports(self) -> tuple[int, ...]:
        """Serveurs internes de MetaTrader à l'écoute (22345 et 22346)."""
        ...

    def running_terminals(self) -> tuple[str, ...]:
        """Chemin de chaque ``terminal64.exe`` en marche."""
        ...

    def terminal_processes(self) -> tuple[ProcessIdentity, ...]:
        """Identité (chemin, PID, heure de démarrage) de chaque ``terminal64.exe`` en marche."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class ObservationFacts:
    """Faits constatés au rattachement, rapportés sans interprétation."""

    data_origin: DataOrigin
    account_trade_allowed: bool
    trading_rights: str
    authentication: str
    dlls_allowed: object  # tel que rapporté : un programme chargé pourrait s'en servir
    build: object


@dataclass(frozen=True, slots=True)
class _State:
    history: frozenset[tuple[str, int]]
    facts: ObservationFacts


def _wrapped(module: object, names: tuple[str, ...]) -> Calls:
    """Fonctions du module, chacune derrière une fermeture qui ne montre pas le module."""

    def wrap(name: str) -> Callable[..., Any]:
        original = getattr(module, name)

        def call(*args: Any, **kwargs: Any) -> Any:
            return original(*args, **kwargs)

        return call

    return MappingProxyType({name: wrap(name) for name in names})


class MarketReads:
    """Ce qu'un lot peut lire ; inutilisable après son lot. Trois méthodes, aucune écriture."""

    __slots__ = ("_calls", "_limiter", "_live")

    def __init__(self, calls: Calls, limiter: RateLimiter) -> None:
        self._calls = calls
        self._limiter = limiter
        self._live = True

    def _end(self) -> None:
        self._live = False

    def _read(self, category: RequestCategory, name: str, *args: str) -> Any:
        if not self._live:
            raise ObservationStoppedError("BATCH_ENDED")
        self._limiter.acquire(category, args[0] if category is RequestCategory.PRICE_POLL else None)
        return self._calls[name](*args)

    def names(self) -> tuple[str, ...]:
        rows = self._read(RequestCategory.INFO, "symbols_get")
        if rows is None:
            raise ObservationStoppedError("MARKET_UNREADABLE")
        return tuple(str(row.name) for row in rows)

    def symbol(self, name: str) -> BrokerSymbolInfo:
        row = self._read(RequestCategory.INFO, "symbol_info", name)
        if row is None:
            raise ObservationStoppedError("MARKET_UNREADABLE")
        return symbol_from_mt5(row)

    def tick(self, name: str) -> BrokerTick | None:
        """Dernier prix d'un symbole déjà visible ; ``None`` sinon, ou sans prix."""
        if not self.symbol(name).visible:
            return None
        row = self._read(RequestCategory.PRICE_POLL, "symbol_info_tick", name)
        return None if row is None else tick_from_mt5(row)


class Observation:
    """Une observation, une seule session, aucune reprise. ``open``, puis des lots, puis ``close``."""

    def __init__(
        self, module: object, config: DemoAccountConfig, limiter: RateLimiter, *, machine: Machine, clock: Clock
    ) -> None:
        if config.account_ref != OBSERVED_ACCOUNT:
            raise ObservationStoppedError("ACCOUNT_NOT_OBSERVABLE")
        self._expected = config.require_filled()
        self._path = PureWindowsPath(config.terminal_path)
        if not config.portable or self._path.parent.name.lower() != OBSERVED_ACCOUNT:
            raise ObservationStoppedError("TERMINAL_NOT_DEDICATED")
        self._session = _wrapped(module, SESSION_FUNCTIONS)
        self._state = _wrapped(module, STATE_FUNCTIONS)
        self._market = _wrapped(module, MARKET_FUNCTIONS)
        self._official = is_official_module(module)
        self._limiter = limiter
        self._machine = machine
        self._clock = clock
        self._known: frozenset[tuple[str, int]] | None = None  # historique au rattachement ; None : session fermée
        self._attached = False
        self._stopped = False
        self._terminal: ProcessIdentity | None = None  # instance contrôlée avant ``initialize`` (P0-3, V14)

    def open(self) -> ObservationFacts:
        self._require_not_stopped()
        return self._or_end(self._attach)

    def batch[R](self, read: Callable[[MarketReads], R]) -> R:
        """Lit entre deux contrôles complets. Au moindre écart, le résultat est jeté et la session fermée."""
        self._require_not_stopped()
        if self._known is None:
            raise ObservationStoppedError("NOT_OPEN")
        self._or_end(self._unchanged)
        reads = MarketReads(self._market, self._limiter)
        try:
            result = self._or_end(lambda: read(reads), "READER_FAILED")
        finally:
            reads._end()
        self._or_end(self._unchanged)
        return result

    def close(self) -> None:
        if self._known is not None:
            self._end()

    # --- sortie unique

    def _require_not_stopped(self) -> None:
        if self._stopped:
            raise ObservationStoppedError("ALREADY_STOPPED")

    def _or_end[R](self, step: Callable[[], R], failure: str = "UNEXPECTED_FAILURE") -> R:
        """Exécute une étape ; toute exception met fin à l'observation. L'arrêt se lève hors du ``except`` : l'erreur
        d'origine, dont le message peut citer le compte, ne le suit pas."""
        try:
            return step()
        except ObservationStoppedError as exc:
            reasons = exc.reasons
        except Exception as exc:
            _log.error("observation.failed", step=failure, error=type(exc).__name__)
            reasons = (failure,)
        except BaseException:
            self._end()
            raise
        self._end()
        raise ObservationStoppedError(*reasons)

    def _end(self) -> None:
        """Détache Python, une seule fois ; le terminal du propriétaire reste ouvert."""
        self._stopped = True
        self._known = None
        if not self._attached:
            return
        self._attached = False
        try:
            self._session["shutdown"]()
        except Exception as exc:
            _log.error("observation.shutdown_failed", error=type(exc).__name__)

    # --- contrôles

    def _attach(self) -> ObservationFacts:
        self._limiter.acquire(RequestCategory.INFO, None)  # avant le contrôle : aucune attente entre lui et l'appel
        self._check_machine()  # juste avant : ``initialize`` lancerait un terminal fermé
        self._attached = True  # avant l'appel : un échec a pu ouvrir la liaison
        done = self._session["initialize"](
            self._expected.terminal_path, timeout=DEFAULT_TIMEOUT_MS, portable=self._expected.portable
        )
        if done is not True:
            raise ObservationStoppedError("ATTACH_FAILED")
        state = self._look()
        self._known = state.history
        return state.facts

    def _check_machine(self) -> None:
        reasons = []
        if self._machine.open_ports():
            reasons.append("INTERNAL_SERVER_LISTENING")
        if self._path not in {PureWindowsPath(path) for path in self._machine.running_terminals()}:
            reasons.append("TERMINAL_NOT_RUNNING")
        if reasons:
            raise ObservationStoppedError(*reasons)
        self._same_terminal()

    def _same_terminal(self) -> None:
        """Le terminal fermé juste avant ``initialize`` est relancé par lui, au même chemin : seule l'instance le dit.
        La première lecture fixe l'instance ; toute autre ensuite arrête l'observation. Le terminal relancé n'est
        jamais fermé ici : il appartient au propriétaire."""
        mine = [found for found in self._machine.terminal_processes() if PureWindowsPath(found.image) == self._path]
        if not mine:
            raise ObservationStoppedError("TERMINAL_NOT_RUNNING")
        if len(mine) > 1:
            raise ObservationStoppedError("TERMINAL_NOT_UNIQUE")
        if self._terminal is None:
            self._terminal = mine[0]
        elif mine[0] != self._terminal:
            raise ObservationStoppedError("UNEXPECTED_LAUNCH")

    def _unchanged(self) -> None:
        known = self._known
        if self._look().history != known:
            raise ObservationStoppedError("NEW_HISTORY")

    def _read_state(self, category: RequestCategory, name: str, *args: int) -> Any:
        self._limiter.acquire(category, None)
        found = self._state[name](*args)
        if found is None:  # une lecture en échec n'est jamais une liste vide
            raise ObservationStoppedError("STATE_UNREADABLE")
        return found

    def _look(self) -> _State:
        """État complet : poste, terminal, compte, positions, ordres et historique."""
        self._check_machine()
        raw = self._read_state(RequestCategory.INFO, "terminal_info")
        reasons = []
        if getattr(raw, "trade_allowed", None) is not False:
            reasons.append("TERMINAL_ALGO_TRADING_NOT_OFF")
        if getattr(raw, "tradeapi_disabled", None) is not True:
            reasons.append("TERMINAL_API_TRADING_NOT_OFF")
        folder = getattr(raw, "path", None)
        if not isinstance(folder, str) or PureWindowsPath(folder) != self._path.parent:
            reasons.append("TERMINAL_OTHER_INSTANCE")
        data = getattr(raw, "data_path", None)  # hors du mode portable, les données sont sous %APPDATA% (H-MT5-08)
        if not isinstance(data, str) or not isinstance(folder, str) or PureWindowsPath(data) != PureWindowsPath(folder):
            reasons.append("TERMINAL_NOT_PORTABLE")
        raw_account = self._read_state(RequestCategory.INFO, "account_info")
        account = account_from_mt5(raw_account)
        link = BrokerTerminalInfo(connected=getattr(raw, "connected", None) is True, trade_allowed=False, build=0)
        reasons += check_account(account, link, self._expected)
        if int(raw_account.margin_so_mode) != ACCOUNT_STOPOUT_MODE_PERCENT:
            reasons.append("STOPOUT_MODE_NOT_PERCENT")
        if len(self._read_state(RequestCategory.INFO, "positions_get")):
            reasons.append("POSITION_OPEN")
        if len(self._read_state(RequestCategory.INFO, "orders_get")):
            reasons.append("ORDER_PENDING")
        end = int((self._clock.now() + timedelta(days=2)).timestamp())  # au-delà de tout décalage du serveur
        history = frozenset(
            (name, int(row.ticket))
            for name in ("history_orders_get", "history_deals_get")
            for row in self._read_state(RequestCategory.HISTORY, name, 0, end)
        )
        if reasons:
            raise ObservationStoppedError(*reasons)
        return _State(
            history,
            ObservationFacts(
                data_origin=DataOrigin.XM_DEMO if self._official else DataOrigin.SIMULATED,
                account_trade_allowed=account.trade_allowed,
                trading_rights=f"droits de négociation {'présents' if account.trade_allowed else 'absents'}",
                authentication=AUTHENTICATION,
                dlls_allowed=getattr(raw, "dlls_allowed", None),
                build=getattr(raw, "build", None),
            ),
        )
