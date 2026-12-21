"""Dépôt d'une intention (port ``IntentPublisher``, ADR 0044, amendement 1) : la ligne de ``trade_intents`` et le
message de ``control.intents`` s'écrivent dans une seule transaction, sous le rôle du moteur (``tia_strategy``).

Le message est le contrat entier, sans enveloppe ; sa clé est ``intent_id``. Le service de contrôle prouve ensuite qu'il
est identique à la ligne (``control/issuance.py``). Ce dépôt n'accepte que ``SIMULATED``, en démo.
"""

from __future__ import annotations

from typing import Final

from sqlalchemy import Engine

from traderia.core.contracts import DataOrigin, TradeIntent, TradingMode
from traderia.core.ports import Clock

from .queues import PgQueue
from .records import ContractStore

INTENT_QUEUE: Final = "control.intents"


class IntentOriginError(ValueError):
    """Intention d'une autre provenance que ``SIMULATED``, ou hors démo : rien n'est écrit."""


class PgIntentPublisher:
    def __init__(self, engine: Engine, clock: Clock) -> None:
        self._engine = engine
        self._store = ContractStore(engine)
        self._queue = PgQueue(engine, INTENT_QUEUE, clock)

    def publish(self, intent: TradeIntent) -> None:
        if (intent.mode, intent.data_origin) != (TradingMode.DEMO, DataOrigin.SIMULATED):
            raise IntentOriginError(f"intention {intent.mode} {intent.data_origin} : DEMO et SIMULATED exigés")
        with self._engine.begin() as connection:
            self._store.put(intent, connection=connection)
            self._queue.publish(str(intent.intent_id), intent.model_dump(mode="json"), connection=connection)


__all__ = ["INTENT_QUEUE", "IntentOriginError", "PgIntentPublisher"]
