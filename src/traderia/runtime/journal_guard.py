"""La file des intentions, retenue tant que le journal de la session ne s'écrit pas.

``claim`` est la seule porte des entrées : fermée, aucune intention n'est prise, et le passage est dégradé, donc le
battement l'est aussi et l'écran le montre. Les sorties, les stops et la lecture des positions ne passent pas par ici.

Limite : une intention prise juste avant la panne va au bout, puis se règle normalement.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

from traderia.storage.db.queues import Message, QueueError

from .entry_sending import IntentQueue


class JournalUnwrittenError(QueueError):
    """Le journal de la session ne s'écrit pas : aucune entrée ne se prend. Ne porte qu'un code."""


class GuardedIntents:
    def __init__(self, queue: IntentQueue, held: Callable[[], str | None]) -> None:
        self._queue = queue
        self._held = held

    def claim(self, worker: str, *, limit: int = 1) -> list[Message]:
        code = self._held()
        if code is not None:
            raise JournalUnwrittenError(code)
        return self._queue.claim(worker, limit=limit)

    def ack(self, message: Message) -> None:
        self._queue.ack(message)

    def fail(self, message: Message, error: str, *, retry_after: timedelta | None = None) -> bool:
        return self._queue.fail(message, error, retry_after=retry_after)


__all__ = ["GuardedIntents", "JournalUnwrittenError"]
