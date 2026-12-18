"""Deux lectures avant de tenir une position pour disparue (jalon 1.7.3, correction de S2 ; proposition 1.7.3 v3).

Une seule lecture complète sans la position ne prouve rien : juste après une connexion, le terminal peut rendre une
liste vide avant d'être synchronisé (H-XM-POSITIONS-SYNC, à vérifier en démo). L'absence n'est prouvée que par une
seconde photographie **distincte** (autre identifiant de lecture), toujours sans la position, prise au moins
``GONE_MIN_SECONDS`` après la première sur l'horloge murale **et** sur l'horloge monotone : une horloge rapide ne
suffit pas à elle seule à faire paraître l'écart assez long.

Ne prouvent rien : la même photographie relue ; un écart sous 10 s sur l'une ou l'autre horloge (la première reste
alors la référence) ; une photographie où la position est là (l'attente s'efface). Une horloge qui recule fait de la
photographie la nouvelle première. La preuve garde les deux identifiants.

Fonction pure et état en mémoire : un redémarrage recommence l'attente, ce qui ne peut que retarder la fin d'une
sortie, jamais l'avancer.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

GONE_MIN_SECONDS: Final = 10.0


@dataclass(frozen=True, slots=True, kw_only=True)
class PositionsSnapshot:
    """Lecture réussie et complète des positions d'un compte, avec son identifiant et ses deux horloges."""

    reading_id: UUID
    at: datetime  # horloge murale de la lecture
    monotonic: float  # horloge monotone du processus qui a lu
    tickets: frozenset[int]


def _proves(position_ticket: int, first: PositionsSnapshot, second: PositionsSnapshot) -> bool:
    return (
        position_ticket not in first.tickets
        and position_ticket not in second.tickets
        and first.reading_id != second.reading_id
        and (second.at - first.at).total_seconds() >= GONE_MIN_SECONDS
        and second.monotonic - first.monotonic >= GONE_MIN_SECONDS
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class GoneProof:
    """Preuve qu'une position a disparu : deux lectures distinctes sans elle, à 10 s au moins sur les deux horloges.
    Elle ne se construit pas sans ses conditions."""

    position_ticket: int
    first: PositionsSnapshot
    second: PositionsSnapshot

    def __post_init__(self) -> None:
        if not _proves(self.position_ticket, self.first, self.second):
            raise ValueError("deux lectures distinctes sans la position, à 10 s au moins : absence non prouvée")

    @property
    def first_reading_id(self) -> UUID:
        return self.first.reading_id

    @property
    def second_reading_id(self) -> UUID:
        return self.second.reading_id

    @property
    def read_at(self) -> datetime:
        """Instant de la seconde lecture : celui où l'absence est prouvée."""
        return self.second.at


class AbsenceWatch:
    """Première lecture sans la position, par compte et par position, jusqu'à la preuve ou à sa réapparition."""

    def __init__(self) -> None:
        self._first: dict[tuple[str, int], PositionsSnapshot] = {}

    def observe(self, account_ref: str, position_ticket: int, snapshot: PositionsSnapshot) -> GoneProof | None:
        key = (account_ref, position_ticket)
        if position_ticket in snapshot.tickets:
            self._first.pop(key, None)
            return None
        first = self._first.get(key)
        if first is None or snapshot.at < first.at or snapshot.monotonic < first.monotonic:
            self._first[key] = snapshot
            return None
        if not _proves(position_ticket, first, snapshot):
            return None
        return GoneProof(position_ticket=position_ticket, first=first, second=snapshot)

    def forget(self, account_ref: str, position_ticket: int) -> None:
        """À appeler une fois la fin écrite : jusque-là, la première lecture reste la référence, et une écriture qui
        échoue ne fait pas recommencer l'attente."""
        self._first.pop((account_ref, position_ticket), None)
