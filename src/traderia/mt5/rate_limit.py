"""Limiteur de requêtes du connecteur (ADR 0024, ``config/compliance.yaml``).

Un processus de connecteur sert un terminal et un compte (ADR 0003) : il applique les seaux ``per_terminal``,
``per_account`` et ``per_symbol`` de chaque catégorie. Les niveaux système et VPS sont respectés par construction : le
contrat ``RateLimitPolicy`` vérifie au chargement que la somme des parts par terminal tient dans le niveau supérieur.

Chaque seau combine un débit moyen avec rafale (seau à jetons) et un plafond par minute glissante. L'attente se fait
AVANT l'appel au terminal ; horloge monotone et sommeil injectés.

Redémarrages et reconnexions ne rendent aucun budget :

- les seaux à jetons démarrent VIDES (``buckets_start_empty_after_restart``) : jamais de rafale offerte ;
- une reconnexion garde le même limiteur (même processus) ;
- les plafonds par minute survivent au redémarrage du processus grâce au journal des budgets (``BudgetJournal``),
  écrit AVANT chaque appel (écriture anticipée : un appel non journalisé n'a pas lieu) et relu au démarrage. Le journal
  persistant relève du futur Broker Compliance Engine ; ce module en fixe le protocole et la restauration prudente :
  aucun crédit n'est restauré, seulement la dette (requêtes de la dernière minute), et un journal illisible fait
  supposer le pire (aucune requête pendant une minute).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Protocol

from traderia.core.contracts.compliance import RateLimitPolicy, TokenBucket
from traderia.core.contracts.enums import RequestCategory
from traderia.core.ports import BrokerDisconnectedError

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

    def wait_seconds(self, now: float) -> float:
        self._tokens = min(self._burst, self._tokens + (now - self._last) * self._rate)
        self._last = now
        while self._window and self._window[0] <= now - MINUTE_SECONDS:
            self._window.popleft()
        token_wait = 0.0 if self._tokens >= 1.0 - _EPSILON else (1.0 - self._tokens) / self._rate
        window_wait = 0.0 if len(self._window) < self._per_minute else self._window[0] + MINUTE_SECONDS - now
        return max(token_wait, window_wait)

    def take(self, now: float) -> None:
        self._tokens -= 1.0
        self._window.append(now)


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
    ) -> None:
        if (journal is None) != (wall_clock is None):
            raise ValueError("journal des budgets et horloge murale vont ensemble")
        self._monotonic = monotonic
        self._sleep = sleep
        self._journal = journal
        self._wall_clock = wall_clock
        now = monotonic()
        self._blocked_until = now
        ages: dict[str, list[float]] = {}
        if journal is not None and wall_clock is not None:
            wall = wall_clock()
            restored = restored_ages(journal.since(wall - timedelta(seconds=MINUTE_SECONDS)), wall, MINUTE_SECONDS)
            if restored is None:
                self._blocked_until = now + MINUTE_SECONDS  # journal illisible : on suppose la dernière minute pleine
            else:
                ages = restored
        self._restored = ages
        self._started = now
        self._terminal = {c: _Bucket(policy.per_terminal[c], now, ages.get(f"terminal:{c}", ())) for c in CATEGORIES}
        self._account = {c: _Bucket(policy.per_account[c], now, ages.get(f"account:{c}", ())) for c in CATEGORIES}
        self._symbol_specs = dict(policy.per_symbol)
        self._symbols: dict[tuple[RequestCategory, str], _Bucket] = {}
        self.waited_seconds = 0.0

    def _buckets(self, category: RequestCategory, symbol: str | None, now: float) -> list[tuple[str, _Bucket]]:
        buckets = [(f"terminal:{category}", self._terminal[category]), (f"account:{category}", self._account[category])]
        if symbol is not None and category in self._symbol_specs:
            key = f"symbol:{category}:{symbol}"
            if (category, symbol) not in self._symbols:
                elapsed = now - self._started  # âges restaurés, recalés sur le temps écoulé depuis le démarrage
                ages = [age + elapsed for age in self._restored.get(key, ())]
                self._symbols[(category, symbol)] = _Bucket(self._symbol_specs[category], now, ages)
            buckets.append((key, self._symbols[(category, symbol)]))
        return buckets

    def _wait(self, buckets: list[tuple[str, _Bucket]], now: float) -> float:
        wait = max(self._blocked_until - now, *(b.wait_seconds(now) for _, b in buckets))
        return 0.0 if wait <= _EPSILON else wait

    def wait_seconds(self, category: RequestCategory, symbol: str | None = None) -> float:
        """Attente nécessaire avant une requête, sans la compter (ordonnanceur)."""
        now = self._monotonic()
        return self._wait(self._buckets(category, symbol, now), now)

    def acquire(self, category: RequestCategory, symbol: str | None = None) -> float:
        """Bloque jusqu'à ce que la requête soit permise, la journalise ; rend la durée attendue, en secondes."""
        waited = 0.0
        while True:
            now = self._monotonic()
            buckets = self._buckets(category, symbol, now)
            wait = self._wait(buckets, now)
            if wait == 0.0:
                if self._journal is not None and self._wall_clock is not None:
                    self._journal.record(tuple(key for key, _ in buckets), self._wall_clock())
                for _, bucket in buckets:
                    bucket.take(now)
                self.waited_seconds += waited
                return waited
            self._sleep(wait)
            waited += wait
