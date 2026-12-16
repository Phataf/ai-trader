"""Destinations du journal des appels, des coûts et des réponses enregistrées.

Le journal technique (structlog) ne reçoit que des métadonnées et des empreintes (``ModelCallRecord``) : jamais un
prompt, une réponse ni un contenu d'abonnement. La conservation des échanges complets relève de la mémoire
décisionnelle (jalon 3.5), sous réserve des droits d'usage des sources.
"""

from __future__ import annotations

import threading
from typing import Protocol
from uuid import UUID

from traderia.core.contracts.models import ModelCallRecord, ModelResponse
from traderia.core.contracts.portfolio import CostEntry
from traderia.observability.logging import get_logger


class CallSink(Protocol):
    def record_call(self, record: ModelCallRecord) -> None: ...


class CostSink(Protocol):
    def record_cost(self, entry: CostEntry) -> None: ...


class ProviderRefSink(Protocol):
    """Identifiant de requête du fournisseur, par tentative, rangé à part du journal des appels (contrat figé). Il
    sert au rattachement de la réconciliation ; il n'est jamais journalisé avec un contenu."""

    def record_ref(self, call_id: UUID, provider_request_id: str) -> None: ...


class ResponseArchive(Protocol):
    """Réponses abouties enregistrées, relues par ``DECISION_REPLAY`` sans nouvelle génération."""

    def put(self, response: ModelResponse) -> None: ...

    def get(self, request_id: UUID) -> ModelResponse | None: ...


class InMemoryCallSink:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.records: list[ModelCallRecord] = []

    def record_call(self, record: ModelCallRecord) -> None:
        with self._lock:
            self.records.append(record)


class InMemoryCostSink:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.entries: list[CostEntry] = []

    def record_cost(self, entry: CostEntry) -> None:
        with self._lock:
            self.entries.append(entry)


class InMemoryProviderRefSink:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.refs: dict[UUID, str] = {}

    def record_ref(self, call_id: UUID, provider_request_id: str) -> None:
        with self._lock:
            self.refs.setdefault(call_id, provider_request_id)


class InMemoryResponseArchive:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._responses: dict[UUID, ModelResponse] = {}

    def put(self, response: ModelResponse) -> None:
        with self._lock:
            self._responses.setdefault(response.request_id, response)

    def get(self, request_id: UUID) -> ModelResponse | None:
        with self._lock:
            return self._responses.get(request_id)


class LoggingCallSink:
    """Journal structlog des appels : métadonnées seulement, passées ensuite par le filtre de rédaction."""

    def __init__(self, inner: CallSink | None = None) -> None:
        self._log = get_logger("traderia.models_gateway")
        self._inner = inner

    def record_call(self, record: ModelCallRecord) -> None:
        self._log.info("model_call", **record.model_dump(mode="json"))
        if self._inner is not None:
            self._inner.record_call(record)
