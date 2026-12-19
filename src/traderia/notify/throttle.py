"""Déduplication et limite de débit des notifications (jalon 1.9), sur l'horloge injectée."""

from __future__ import annotations

import math
from collections import deque
from datetime import datetime, timedelta

from traderia.core.ports import Clock


def _positive_finite(value: float) -> bool:
    return math.isfinite(value) and value > 0


class Deduplicator:
    """Une clé enregistrée est « déjà vue » pendant ``window_seconds``. Consulter n'enregistre rien : l'appelant
    n'enregistre qu'un envoi réussi, pour qu'un échec soit retenté au message suivant."""

    def __init__(self, clock: Clock, *, window_seconds: float = 900.0) -> None:
        if not _positive_finite(window_seconds):
            raise ValueError("déduplication : fenêtre strictement positive et finie")
        self._clock = clock
        self._window = timedelta(seconds=window_seconds)
        self._last: dict[str, datetime] = {}

    def seen(self, key: str) -> bool:
        last = self._last.get(key)
        return last is not None and self._clock.now() - last < self._window

    def record(self, key: str) -> None:
        now = self._clock.now()
        self._last = {k: t for k, t in self._last.items() if now - t < self._window}
        self._last[key] = now


class RateLimiter:
    """Au plus ``max_messages`` admissions par fenêtre glissante de ``per_seconds``."""

    def __init__(self, clock: Clock, *, max_messages: int = 10, per_seconds: float = 60.0) -> None:
        if max_messages < 1 or not _positive_finite(per_seconds):
            raise ValueError("limite de débit : nombre et durée strictement positifs")
        self._clock = clock
        self._max = max_messages
        self._window = timedelta(seconds=per_seconds)
        self._admitted: deque[datetime] = deque()

    def admit(self) -> bool:
        now = self._clock.now()
        while self._admitted and now - self._admitted[0] >= self._window:
            self._admitted.popleft()
        if len(self._admitted) >= self._max:
            return False
        self._admitted.append(now)
        return True
