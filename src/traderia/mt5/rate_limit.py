"""Limiteur de requêtes du connecteur (ADR 0024, ``config/compliance.yaml``).

Un processus de connecteur sert un terminal et un compte (ADR 0003) : il applique les seaux ``per_terminal``,
``per_account`` et ``per_symbol`` de chaque catégorie. Les niveaux système et VPS sont respectés par construction : le
contrat ``RateLimitPolicy`` vérifie au chargement que la somme des parts par terminal tient dans le niveau supérieur.

Chaque seau combine un débit moyen avec rafale (seau à jetons) et un plafond par minute glissante. Les seaux démarrent
VIDES (``buckets_start_empty_after_restart``) : un redémarrage ne donne jamais droit à une rafale. L'attente se fait
AVANT l'appel au terminal ; horloge monotone et sommeil injectés.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable

from traderia.core.contracts.compliance import RateLimitPolicy, TokenBucket
from traderia.core.contracts.enums import RequestCategory

MINUTE_SECONDS = 60.0
_EPSILON = 1e-9  # arrondis des flottants après une attente exacte


class _Bucket:
    def __init__(self, spec: TokenBucket, now: float) -> None:
        self._rate = float(spec.per_second)
        self._burst = float(spec.burst)
        self._per_minute = spec.per_minute
        self._tokens = 0.0
        self._last = now
        self._window: deque[float] = deque()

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
    """``acquire`` attend que toutes les limites applicables autorisent la requête, puis la compte."""

    def __init__(
        self,
        policy: RateLimitPolicy,
        *,
        monotonic: Callable[[], float],
        sleep: Callable[[float], None],
    ) -> None:
        self._policy = policy
        self._monotonic = monotonic
        self._sleep = sleep
        now = monotonic()
        self._terminal = {c: _Bucket(policy.per_terminal[c], now) for c in RequestCategory}
        self._account = {c: _Bucket(policy.per_account[c], now) for c in RequestCategory}
        self._symbol_specs = dict(policy.per_symbol)
        self._symbols: dict[tuple[RequestCategory, str], _Bucket] = {}
        self.waited_seconds = 0.0

    def _buckets(self, category: RequestCategory, symbol: str | None, now: float) -> list[_Bucket]:
        buckets = [self._terminal[category], self._account[category]]
        if symbol is not None and category in self._symbol_specs:
            key = (category, symbol)
            if key not in self._symbols:
                self._symbols[key] = _Bucket(self._symbol_specs[category], now)
            buckets.append(self._symbols[key])
        return buckets

    def acquire(self, category: RequestCategory, symbol: str | None = None) -> float:
        """Bloque jusqu'à ce que la requête soit permise ; rend la durée attendue, en secondes."""
        waited = 0.0
        while True:
            now = self._monotonic()
            buckets = self._buckets(category, symbol, now)
            wait = max(b.wait_seconds(now) for b in buckets)
            if wait <= _EPSILON:
                for bucket in buckets:
                    bucket.take(now)
                self.waited_seconds += waited
                return waited
            self._sleep(wait)
            waited += wait
