"""Destinations du journal des appels, des coûts et des réponses enregistrées.

Le journal technique (structlog) ne reçoit que des métadonnées et des empreintes (``ModelCallRecord``) : jamais un
prompt, une réponse ni un contenu d'abonnement. La conservation des échanges complets relève de la mémoire
décisionnelle (jalon 3.5), sous réserve des droits d'usage des sources.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal, NoReturn, Protocol
from uuid import UUID

from traderia.core.contracts.models import ModelCallRecord, ModelResponse
from traderia.core.contracts.portfolio import CostEntry
from traderia.observability.logging import get_logger


class CallSink(Protocol):
    def record_call(self, record: ModelCallRecord) -> None: ...


class CostSink(Protocol):
    def record_cost(self, entry: CostEntry) -> None: ...


RefOutcome = Literal["RECORDED", "ALREADY", "CONFLICT"]
RefState = Literal["KNOWN", "CONFLICT", "UNKNOWN", "ABSENT"]


class ProviderRefSink(Protocol):
    """Identifiant de requête du fournisseur, par tentative, rangé à part du journal des appels (contrat figé). Il
    sert au rattachement de la réconciliation ; il n'est jamais journalisé.

    ``record_ref`` n'écrase jamais : un second identifiant différent pour le même appel est gardé à part et signalé
    (``CONFLICT``). ``mark_unknown`` dit que le fournisseur a répondu mais que la référence n'a pas pu être gardée ;
    il n'efface jamais une référence connue."""

    def record_ref(self, call_id: UUID, provider_request_id: str) -> RefOutcome: ...

    def mark_unknown(self, call_id: UUID) -> None: ...


class ProviderRefReader(Protocol):
    def lookup(self, call_id: UUID) -> tuple[RefState, str | None]: ...


def _refuse_serialization(what: str) -> NoReturn:
    raise TypeError(f"{what} ne se sérialise pas : la persistance passe par snapshot(), jamais par pickle ni JSON")


@dataclass(frozen=True, slots=True)
class ProviderRefEntry:
    """Une référence relue ou à persister. L'identifiant n'apparaît ni dans ``repr`` ni dans ``str``."""

    call_id: UUID
    state: Literal["KNOWN", "CONFLICT", "UNKNOWN"]
    provider_request_id: str | None = field(default=None, repr=False)
    conflicting: tuple[str, ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        if self.state == "UNKNOWN" and (self.provider_request_id is not None or self.conflicting):
            raise ValueError("référence inconnue porteuse d'un identifiant")
        if self.state != "UNKNOWN" and self.provider_request_id is None:
            raise ValueError("référence connue sans identifiant")
        if (self.state == "CONFLICT") != bool(self.conflicting):
            raise ValueError("référence en conflit sans identifiant contradictoire, ou l'inverse")

    def __reduce_ex__(self, protocol: object) -> NoReturn:
        _refuse_serialization("une référence de fournisseur")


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
    """Registre des références en mémoire. ``snapshot`` et ``from_entries`` font le pont avec une persistance : un
    registre relu au démarrage rend les mêmes états. Ni ``repr`` ni ``str`` ne montrent un identifiant, et le registre
    refuse ``pickle``."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._known: dict[UUID, str] = {}
        self._conflicts: dict[UUID, list[str]] = {}
        self._unknown: set[UUID] = set()

    def record_ref(self, call_id: UUID, provider_request_id: str) -> RefOutcome:
        with self._lock:
            first = self._known.get(call_id)
            if first is None:
                self._known[call_id] = provider_request_id
                self._unknown.discard(call_id)  # réconciliation tardive : la référence devient connue
                return "RECORDED"
            if first == provider_request_id:
                return "ALREADY"
            others = self._conflicts.setdefault(call_id, [])
            if provider_request_id not in others:
                others.append(provider_request_id)
            return "CONFLICT"

    def mark_unknown(self, call_id: UUID) -> None:
        with self._lock:
            if call_id not in self._known:
                self._unknown.add(call_id)

    def state(self, call_id: UUID) -> RefState:
        return self.lookup(call_id)[0]

    def lookup(self, call_id: UUID) -> tuple[RefState, str | None]:
        with self._lock:
            if call_id in self._conflicts:
                return "CONFLICT", self._known[call_id]
            if call_id in self._known:
                return "KNOWN", self._known[call_id]
            return ("UNKNOWN", None) if call_id in self._unknown else ("ABSENT", None)

    @property
    def refs(self) -> dict[UUID, str]:
        """Premier identifiant de chaque appel, pour le rapprochement ; copie."""
        with self._lock:
            return dict(self._known)

    @property
    def conflicts(self) -> dict[UUID, tuple[str, ...]]:
        with self._lock:
            return {call_id: tuple(others) for call_id, others in self._conflicts.items()}

    @property
    def unknown(self) -> frozenset[UUID]:
        with self._lock:
            return frozenset(self._unknown)

    def snapshot(self) -> tuple[ProviderRefEntry, ...]:
        with self._lock:
            known = tuple(
                ProviderRefEntry(
                    call_id,
                    "CONFLICT" if call_id in self._conflicts else "KNOWN",
                    ref,
                    tuple(self._conflicts.get(call_id, ())),
                )
                for call_id, ref in self._known.items()
            )
            return known + tuple(ProviderRefEntry(call_id, "UNKNOWN") for call_id in self._unknown)

    @classmethod
    def from_entries(cls, entries: Iterable[ProviderRefEntry]) -> InMemoryProviderRefSink:
        sink = cls()
        for entry in entries:
            if entry.call_id in sink._known or entry.call_id in sink._unknown:
                raise ValueError("référence en double pour un même appel dans l'état relu")
            if entry.provider_request_id is None:
                sink._unknown.add(entry.call_id)
                continue
            sink._known[entry.call_id] = entry.provider_request_id
            if entry.conflicting:
                sink._conflicts[entry.call_id] = list(entry.conflicting)
        return sink

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"InMemoryProviderRefSink(known={len(self._known)}, conflicts={len(self._conflicts)}, "
                f"unknown={len(self._unknown)})"
            )

    def __reduce_ex__(self, protocol: object) -> NoReturn:
        _refuse_serialization("le registre des références")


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
