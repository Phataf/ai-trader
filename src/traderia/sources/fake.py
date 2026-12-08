"""Fournisseur factice : données ``SIMULATED`` scriptées, pour les tests et le développement sans accès réel."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date

from traderia.core.contracts.sources import (
    Acquisition,
    LicenceRights,
    SourceDescriptor,
    SourceFallback,
    SourceKind,
)

from .adapter import FetchRequest, RawItem, SourceError

FAKE_RIGHTS = LicenceRights(
    automated_collection=True,
    storage=True,
    transformation=True,
    display=True,
    ai_transmission=True,
    algorithmic_use=True,
    trading_decision=True,
    evidence="fournisseur factice du projet : données SIMULATED générées localement",
    reviewed_on=date(2026, 12, 7),
)

Script = Callable[[FetchRequest], Sequence[RawItem]]


def fake_descriptor(
    source_id: str,
    kinds: Sequence[SourceKind],
    *,
    rights: LicenceRights = FAKE_RIGHTS,
    fallbacks: Sequence[tuple[SourceKind, str]] = (),
    quota_per_day: int | None = None,
    min_interval_seconds: int = 1,
    status: str = "ACTIVE",
    billing: str = "FREE",
) -> SourceDescriptor:
    return SourceDescriptor.model_validate(
        {
            "source_id": source_id,
            "name": f"Factice {source_id}",
            "kinds": tuple(kinds),
            "access": "API",
            "licence_kind": "PUBLIC",
            "billing": billing,
            "rights": rights,
            "quota_per_day": quota_per_day,
            "min_interval_seconds": min_interval_seconds,
            "fallbacks": tuple(SourceFallback(kind=k, source_id=s) for k, s in fallbacks),
            "status": status,
        }
    )


class FakeSourceAdapter:
    """Rend, à chaque appel, le lot suivant d'une liste ou le résultat d'un script ; une exception de la liste est
    levée telle quelle, pour simuler les pannes."""

    def __init__(
        self,
        descriptor: SourceDescriptor,
        responses: Sequence[Sequence[RawItem] | SourceError] | Script = (),
        *,
        acquisition: Acquisition = "SIMULATED",
    ) -> None:
        self._descriptor = descriptor
        self._acquisition: Acquisition = acquisition
        self._script: Script | None = responses if callable(responses) else None
        self._queue: list[Sequence[RawItem] | SourceError] = [] if callable(responses) else list(responses)
        self.requests: list[FetchRequest] = []

    @property
    def descriptor(self) -> SourceDescriptor:
        return self._descriptor

    @property
    def acquisition(self) -> Acquisition:
        return self._acquisition

    def fetch(self, request: FetchRequest) -> Sequence[RawItem]:
        self.requests.append(request)
        if self._script is not None:
            return self._script(request)
        if not self._queue:
            return ()
        nxt = self._queue.pop(0)
        if isinstance(nxt, SourceError):
            raise nxt
        return nxt
