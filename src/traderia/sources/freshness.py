"""Fraîcheur : chaque type de donnée a un âge maximal. Une donnée trop ancienne est ``STALE`` ; une donnée attendue et
absente est ``MISSING``. Les deux sont déclarées, jamais omises (contrat ``intelligence``)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from traderia.core.contracts.sources import SourceItem, SourceKind

DEFAULT_MAX_AGE: Mapping[SourceKind, timedelta] = {
    "NEWS": timedelta(hours=6),
    "CALENDAR": timedelta(hours=12),
    "SENTIMENT": timedelta(hours=6),
    "MACRO": timedelta(days=45),
    "POSITIONING": timedelta(days=10),
    "FUNDAMENTAL": timedelta(days=120),
    "OFFICIAL": timedelta(days=2),
}


@dataclass(frozen=True, slots=True)
class FreshnessReport:
    kind: SourceKind
    status: Literal["FRESH", "STALE", "MISSING"]
    newest_available_at: datetime | None
    reason: str


def assess(
    items: Iterable[SourceItem],
    kind: SourceKind,
    instant: datetime,
    *,
    max_age: Mapping[SourceKind, timedelta] = DEFAULT_MAX_AGE,
) -> FreshnessReport:
    """Évalue la fraîcheur des contenus d'un type, vus à ``instant`` (seuls comptent ceux disponibles à ``instant``)."""
    limit = max_age.get(kind)
    if limit is None:
        raise ValueError(f"aucun âge maximal pour le type {kind}")
    usable = [i.available_at for i in items if i.kind == kind and i.available_at <= instant]
    if not usable:
        return FreshnessReport(kind, "MISSING", None, "aucun contenu disponible")
    newest = max(usable)
    if instant - newest > limit:
        return FreshnessReport(kind, "STALE", newest, f"dernier contenu plus ancien que {limit}")
    return FreshnessReport(kind, "FRESH", newest, "")
