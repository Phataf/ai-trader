"""Limiteur de requêtes du connecteur (ADR 0024, ``config/compliance.yaml``).

Un processus de connecteur sert un terminal et un compte (ADR 0003) : il applique les seaux ``per_terminal``,
``per_account`` et ``per_symbol`` de chaque catégorie. Le contrat ``RateLimitPolicy`` vérifie au chargement que la
somme des parts par terminal tient dans le niveau supérieur.

Ces parts statiques ne suffisent pas seules : un terminal de trop, ou deux processus pour le même terminal ou le même
compte, multiplieraient les compteurs locaux. Le budget partagé (``SharedBudget``) ferme cette porte : avant chaque
appel, une réservation ATOMIQUE, commune à tous les connecteurs du VPS, vérifie les plafonds par minute du système, du
VPS, du terminal et du compte (clés qualifiées par ``BudgetScope``). Refus = attente ; budget partagé indisponible =
aucun appel (``BudgetJournalError``). Les compteurs locaux ne peuvent donc pas dépasser les limites globales.

Le limiteur est sûr entre fils (verrou) : vérification et consommation forment une seule opération.

Chaque seau combine un débit moyen avec rafale (seau à jetons) et un plafond par minute glissante. L'attente se fait
AVANT l'appel au terminal ; horloge monotone et sommeil injectés.

Redémarrages et reconnexions ne rendent aucun budget :

- les seaux à jetons démarrent VIDES (``buckets_start_empty_after_restart``) : jamais de rafale offerte ;
- une reconnexion garde le même limiteur (même processus) ;
- les plafonds par minute survivent au redémarrage du processus grâce au journal des budgets (``BudgetJournal``),
  écrit AVANT chaque appel (écriture anticipée : un appel non journalisé n'a pas lieu) et relu au démarrage. Le journal
  persistant relève du futur Broker Compliance Engine ; ce module en fixe le protocole et la restauration prudente :
  aucun crédit n'est restauré, seulement la dette (requêtes de la dernière minute), et un journal illisible fait
  supposer le pire (aucune requête ordinaire pendant une minute). D4-bis (V25) : le limiteur ne reprend qu'après cette
  minute ET une nouvelle lecture réussie du journal ; chaque lecture en échec ouvre une nouvelle minute de blocage.
  Pendant le blocage, une sortie (``for_exit``) passe dans la seule réserve des sorties de sa catégorie (TRADE : 6 par
  minute ; INFO : 81) ; une catégorie sans réserve (ORDER_CHECK, PRICE_POLL, HISTORY) reste bloquée, sorties
  comprises. Ce qu'une sortie prend pendant le blocage est journalisé, et compté à la relecture.

Part du connecteur et réserve des sorties (amendement de l'ADR 0024, D4 accordée le 15/12 ; D4 (i), V25) :

- le connecteur tient sa part fixe par compte (``sender_shares``, seau ``account:<cat>:connector``), SORTIES
  COMPRISES : 9 requêtes de trading par minute, le reste du compte étant la part du gardien. Aucune exception au débit
  n'est illimitée (N11) ;
- dans cette part, les requêtes ordinaires s'arrêtent avant le plafond, par rafale et par minute (seau
  ``account:<cat>:ordinary``, part du connecteur moins ``exit_reserves``) : 3 requêtes de trading et 118 lectures par
  minute ; les sorties gardent accès à toute la part du connecteur. La réserve ne peut que retenir davantage : elle
  s'ajoute aux plafonds et n'en relève aucun. Sans réserve donnée, c'est celle de la politique ;
- une requête est ordinaire si l'appelant ne dit rien. Seul ``is_exit_request`` dit qu'une demande de trading est une
  sortie : un REMOVE, ou un DEAL qui ferme ou réduit la position désignée.

Lectures d'une sortie (D4 : « fermeture, réduction, annulation d'un ordre en attente et arrêt d'urgence, avec leurs
lectures ») : seule une commande de gestion signée qui déclare une sortie (``declares_exit`` : CLOSE, PARTIAL_CLOSE,
CANCEL_PENDING) ouvre la réserve à ses propres lectures, dans le bloc ``Mt5Broker.exit_reads`` : vérification du compte,
positions, ordres, caractéristiques du symbole, réconciliation de cette commande. La signature est vérifiée localement,
sans requête, avant l'ouverture du bloc. Avant la signature, une sortie que le carnet du contrôle tient pour due l'ouvre
aussi (``Mt5Broker.due_exit_reads``, amendement 2). Aucune méthode de lecture n'accepte de drapeau de sortie. L'envoi
reste jugé par ``is_exit_request`` sur la position relue : une commande qui déclare une sortie sans en être une
(position disparue, retournée) a pris ses lectures dans la réserve, et son envoi est ordinaire ou refusé à la
préparation.

Limites connues (D4 (i)) : un stop resserré (SLTP) prend la part ordinaire ; il garde la priorité d'une réduction du
risque dans l'ordonnanceur. Texte de D4 : « Resserrer un stop : Ordinaire (proposé) », car un stop suiveur viderait la
réserve (``docs/reports/2026-12-14-projet-amendement-adr-0024.md``). Une réconciliation générale, sans commande de
sortie, reste ordinaire. Pendant le blocage D4-bis, le comportement est celui décrit plus haut, inchangé : une sortie
passe dans la seule réserve de sa catégorie, et une catégorie sans réserve (ORDER_CHECK, PRICE_POLL, HISTORY) reste
bloquée, sorties comprises ; le dernier prix (PRICE_POLL) qu'une fermeture relit attend donc la fin du blocage.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Protocol

from traderia.core.contracts.compliance import RateLimitPolicy, TokenBucket
from traderia.core.contracts.enums import ManagementAction, RequestCategory
from traderia.core.contracts.orders import ManagementCommand, OrderCommand
from traderia.core.ports import BrokerDisconnectedError, BrokerPosition, BrokerRequest, TradeAction

MINUTE_SECONDS: Final = 60.0
CATEGORIES: Final = tuple(RequestCategory)
_EPSILON: Final = 1e-9  # arrondis des flottants après une attente exacte


class BudgetJournalError(BrokerDisconnectedError):
    """Journal des budgets inaccessible : l'appel n'a PAS eu lieu (absence de transmission certaine)."""


@dataclass(frozen=True, slots=True)
class BudgetEntry:
    key: str  # "terminal:TRADE", "account:TRADE", "symbol:PRICE_POLL:<symbole>", "session:connect"
    at_utc: datetime


class BudgetJournal(Protocol):
    """Journal à écriture anticipée des requêtes et des tentatives de connexion d'un terminal et d'un compte."""

    def record(self, keys: tuple[str, ...], at_utc: datetime) -> None:
        """Consigne l'appel à venir ; lève ``BudgetJournalError`` si l'écriture échoue (l'appel n'a alors pas lieu)."""
        ...

    def since(self, start_utc: datetime) -> Sequence[BudgetEntry] | None:
        """Entrées postérieures à ``start_utc`` ; ``None`` si le journal est illisible ou incomplet."""
        ...


class MemoryBudgetJournal:
    """Journal en mémoire (tests, simulateur) ; la version persistante relève du Broker Compliance Engine."""

    def __init__(self) -> None:
        self.entries: list[BudgetEntry] = []
        self.broken = False

    def record(self, keys: tuple[str, ...], at_utc: datetime) -> None:
        if self.broken:
            raise BudgetJournalError("journal des budgets indisponible : appel non effectué")
        self.entries.extend(BudgetEntry(key, at_utc) for key in keys)

    def since(self, start_utc: datetime) -> Sequence[BudgetEntry] | None:
        if self.broken:
            return None
        return [e for e in self.entries if e.at_utc > start_utc]


@dataclass(frozen=True, slots=True)
class ExitReserve:
    """Part d'une catégorie que seules les sorties peuvent prendre ; sans valeur par défaut."""

    burst: int
    per_minute: int

    def __post_init__(self) -> None:
        if self.burst < 0 or self.per_minute < 1:
            raise ValueError("réserve des sorties : rafale négative ou part par minute nulle")


EXIT_ACTIONS: Final = frozenset(
    {ManagementAction.CLOSE, ManagementAction.PARTIAL_CLOSE, ManagementAction.CANCEL_PENDING}
)


def declares_exit(command: OrderCommand | ManagementCommand) -> bool:
    """Vrai si la commande déclare une sortie (D4) : une fermeture, une réduction ou une annulation. Condition
    nécessaire de ``is_exit_request``, lisible avant toute lecture : elle ouvre la réserve aux lectures de la sortie.
    Une entrée et un stop resserré ne déclarent jamais de sortie. Ne vérifie pas la signature."""
    return isinstance(command, ManagementCommand) and command.action in EXIT_ACTIONS


def is_exit_request(request: BrokerRequest, position: BrokerPosition | None) -> bool:
    """Vrai si la demande a droit à la réserve des sorties (D4) : un REMOVE (annulation d'un ordre en attente), ou un
    DEAL qui ferme ou réduit la position désignée, ``position`` étant celle que le contrôle a relue : même ticket, même
    symbole, sens opposé, volume au plus celui de la position. Tout le reste est ordinaire, y compris une ouverture, un
    DEAL du même sens, un volume qui retournerait la position, un stop resserré, et tout cas que le contrôle ne peut
    établir (position inconnue)."""
    if request.action is TradeAction.REMOVE:
        return True
    if request.action is not TradeAction.DEAL or request.position_ticket is None or position is None:
        return False
    if request.order_type is None or request.volume is None:
        return False
    return (
        position.ticket == request.position_ticket
        and position.symbol == request.symbol
        and request.order_type.side is not position.side
        and request.volume <= position.volume
    )


@dataclass(frozen=True, slots=True)
class BudgetScope:
    """Qualification des clés partagées : un VPS, un terminal, un compte (références, jamais un numéro de compte)."""

    vps_ref: str
    terminal_ref: str
    account_ref: str

    def shared_ceilings(self, policy: RateLimitPolicy, category: RequestCategory) -> dict[str, int]:
        return {
            f"system:{category}": policy.system[category].per_minute,
            f"vps:{self.vps_ref}:{category}": policy.per_vps[category].per_minute,
            f"terminal:{self.terminal_ref}:{category}": policy.per_terminal[category].per_minute,
            f"account:{self.account_ref}:{category}": policy.per_account[category].per_minute,
        }


class SharedBudget(Protocol):
    """Budget commun à tous les connecteurs (table PostgreSQL de la migration 0004, proposée à la coordination)."""

    def reserve(self, ceilings: Mapping[str, int], at_utc: datetime) -> float:
        """Réserve une requête sous chaque clé si AUCUN plafond par minute n'est atteint, en une seule opération
        atomique, et rend 0 ; sinon ne réserve rien et rend l'attente (secondes). Lève ``BudgetJournalError`` si le
        budget est inaccessible : l'appel n'a alors pas lieu."""
        ...


class MemorySharedBudget:
    """Budget partagé en mémoire, sûr entre fils (tests ; plusieurs limiteurs simulent plusieurs connecteurs)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, deque[datetime]] = {}
        self.broken = False

    def reserve(self, ceilings: Mapping[str, int], at_utc: datetime) -> float:
        with self._lock:
            if self.broken:
                raise BudgetJournalError("budget partagé indisponible : appel non effectué")
            wait = 0.0
            for key, ceiling in ceilings.items():
                window = self._entries.setdefault(key, deque())
                while window and (at_utc - window[0]).total_seconds() >= MINUTE_SECONDS:
                    window.popleft()
                if len(window) >= ceiling:  # horloge reculée : une entrée « future » compte encore (prudence)
                    wait = max(wait, MINUTE_SECONDS - max(0.0, (at_utc - window[0]).total_seconds()))
            if wait > 0.0:
                return wait
            for key in ceilings:
                self._entries[key].append(at_utc)
            return 0.0

    def count(self, key: str) -> int:
        with self._lock:
            return len(self._entries.get(key, ()))


def restored_ages(
    entries: Sequence[BudgetEntry] | None, now_utc: datetime, horizon_seconds: float
) -> dict[str, list[float]] | None:
    """Âges (secondes, ≥ 0) des entrées encore dans l'horizon, par clé. Une heure future (horloge murale reculée) est
    traitée comme « à l'instant » : prudence."""
    if entries is None:
        return None
    ages: dict[str, list[float]] = {}
    for entry in entries:
        age = max(0.0, (now_utc - entry.at_utc).total_seconds())
        if age < horizon_seconds:
            ages.setdefault(entry.key, []).append(age)
    return ages


class _Bucket:
    def __init__(self, spec: TokenBucket, now: float, ages: Sequence[float] = ()) -> None:
        self._rate = float(spec.per_second)
        self._burst = float(spec.burst)
        self._per_minute = spec.per_minute
        self._tokens = 0.0
        self._last = now
        self._window: deque[float] = deque(sorted(now - age for age in ages))

    def wait_seconds(self, now: float, spare: int = 0) -> float:
        """Attente avant une requête qui laisserait ``spare`` jetons dans le seau."""
        needed = 1.0 + spare
        self._tokens = min(self._burst, self._tokens + (now - self._last) * self._rate)
        self._last = now
        while self._window and self._window[0] <= now - MINUTE_SECONDS:
            self._window.popleft()
        token_wait = 0.0 if self._tokens >= needed - _EPSILON else (needed - self._tokens) / self._rate
        window_wait = 0.0 if len(self._window) < self._per_minute else self._window[0] + MINUTE_SECONDS - now
        return max(token_wait, window_wait)

    def least_seconds(self, now: float, requests: int) -> float:
        """Le temps que ``requests`` demandes de suite prennent au moins : le débit seul, sans les plafonds."""
        tokens = min(self._burst, self._tokens + (now - self._last) * self._rate)
        return max(0.0, (requests - tokens) / self._rate)

    def places(self, now: float) -> int:
        """Demandes encore permises dans la minute glissante."""
        return self._per_minute - sum(at > now - MINUTE_SECONDS for at in self._window)

    def take(self, now: float) -> None:
        self._tokens -= 1.0
        self._window.append(now)

    def restore(self, now: float, ages: Sequence[float]) -> None:
        """Fenêtre de la minute remplacée par celle du journal relu (qui contient aussi ce que ce limiteur a pris) ;
        les jetons ne changent pas : aucun crédit n'est rendu."""
        self._window = deque(sorted(now - age for age in ages))


def _connector_share(policy: RateLimitPolicy, category: RequestCategory) -> TokenBucket:
    """Part du connecteur, sorties comprises : même débit que le compte, plafond par minute de ``sender_shares``."""
    return policy.per_account[category].model_copy(update={"per_minute": policy.connector_per_minute(category)})


def _ordinary_share(policy: RateLimitPolicy, category: RequestCategory, reserve: ExitReserve) -> TokenBucket:
    """Ce qui reste aux requêtes ordinaires : même débit, mais un plafond par minute abaissé de la réserve, pris sur la
    plus petite des limites du terminal, du compte et de la part du connecteur."""
    levels = (policy.per_terminal[category], policy.per_account[category])
    ceiling = min(*(level.per_minute for level in levels), policy.connector_per_minute(category))
    per_minute = ceiling - reserve.per_minute
    if per_minute < 1 or any(reserve.burst >= level.burst for level in levels):
        raise ValueError("réserve des sorties : rien ne resterait aux requêtes ordinaires")
    return policy.per_account[category].model_copy(update={"per_minute": per_minute})


class RateLimiter:
    """``acquire`` attend que toutes les limites applicables autorisent la requête, la journalise, puis la compte."""

    def __init__(
        self,
        policy: RateLimitPolicy,
        *,
        monotonic: Callable[[], float],
        sleep: Callable[[float], None],
        journal: BudgetJournal | None = None,
        wall_clock: Callable[[], datetime] | None = None,
        shared: SharedBudget | None = None,
        scope: BudgetScope | None = None,
        exit_reserves: Mapping[RequestCategory, ExitReserve] | None = None,
    ) -> None:
        if (shared is None) != (scope is None) or (shared is not None and wall_clock is None):
            raise ValueError("budget partagé, portée et horloge murale vont ensemble")
        if (journal is None and shared is None) != (wall_clock is None):
            raise ValueError("journal des budgets et horloge murale vont ensemble")
        self._policy = policy
        self._shared = shared
        self._scope = scope
        self._lock = threading.Lock()
        self._monotonic = monotonic
        self._sleep = sleep
        self._journal = journal
        self._wall_clock = wall_clock
        now = monotonic()
        self._blocked_until = now
        self._unread = False  # D4-bis : journal illisible au démarrage, pas encore relu
        ages: dict[str, list[float]] = {}
        if journal is not None and wall_clock is not None:
            restored = self._read_journal(journal, wall_clock)
            if restored is None:
                self._blocked_until = now + MINUTE_SECONDS  # journal illisible : on suppose la dernière minute pleine
                self._unread = True
            else:
                ages = restored
        self._restored = ages
        self._started = now
        self._terminal = {c: _Bucket(policy.per_terminal[c], now, ages.get(f"terminal:{c}", ())) for c in CATEGORIES}
        self._account = {c: _Bucket(policy.per_account[c], now, ages.get(f"account:{c}", ())) for c in CATEGORIES}
        self._connector_specs = {c: _connector_share(policy, c) for c in policy.sender_shares}
        self._connector = {
            c: _Bucket(spec, now, ages.get(f"account:{c}:connector", ())) for c, spec in self._connector_specs.items()
        }
        if exit_reserves is None:
            exit_reserves = {
                c: ExitReserve(burst=r.burst, per_minute=r.per_minute) for c, r in policy.exit_reserves.items()
            }
        self._reserves = dict(exit_reserves)
        self._ordinary_specs = {c: _ordinary_share(policy, c, reserve) for c, reserve in self._reserves.items()}
        self._ordinary = {
            c: _Bucket(spec, now, ages.get(f"account:{c}:ordinary", ())) for c, spec in self._ordinary_specs.items()
        }
        self._symbol_specs = dict(policy.per_symbol)
        self._symbols: dict[tuple[RequestCategory, str], _Bucket] = {}
        # Pendant le blocage d'un journal illisible, les sorties ne prennent que la réserve (D4-bis) : même débit que
        # la part du connecteur, plafond par minute de la réserve. Seau local, jamais journalisé sous une clé propre.
        self._blocked_exits = {
            c: _Bucket(self._connector_specs[c].model_copy(update={"per_minute": r.per_minute}), now)
            for c, r in self._reserves.items()
            if c in self._connector_specs and r.per_minute > 0
        }
        self.waited_seconds = 0.0

    @staticmethod
    def _read_journal(journal: BudgetJournal, wall_clock: Callable[[], datetime]) -> dict[str, list[float]] | None:
        wall = wall_clock()
        return restored_ages(journal.since(wall - timedelta(seconds=MINUTE_SECONDS)), wall, MINUTE_SECONDS)

    def _refresh(self, now: float) -> None:
        """D4-bis : après la période de blocage, une nouvelle lecture du journal ; en échec, une nouvelle période
        complète ; réussie, la dette de la dernière minute remplace les fenêtres et le blocage cesse."""
        if not self._unread or now < self._blocked_until:
            return
        if self._journal is None or self._wall_clock is None:  # pragma: no cover - exclu par le constructeur
            return
        ages = self._read_journal(self._journal, self._wall_clock)
        if ages is None:
            self._blocked_until = now + MINUTE_SECONDS
            return
        self._unread = False
        self._restored, self._started = ages, now
        for category in CATEGORIES:
            self._terminal[category].restore(now, ages.get(f"terminal:{category}", ()))
            self._account[category].restore(now, ages.get(f"account:{category}", ()))
        for category, bucket in self._connector.items():
            bucket.restore(now, ages.get(f"account:{category}:connector", ()))
        for category, bucket in self._ordinary.items():
            bucket.restore(now, ages.get(f"account:{category}:ordinary", ()))
        for (category, symbol), bucket in self._symbols.items():
            bucket.restore(now, ages.get(f"symbol:{category}:{symbol}", ()))

    def _exit_during_block(self, category: RequestCategory, *, for_exit: bool) -> _Bucket | None:
        """Seau de la réserve si une sortie demande à passer pendant le blocage d'un journal illisible."""
        if not (for_exit and self._unread):
            return None
        return self._blocked_exits.get(category)

    def _buckets(
        self, category: RequestCategory, symbol: str | None, now: float, *, for_exit: bool
    ) -> list[tuple[str, _Bucket]]:
        buckets = [(f"terminal:{category}", self._terminal[category]), (f"account:{category}", self._account[category])]
        if symbol is not None and category in self._symbol_specs:
            key = f"symbol:{category}:{symbol}"
            if (category, symbol) not in self._symbols:
                elapsed = now - self._started  # âges restaurés, recalés sur le temps écoulé depuis le démarrage
                ages = [age + elapsed for age in self._restored.get(key, ())]
                self._symbols[(category, symbol)] = _Bucket(self._symbol_specs[category], now, ages)
            buckets.append((key, self._symbols[(category, symbol)]))
        if category in self._connector:
            buckets.append((f"account:{category}:connector", self._connector[category]))
        if not for_exit and category in self._ordinary:
            buckets.append((f"account:{category}:ordinary", self._ordinary[category]))
        return buckets

    def _wait(
        self, category: RequestCategory, buckets: list[tuple[str, _Bucket]], now: float, *, for_exit: bool
    ) -> float:
        reserve = None if for_exit else self._reserves.get(category)
        during_block = self._exit_during_block(category, for_exit=for_exit)
        blocked = 0.0 if during_block is not None else self._blocked_until - now
        extra = () if during_block is None else (during_block.wait_seconds(now),)
        wait = max(blocked, *extra, *(b.wait_seconds(now) for _, b in buckets))
        if reserve is not None:
            for bucket in (self._terminal[category], self._account[category]):
                wait = max(wait, bucket.wait_seconds(now, reserve.burst))
        return 0.0 if wait <= _EPSILON else wait

    def wait_seconds(self, category: RequestCategory, symbol: str | None = None, *, for_exit: bool = False) -> float:
        """Attente nécessaire avant une requête, sans la compter (ordonnanceur ; le budget partagé n'est consulté qu'à
        la réservation)."""
        with self._lock:
            now = self._monotonic()
            self._refresh(now)
            return self._wait(category, self._buckets(category, symbol, now, for_exit=for_exit), now, for_exit=for_exit)

    @property
    def journal_unread(self) -> bool:
        """D4-bis : blocage en cours, le journal des budgets n'a pas pu se relire."""
        with self._lock:
            self._refresh(self._monotonic())
            return self._unread

    def minute_places(self, category: RequestCategory, *, for_exit: bool = False) -> int:
        """Demandes de cette catégorie encore permises par les plafonds par minute, sans rien compter ni attendre. Le
        débit et le budget partagé n'y sont pas."""
        with self._lock:
            now = self._monotonic()
            self._refresh(now)
            return min(bucket.places(now) for _, bucket in self._buckets(category, None, now, for_exit=for_exit))

    def least_seconds(self, category: RequestCategory, requests: int, *, for_exit: bool = False) -> float:
        """Le temps que ``requests`` demandes de suite prendront **au moins**, sans rien compter ni attendre : le débit
        seul. Les plafonds par minute, le budget partagé et le blocage ne peuvent que l'allonger."""
        with self._lock:
            now = self._monotonic()
            self._refresh(now)
            buckets = self._buckets(category, None, now, for_exit=for_exit)
            return max(bucket.least_seconds(now, requests) for _, bucket in buckets)

    def _shared_ceilings(self, scope: BudgetScope, category: RequestCategory, *, for_exit: bool) -> dict[str, int]:
        ceilings = scope.shared_ceilings(self._policy, category)
        if category in self._connector_specs:
            ceilings[f"account:{scope.account_ref}:{category}:connector"] = self._connector_specs[category].per_minute
        if not for_exit and category in self._ordinary_specs:
            ceilings[f"account:{scope.account_ref}:{category}:ordinary"] = self._ordinary_specs[category].per_minute
        return ceilings

    def _take(self, category: RequestCategory, symbol: str | None, *, for_exit: bool) -> float:
        """Sous verrou : vérifie, réserve (partagé puis journal), consomme ; rend l'attente si refus (rien de pris)."""
        now = self._monotonic()
        self._refresh(now)
        buckets = self._buckets(category, symbol, now, for_exit=for_exit)
        wait = self._wait(category, buckets, now, for_exit=for_exit)
        if wait > 0.0:
            return wait
        during_block = self._exit_during_block(category, for_exit=for_exit)
        if self._wall_clock is not None:
            wall = self._wall_clock()
            if self._shared is not None and self._scope is not None:
                ceilings = self._shared_ceilings(self._scope, category, for_exit=for_exit)
                shared_wait = self._shared.reserve(ceilings, wall)
                if shared_wait > 0.0:
                    return shared_wait
            if self._journal is not None:
                self._journal.record(tuple(key for key, _ in buckets), wall)
        for _, bucket in buckets:
            bucket.take(now)
        if during_block is not None:
            during_block.take(now)
        return 0.0

    def acquire(self, category: RequestCategory, symbol: str | None = None, *, for_exit: bool = False) -> float:
        """Bloque jusqu'à ce que la requête soit permise, la journalise ; rend la durée attendue, en secondes.
        ``for_exit`` ouvre la réserve des sorties : réservé aux requêtes sans lesquelles une sortie ne partirait pas."""
        waited = 0.0
        while True:
            with self._lock:
                wait = self._take(category, symbol, for_exit=for_exit)
                if wait == 0.0:
                    self.waited_seconds += waited
                    return waited
            self._sleep(wait)  # hors du verrou : les autres fils avancent
            waited += wait
