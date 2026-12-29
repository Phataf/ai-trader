"""Doublures communes aux essais des intentions d'un compte XM : la file qui se regarde, et les faits lus d'avance."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from datetime import timedelta
from typing import NoReturn

import pytest

from tests.fake_broker_support import fx_symbol
from tests.unit.test_runtime_entry_sending import Queue
from traderia.control_service.ports import BrokerFacts
from traderia.control_service.xm_entry_wait import Prepared
from traderia.core.ports import BrokerSymbolInfo, Clock
from traderia.runtime.broker import SymbolReading
from traderia.runtime.xm_interruptions import Interruptions
from traderia.storage.db.queues import Message, Waiting


def raising(error: Exception) -> Callable[..., NoReturn]:
    """La même panne, quels que soient les arguments."""

    def call(*_args: object, **_filters: object) -> NoReturn:
        raise error

    return call


class LookedQueue:
    """``first`` et ``claim_this`` de ``PgQueue``, avec les mêmes règles, sur la file en mémoire des autres essais."""

    def __init__(self, queue: Queue) -> None:
        self._queue = queue
        self.look_error: Exception | None = None

    def first(self) -> Waiting | None:
        if self.look_error is not None:
            raise self.look_error
        if not self._queue.ready:
            return None
        head = self._queue.ready[0]
        return Waiting(message_id=head.message_id, dedup_key=head.dedup_key, body=head.body)

    def claim_this(self, worker: str, message_id: int) -> Message | None:
        del worker
        queue = self._queue
        if queue.claim_error is not None:
            raise queue.claim_error
        found = next((one for one in queue.ready if one.message_id == message_id), None)
        if found is not None:
            queue.ready.remove(found)
            queue.claimed.append(found)
        return found

    def ack(self, message: Message) -> None:
        self._queue.ack(message)

    def fail(self, message: Message, error: str, *, retry_after: timedelta | None = None) -> bool:
        return self._queue.fail(message, error, retry_after=retry_after)


class ReadAhead:
    """``XmFacts`` vu de la file des intentions. ``error`` : ce que lève la lecture du symbole ; comme le vrai, elle est
    notée, puis vaut un fait manquant."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self.watch: Interruptions | None = None
        self.answer = Prepared.READY
        self.error: Exception | None = None
        self.info: BrokerSymbolInfo = fx_symbol().info
        self.prepared: list[str] = []
        self.dropped = 0
        self._kept: dict[str, SymbolReading] = {}

    def prepare(self, symbol: str) -> Prepared:
        self.prepared.append(symbol)
        self._kept.clear()
        if self.error is not None:
            read = raising(self.error)
            with suppress(type(self.error)):
                (read if self.watch is None else self.watch.noted(read))()
        elif self.answer is Prepared.READY:
            self._kept[symbol] = SymbolReading(at=self._clock.now(), spec=self.info, tick=None, margins=None)
        return self.answer

    def kept(self, symbol: str) -> SymbolReading | None:
        return self._kept.get(symbol)

    def drop(self) -> None:
        self.dropped += 1

    def broker_facts(self, account_ref: str, symbol: str | None, others: frozenset[str]) -> BrokerFacts:
        pytest.fail("le juge de ces essais ne lit pas ses faits ici")


__all__ = ["LookedQueue", "ReadAhead", "raising"]
