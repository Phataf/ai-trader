"""Port des adaptateurs de sources et erreurs typées.

Un adaptateur appelle une seule interface officielle, dans ses limites, et rend des contenus bruts. Il ne décide de
rien : droits, quotas, budgets, secours, révisions et quarantaine relèvent du gestionnaire. Il reçoit l'instant
interrogé (``requested_at``) et ne lit jamais l'horloge lui-même.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Final, Protocol

from traderia.core.contracts.sources import Acquisition, AvailabilityBasis, SourceDescriptor, SourceKind


class SourceError(Exception):
    """Échec d'une source ; le motif ne contient jamais de secret ni de contenu reçu."""


class SourceUnavailableError(SourceError):
    """Source injoignable, limitée (429) ou en panne : on passe au secours."""


class SourceRejectedError(SourceError):
    """Requête refusée par la source (droits, paramètres, clé absente) : secours, sans nouvelle tentative."""


class SourceMalformedError(SourceError):
    """Réponse illisible ou hors schéma : rien n'est stocké."""


EXTERNAL_REF_MAX_CHARS: Final = 300  # égal à core.contracts.sources.SourceItem.external_ref (test)


def safe_external_ref(ref: str) -> str:
    """Référence stable et citable : la base la cite dans une violation d'unicité. Une adresse avec paramètres,
    fragment ou identifiants peut porter un jeton, et une référence trop longue, une fois tronquée, confondrait deux
    contenus : elles deviennent leur empreinte. Un adaptateur ne met jamais un jeton dans une référence."""
    if len(ref) > EXTERNAL_REF_MAX_CHARS or any(mark in ref for mark in "?#@"):
        return "sha256:" + hashlib.sha256(ref.encode()).hexdigest()
    return ref


@dataclass(frozen=True, slots=True)
class FetchRequest:
    kind: SourceKind
    requested_at: datetime  # instant interrogé, enregistré tel quel
    since: datetime | None = None


@dataclass(frozen=True, slots=True)
class RawItem:
    """Contenu brut rendu par un adaptateur, avant quarantaine. Pour un historique téléchargé, ``claimed_available_at``
    et ``basis`` disent sur quoi repose la date de disponibilité (millésime officiel ou affirmation de la source)."""

    body: str
    title: str | None = None
    external_ref: str | None = None
    url: str | None = None
    published_at: datetime | None = None
    symbols: tuple[str, ...] = ()
    language: str = "en"
    vintage: date | None = None
    claimed_available_at: datetime | None = None
    basis: AvailabilityBasis | None = None


class SourceAdapter(Protocol):
    @property
    def descriptor(self) -> SourceDescriptor: ...

    @property
    def acquisition(self) -> Acquisition: ...

    def fetch(self, request: FetchRequest) -> Sequence[RawItem]: ...
