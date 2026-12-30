"""Mode observation du compte de démo A (docs/reports/2026-12-13-projet-mode-observation-a.md). **Approuvé avec 2-a** :
la règle de la PR n° 41 (droits de négociation actifs : arrêt) reste active jusqu'à la fusion et aux tests de ce mode.
Point d'entrée de ce mode : ``python -m traderia.mt5.observation_launch``, lancé par le propriétaire après un feu vert
distinct. D12 (``d12_launch``) et HISTO-XM (``histo_launch``) ont chacun le leur et reprennent ce rattachement.

Le propriétaire ouvre lui-même son compte dans un terminal réservé à ce compte. Ce module s'y rattache sans identifiant
ni mot de passe, puis lit. Trois barrières, de la plus sûre à la plus faible :

1. **le terminal** : « Algo Trading » coupé et l'option « désactiver le trading par l'API Python » cochée, relus avant
   et après chaque lot ; un champ absent, vide ou d'un autre type vaut un refus ;
2. **la liste fermée** : ce module ne garde que des fonctions de lecture, enveloppées. Le paquet officiel n'est plus
   atteignable par un attribut (ses fonctions le donnent par ``__self__``). Python n'empêche pas un code hostile du même
   processus de le réimporter ;
3. **le constat** : ni position, ni ordre, ni nouvelle ligne d'historique, sinon le lot est jeté et la session fermée.

Lanceur à paliers (N3, V25) : chaque état complet se lit par paliers, dans cet ordre, et le premier palier en échec
arrête la lecture, sans aucun appel des paliers suivants :

1. ``poste`` : serveurs internes fermés, terminal désigné en marche, une seule instance, même processus ;
2. ``terminal`` : ``terminal_info`` (trading algorithmique coupé, protection Python active, même instance, dossier
   portable, liaison établie) ;
3. ``compte`` : ``account_info`` (identité, mode DÉMO, devise, levier, mode de marge et de stop-out) ;
4. ``engagements`` : ``positions_get`` puis ``orders_get`` ;
5. ``historique`` : ``history_orders_get`` puis ``history_deals_get``, seulement si une référence est nécessaire.

La référence d'historique ne sert qu'au contrôle d'invariance des lots. Une session qui fera des lots (une collecte) la
lit à l'ouverture, comme avant, et refait le contrôle complet avant et après chaque lot. Une session ouverte sans
référence (``history_baseline=False`` : le lanceur, qui ne fait aucun lot) ne lit pas l'historique et refuse tout lot.

Toute sortie par exception, prévue ou non, détache Python et arrête l'observation pour de bon, avec un code et jamais le
message d'origine.

Échec du rattachement (D11-e) : ``initialize`` rend autre chose que ``True`` (``ATTACH_FAILED``) ou lève
(``UNEXPECTED_FAILURE``). ``last_error`` est alors lu une fois, juste après, sans rien entre les deux, et son code
entier accompagne l'arrêt (``attach_error_code``), ou ``None`` s'il n'a pas pu être lu. Aucune nouvelle tentative. Ce
module ne l'interprète pas : seule la grille v3 le fait.

Lecture du solde (``balance_read``, D11, arbitrages du 17/12 à 23:51 et du 18/12 à 07:10) : au rattachement, le
palier compte dit si le solde du résultat d'``account_info`` qu'il vient de valider est un nombre fini, positif ou nul.
Aucun appel de plus ; ni le montant ni rien qui en dérive ne sort de ce module, qui ne garde que trois booléens
(``Progress``). Un solde invalide n'arrête rien : ``balance_read`` est faux, et les motifs d'arrêt ne changent pas.

Comptes B et C (première lecture de chacun, sur confirmation distincte du propriétaire) : mêmes contrôles, même ordre.
Le compte demandé doit être celui de la configuration et le dossier du terminal doit porter son nom. En plus, aucun
autre terminal ne doit tourner (``TERMINAL_NOT_ALONE``) ; A garde sa règle. La liste est fermée
(``OBSERVABLE_ACCOUNTS``) : R et le laboratoire n'en font pas partie. Un terminal que le compte Windows courant ne peut
pas interroger n'est pas vu.

Dernier compte du terminal (``last_account``) : après le contrôle du poste et juste avant ``initialize``, le fichier de
réglages du terminal désigné doit porter le compte déclaré. Un autre compte (``LAST_ACCOUNT_MISMATCH``), ou un fichier
qui ne permet pas de le dire (``LAST_ACCOUNT_UNREADABLE``), arrête l'observation sans aucun appel. Tous les points
d'entrée de ce mode en héritent, D12 et HISTO-XM compris. Ce contrôle ne remplace pas ceux du palier compte.

Aucun de ces contrôles ne dit quel mot de passe a servi. Les droits du compte sont rapportés tels quels.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import PureWindowsPath
from types import MappingProxyType
from typing import Any, ClassVar, Final, Protocol

import structlog

from traderia.core.contracts.enums import DataOrigin, RequestCategory
from traderia.core.ports import BrokerAccountInfo, BrokerSymbolInfo, BrokerTerminalInfo, BrokerTick, Clock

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
"""Compte observé par défaut, seul compte de la boucle et de D12."""
OBSERVABLE_ACCOUNTS: Final = (OBSERVED_ACCOUNT, "xm-demo-b", "xm-demo-c")
"""Liste fermée des comptes que ce mode peut observer."""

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

TIERS: Final = ("poste", "terminal", "compte", "engagements", "historique")
"""Paliers de la lecture d'un état complet, dans leur ordre."""

type Calls = Mapping[str, Callable[..., Any]]


class ObservationStoppedError(RuntimeError):
    """Arrêt définitif de cette observation ; les motifs sont des codes, jamais un identifiant ni une valeur.
    ``tier`` : le palier en échec, ou ``None`` hors des paliers (rattachement refusé, échec imprévu, etc.).
    ``initialize_failed`` : ``initialize`` a échoué (``ATTACH_FAILED`` s'il a rendu autre chose que ``True``,
    ``UNEXPECTED_FAILURE`` s'il a levé). ``attach_error_code`` : dans ce cas seulement, le code entier de ``last_error``
    tel que rendu, ou ``None`` s'il n'a pas pu être lu ; jamais interprété ici (D11-e : grille v3)."""

    def __init__(
        self,
        *reasons: str,
        tier: str | None = None,
        initialize_failed: bool = False,
        attach_error_code: int | None = None,
    ) -> None:
        super().__init__("observation arrêtée : " + ", ".join(reasons))
        self.reasons = reasons
        self.tier = tier
        self.initialize_failed = initialize_failed
        self.attach_error_code = attach_error_code if initialize_failed else None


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

    def holds_account(self, terminal_path: str, login: int, server: str) -> bool | None:
        """Le dernier compte de ce terminal est-il celui-ci ? ``None`` si son fichier ne permet pas de le dire."""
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


@dataclass(frozen=True, slots=True, kw_only=True)
class Progress:
    """Ce que le rattachement a obtenu, en trois résultats distincts ; aucun montant."""

    attached: bool = False  # ``initialize`` a rendu ``True``
    account_checked: bool = False  # palier compte passé : identité, mode, devise, levier, marges
    balance_read: bool = False  # et le solde de ce même résultat est un nombre fini, positif ou nul


def balance_is_valid(raw_account: object) -> bool:
    """Le solde du résultat d'``account_info`` est-il un nombre (entier ou flottant, jamais un booléen ni un texte),
    fini, positif ou nul ? Rend un booléen, jamais la valeur."""
    value = getattr(raw_account, "balance", None)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    return math.isfinite(value) and value >= 0


@dataclass(frozen=True, slots=True)
class _State:
    history: frozenset[tuple[str, int]] | None  # None : historique non lu (aucune référence demandée)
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

    ACCOUNTS: ClassVar[tuple[str, ...]] = OBSERVABLE_ACCOUNTS
    """Comptes acceptés. Seule la lecture unique des caractéristiques de R (``r_symbol_launch``) a sa propre liste."""

    def __init__(
        self,
        module: object,
        config: DemoAccountConfig,
        limiter: RateLimiter,
        *,
        machine: Machine,
        clock: Clock,
        history_baseline: bool = True,
        account: str = OBSERVED_ACCOUNT,
    ) -> None:
        if account not in self.ACCOUNTS or config.account_ref != account:
            raise ObservationStoppedError("ACCOUNT_NOT_OBSERVABLE")
        self._expected = config.require_filled()
        self._path = PureWindowsPath(config.terminal_path)
        if not config.portable or self._path.parent.name.lower() != account:
            raise ObservationStoppedError("TERMINAL_NOT_DEDICATED")
        self._session = _wrapped(module, SESSION_FUNCTIONS)
        self._state = _wrapped(module, STATE_FUNCTIONS)
        self._market = _wrapped(module, MARKET_FUNCTIONS)
        self._official = is_official_module(module)
        self._limiter = limiter
        self._machine = machine
        self._clock = clock
        self._history_baseline = history_baseline
        self._alone = account != OBSERVED_ACCOUNT  # tout autre compte que A : aucun autre terminal en marche
        self._known: frozenset[tuple[str, int]] | None = None  # historique au rattachement ; None : aucun
        self._open = False
        self._attached = False
        self._called = False
        self._stopped = False
        self._terminal: ProcessIdentity | None = None  # instance contrôlée avant ``initialize`` (P0-3, V14)
        self._progress = Progress()  # résultats du rattachement ; ceux des lots ne les changent pas

    @property
    def progress(self) -> Progress:
        """Rattachement, compte contrôlé, solde lu et validé : trois booléens, tels qu'obtenus au rattachement."""
        return self._progress

    @property
    def called(self) -> bool:
        """``initialize`` a été appelé, même s'il a levé ou échoué ; ne revient jamais à faux."""
        return self._called

    def open(self) -> ObservationFacts:
        self._require_not_stopped()
        return self._or_end(self._attach)

    def batch[R](self, read: Callable[[MarketReads], R]) -> R:
        """Lit entre deux contrôles complets. Au moindre écart, le résultat est jeté et la session fermée."""
        self._require_not_stopped()
        if not self._open:
            raise ObservationStoppedError("NOT_OPEN")
        if self._known is None:
            self._or_end(self._no_baseline)
        self._or_end(self._unchanged)
        reads = MarketReads(self._market, self._limiter)
        try:
            result = self._or_end(lambda: read(reads), "READER_FAILED")
        finally:
            reads._end()
        self._or_end(self._unchanged)
        return result

    def close(self) -> None:
        if self._open:
            self._end()

    # --- sortie unique

    def _require_not_stopped(self) -> None:
        if self._stopped:
            raise ObservationStoppedError("ALREADY_STOPPED")

    def _or_end[R](self, step: Callable[[], R], failure: str = "UNEXPECTED_FAILURE") -> R:
        """Exécute une étape ; toute exception met fin à l'observation. L'arrêt se lève hors du ``except`` : l'erreur
        d'origine, dont le message peut citer le compte, ne le suit pas."""
        tier: str | None = None
        initialize_failed = False
        code: int | None = None
        try:
            return step()
        except ObservationStoppedError as exc:
            reasons, tier = exc.reasons, exc.tier
            initialize_failed, code = exc.initialize_failed, exc.attach_error_code
        except Exception as exc:
            _log.error("observation.failed", step=failure, error=type(exc).__name__)
            reasons = (failure,)
        except BaseException:
            self._end()
            raise
        self._end()
        raise ObservationStoppedError(*reasons, tier=tier, initialize_failed=initialize_failed, attach_error_code=code)

    def _end(self) -> None:
        """Détache Python, une seule fois ; le terminal du propriétaire reste ouvert."""
        self._stopped = True
        self._open = False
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
        _tier("poste", self._check_machine)  # juste avant : ``initialize`` lancerait un terminal fermé
        _tier("poste", self._check_last_account)  # un seul petit fichier local, aucune attente
        self._attached = self._called = True  # avant l'appel : un échec a pu ouvrir la liaison
        stopped: ObservationStoppedError | None = None
        try:
            done = self._session["initialize"](
                self._expected.terminal_path, timeout=DEFAULT_TIMEOUT_MS, portable=self._expected.portable
            )
        except Exception as exc:  # un échec aussi : last_error tout de suite, puis la panne imprévue habituelle
            code = self._attach_error_code()
            _log.error("observation.failed", step="UNEXPECTED_FAILURE", error=type(exc).__name__)
            stopped = ObservationStoppedError("UNEXPECTED_FAILURE", initialize_failed=True, attach_error_code=code)
        else:
            if done is not True:
                code = self._attach_error_code()
                stopped = ObservationStoppedError("ATTACH_FAILED", initialize_failed=True, attach_error_code=code)
        if stopped is not None:
            raise stopped  # hors du ``except`` : l'erreur d'origine ne suit pas
        self._progress = Progress(attached=True)
        state = self._look(history=self._history_baseline)
        self._known = state.history
        self._open = True
        return state.facts

    def _attach_error_code(self) -> int | None:
        """Code de ``last_error``, lu une seule fois et tout de suite après l'échec de ``initialize`` (l'appel suivant
        l'effacerait), sans rien entre les deux. Gardé en entier s'il a la forme du paquet, ``(code entier, message)``
        ; sinon, ou si l'appel échoue, aucun code : il n'est jamais inventé. Le message n'est pas repris (il pourrait
        citer le compte)."""
        try:
            error = self._session["last_error"]()
        except Exception as exc:
            _log.error("observation.last_error_failed", error=type(exc).__name__)
            return None
        if isinstance(error, tuple) and len(error) == 2:
            code = error[0]
            if isinstance(code, int) and not isinstance(code, bool):
                return int(code)
        return None

    def _check_machine(self) -> None:
        reasons = []
        if self._machine.open_ports():
            reasons.append("INTERNAL_SERVER_LISTENING")
        running = {PureWindowsPath(path) for path in self._machine.running_terminals()}
        if self._path not in running:
            reasons.append("TERMINAL_NOT_RUNNING")
        if self._alone and running - {self._path}:
            reasons.append("TERMINAL_NOT_ALONE")
        if reasons:
            raise ObservationStoppedError(*reasons)
        self._same_terminal()

    def _check_last_account(self) -> None:
        """Refus avant ``initialize`` si le terminal désigné ne porte pas le compte déclaré ; aucune valeur ne sort."""
        expected = self._expected
        held = self._machine.holds_account(expected.terminal_path, expected.login, expected.server)
        if held is None:
            raise ObservationStoppedError("LAST_ACCOUNT_UNREADABLE")
        if held is not True:
            raise ObservationStoppedError("LAST_ACCOUNT_MISMATCH")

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

    def _no_baseline(self) -> None:
        raise ObservationStoppedError("NO_HISTORY_BASELINE")

    def _unchanged(self) -> None:
        known = self._known
        if self._look(history=True).history != known:
            raise ObservationStoppedError("NEW_HISTORY", tier="historique")

    def _read_state(self, category: RequestCategory, name: str, *args: int) -> Any:
        self._limiter.acquire(category, None)
        found = self._state[name](*args)
        if found is None:  # une lecture en échec n'est jamais une liste vide
            raise ObservationStoppedError("STATE_UNREADABLE")
        return found

    def _look(self, *, history: bool) -> _State:
        """État complet, palier par palier : le premier palier en échec arrête la lecture (aucun appel au-delà)."""
        _tier("poste", self._check_machine)
        raw = _tier("terminal", self._terminal_tier)
        account = _tier("compte", lambda: self._account_tier(raw))
        _tier("engagements", self._commitments_tier)
        seen = _tier("historique", self._history_tier) if history else None
        return _State(
            seen,
            ObservationFacts(
                data_origin=DataOrigin.XM_DEMO if self._official else DataOrigin.SIMULATED,
                account_trade_allowed=account.trade_allowed,
                trading_rights=f"droits de négociation {'présents' if account.trade_allowed else 'absents'}",
                authentication=AUTHENTICATION,
                dlls_allowed=getattr(raw, "dlls_allowed", None),
                build=getattr(raw, "build", None),
            ),
        )

    def _terminal_tier(self) -> Any:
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
        if getattr(raw, "connected", None) is not True:
            reasons.append("TERMINAL_DISCONNECTED")
        if reasons:
            raise ObservationStoppedError(*reasons)
        return raw

    def _account_tier(self, raw: Any) -> BrokerAccountInfo:
        raw_account = self._read_state(RequestCategory.INFO, "account_info")
        account = account_from_mt5(raw_account)
        link = BrokerTerminalInfo(connected=getattr(raw, "connected", None) is True, trade_allowed=False, build=0)
        reasons = list(check_account(account, link, self._expected))
        if int(raw_account.margin_so_mode) != ACCOUNT_STOPOUT_MODE_PERCENT:
            reasons.append("STOPOUT_MODE_NOT_PERCENT")
        if reasons:
            raise ObservationStoppedError(*reasons)
        if not self._open:  # au rattachement seulement ; le résultat déjà obtenu, aucun appel de plus
            self._progress = replace(self._progress, account_checked=True, balance_read=balance_is_valid(raw_account))
        return account

    def _commitments_tier(self) -> None:
        reasons = []
        if len(self._read_state(RequestCategory.INFO, "positions_get")):
            reasons.append("POSITION_OPEN")
        if len(self._read_state(RequestCategory.INFO, "orders_get")):
            reasons.append("ORDER_PENDING")
        if reasons:
            raise ObservationStoppedError(*reasons)

    def _history_tier(self) -> frozenset[tuple[str, int]]:
        end = int((self._clock.now() + timedelta(days=2)).timestamp())  # au-delà de tout décalage du serveur
        return frozenset(
            (name, int(row.ticket))
            for name in ("history_orders_get", "history_deals_get")
            for row in self._read_state(RequestCategory.HISTORY, name, 0, end)
        )


def _tier[R](tier: str, step: Callable[[], R]) -> R:
    """Exécute un palier ; un arrêt sans palier reçoit celui-ci (le message d'origine ne suit pas)."""
    try:
        return step()
    except ObservationStoppedError as exc:
        if exc.tier is not None:
            raise
        stopped = ObservationStoppedError(*exc.reasons, tier=tier)
    raise stopped
