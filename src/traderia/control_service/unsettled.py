"""Entrées signées sans issue à une date donnée (jalon 1.7).

Une entrée aboutie juste après le début de la lecture du courtier n'est plus « sans issue », et sa position n'est pas
encore visible. Elle doit donc rester comptée comme sans issue pour cette lecture-là.

**Horloges.** ``settled_at`` et ``as_of`` viennent toutes deux de l'horloge du connecteur : il note l'issue, et il
note le début de sa lecture. Jamais de l'horloge de la base, ni de l'heure d'enregistrement d'une ligne.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from traderia.control.risk.assemble import UnsettledEntries


@dataclass(frozen=True, slots=True, kw_only=True)
class SignedEntry:
    command_id: UUID
    settled_at: datetime | None  # issue certaine, à l'horloge du connecteur ; None : aucune, ou inconnue


def unsettled_entries(entries: Iterable[SignedEntry], *, as_of: datetime, read_at: datetime) -> UnsettledEntries:
    """``entries`` : toutes les entrées signées du compte. Une issue notée exactement à ``as_of`` compte encore comme
    absente : rien ne dit laquelle des deux a précédé l'autre."""
    return UnsettledEntries(
        command_ids=tuple(e.command_id for e in entries if e.settled_at is None or e.settled_at >= as_of),
        as_of=as_of,
        read_at=read_at,
    )
