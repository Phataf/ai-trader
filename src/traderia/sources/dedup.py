"""Déduplication des actualités : une même information reprise par plusieurs sources forme une grappe.

Deux contenus sont réunis si leur empreinte est identique, ou si leurs titres normalisés sont assez proches (indice de
Jaccard sur les trigrammes de mots) et si leurs chiffres ne se contredisent pas : « 0,3 % » et « 0,4 % » restent deux
informations, pour que le désaccord reste visible. Limite : deux titres longs qui ne diffèrent que par un mot de sens
contraire (« relève », « abaisse ») peuvent encore être réunis.

La disponibilité d'une grappe est celle de son premier membre disponible ; les reprises confirment sans compter comme
des preuves indépendantes. Ordre déterministe : disponibilité, puis identifiant.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from traderia.core.contracts.sources import SourceItem

DEFAULT_SIMILARITY = 0.6
_WORD = re.compile(r"[a-z0-9]+")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


@dataclass(frozen=True, slots=True)
class StoryCluster:
    cluster_id: UUID  # identifiant du premier membre
    members: tuple[SourceItem, ...]

    @property
    def first_available_at(self) -> datetime:
        return self.members[0].available_at

    @property
    def sources(self) -> frozenset[str]:
        return frozenset(m.source_id for m in self.members)

    @property
    def independent_sources(self) -> int:
        """Nombre de sources distinctes ; des reprises d'une même source ne comptent qu'une fois."""
        return len(self.sources)


def normalized_words(text: str) -> tuple[str, ...]:
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return tuple(_WORD.findall(folded))


def _shingles(item: SourceItem) -> frozenset[tuple[str, ...]]:
    words = normalized_words(item.title or item.body[:500])
    if len(words) < 3:
        return frozenset({words}) if words else frozenset()
    return frozenset(tuple(words[i : i + 3]) for i in range(len(words) - 2))


def _numbers(item: SourceItem) -> frozenset[str]:
    return frozenset(n.replace(",", ".") for n in _NUMBER.findall(item.title or item.body[:500]))


def similarity(a: SourceItem, b: SourceItem) -> float:
    if a.content_sha256 == b.content_sha256:
        return 1.0
    na, nb = _numbers(a), _numbers(b)
    if not (na <= nb or nb <= na):  # chaque titre porte un chiffre que l'autre n'a pas
        return 0.0
    sa, sb = _shingles(a), _shingles(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def cluster(items: Iterable[SourceItem], *, threshold: float = DEFAULT_SIMILARITY) -> tuple[StoryCluster, ...]:
    if not 0 < threshold <= 1:
        raise ValueError("seuil de similarité hors de ]0, 1]")
    ordered = sorted(items, key=lambda i: (i.available_at, str(i.item_id)))
    groups: list[list[SourceItem]] = []
    for item in ordered:
        target = next((g for g in groups if similarity(g[0], item) >= threshold), None)
        if target is None:
            groups.append([item])
        else:
            target.append(item)
    return tuple(StoryCluster(g[0].item_id, tuple(g)) for g in groups)
