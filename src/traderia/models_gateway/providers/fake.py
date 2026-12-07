"""Fournisseur factice programmable : réponses scriptées, erreurs, délais, sorties invalides, contenus piégés.

Aucun réseau. Chaque appel est compté, avec ce qui a été réellement envoyé, pour prouver dans les tests qu'une requête
n'est jamais appelée deux fois, qu'aucun secret ne part et que les contenus externes sont balisés comme données.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from traderia.core.contracts.models import ModelRegistryEntry, ModelRequest
from traderia.core.ports import SecretValue

from .base import PreparedCall, ProviderError, ProviderResult


@dataclass(frozen=True, slots=True)
class SentCall:
    model_ref: str
    request_id: str
    system: str
    contents: tuple[str, ...]
    had_key: bool


Behaviour = ProviderResult | ProviderError | Callable[[PreparedCall], ProviderResult]


class FakeProvider:
    family = "fake"

    def __init__(self, default: Behaviour | None = None) -> None:
        self._lock = threading.Lock()
        self._scripts: dict[str, deque[Behaviour]] = {}
        self._default = default or ProviderResult(text="{}", input_tokens=10, output_tokens=5, finish_reason="stop")
        self.sent: list[SentCall] = []
        self.before_reply: Callable[[], None] | None = None  # point d'arrêt des tests de concurrence

    def script(self, model_ref: str, *behaviours: Behaviour) -> None:
        with self._lock:
            self._scripts.setdefault(model_ref, deque()).extend(behaviours)

    def calls_for(self, request_id: str) -> int:
        with self._lock:
            return sum(1 for c in self.sent if c.request_id == request_id)

    def invoke(
        self, entry: ModelRegistryEntry, request: ModelRequest, call: PreparedCall, api_key: SecretValue | None
    ) -> ProviderResult:
        with self._lock:
            self.sent.append(
                SentCall(
                    model_ref=entry.model_ref,
                    request_id=str(request.request_id),
                    system=call.system,
                    contents=tuple(m.content for m in call.messages),
                    had_key=api_key is not None,
                )
            )
            queue = self._scripts.get(entry.model_ref)
            behaviour = queue.popleft() if queue else self._default
        if self.before_reply is not None:
            self.before_reply()
        if isinstance(behaviour, ProviderError):
            raise behaviour
        if isinstance(behaviour, ProviderResult):
            return behaviour
        return behaviour(call)
