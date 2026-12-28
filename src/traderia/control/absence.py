"""Deux lectures avant de tenir une position pour disparue (jalon 1.7.3, correction de S2 ; proposition 1.7.3 v3).

Une seule lecture complète sans la position ne prouve rien : juste après une connexion, le terminal peut rendre une
liste vide avant d'être synchronisé (H-XM-POSITIONS-SYNC, à vérifier en démo). L'absence n'est prouvée que par une
seconde photographie **distincte** (autre identifiant de lecture), toujours sans la position, prise au moins
``GONE_MIN_SECONDS`` après la première sur l'horloge murale **et** sur l'horloge monotone : une horloge rapide ne
suffit pas à elle seule à faire paraître l'écart assez long.

Ne prouvent rien : la même photographie relue ; un écart sous 10 s sur l'une ou l'autre horloge (la première reste
alors la référence) ; une photographie où la position est là (l'attente s'efface). Une horloge qui recule fait de la
photographie la nouvelle première. La preuve garde les deux identifiants.

Chaque photographie porte le compte lu (``account_ref``, l'étiquette configurée, jamais un numéro de compte) :
``read_snapshot`` le reçoit de l'appelant, qui a ouvert la session de ce compte. Une photographie d'un autre compte ne
compte pour rien : elle n'efface pas l'attente, ne devient pas la première, et une preuve n'est jamais faite de deux
comptes.

Une position se reconnaît à son identifiant, s'il a été lu, sinon à l'un de ses deux numéros
(``traderia.control.position_identity``) : un ticket changé n'est pas une absence, et une autre position qui porte le
même ticket ne la rend pas présente. Chaque attente est rangée sous les deux numéros : l'une n'efface pas l'autre.

Une photographie ne vient que de ``read_snapshot`` : une lecture complète, réussie et non filtrée du port courtier,
sous un nouvel identifiant. Une lecture qui échoue ou s'interrompt lève et ne construit rien ; un ticket rendu deux
fois rend la lecture incomplète. Rien n'est alors observé, et l'attente de la seconde lecture n'avance pas.

Fonction pure et état en mémoire : un redémarrage recommence l'attente, ce qui ne peut que retarder la fin d'une
sortie, jamais l'avancer.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Protocol
from uuid import UUID

from traderia.control.position_identity import PositionNumbers, is_present, known_numbers, numbers_of
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerPosition, Clock

GONE_MIN_SECONDS: Final = 10.0


class PartialPositionsReadError(ValueError):
    """Lecture des positions incomplète : aucune photographie n'en sort."""


class PositionsReader(Protocol):
    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class PositionsSnapshot:
    """Lecture réussie et complète des positions d'un compte, avec son identifiant et ses deux horloges. Ne se
    construit, hors des tests, que par ``read_snapshot``."""

    account_ref: str  # compte lu : l'étiquette configurée
    reading_id: UUID
    at: datetime  # horloge murale de la lecture
    monotonic: float  # horloge monotone du processus qui a lu
    tickets: frozenset[int]
    numbers: frozenset[PositionNumbers] = frozenset()  # les deux numéros de chaque position lue


def read_snapshot(
    reader: PositionsReader, *, account_ref: str, clock: Clock, monotonic: Callable[[], float]
) -> PositionsSnapshot:
    """Lit toutes les positions du compte ``account_ref``, sans aucun filtre, puis prend les deux horloges une fois la
    lecture rendue. Une erreur de lecture remonte telle quelle ; un ticket en double lève
    ``PartialPositionsReadError``."""
    positions = reader.positions()
    tickets = [p.ticket for p in positions]
    if len(set(tickets)) != len(tickets):
        raise PartialPositionsReadError("ticket rendu deux fois : lecture des positions incomplète")
    return PositionsSnapshot(
        account_ref=account_ref,
        reading_id=uuid7(),
        at=clock.now(),
        monotonic=monotonic(),
        tickets=frozenset(tickets),
        numbers=frozenset(numbers_of(p) for p in positions),
    )


def _proves(known: frozenset[int], first: PositionsSnapshot, second: PositionsSnapshot, identifier: int | None) -> bool:
    return (
        first.account_ref == second.account_ref
        and not is_present(known, first.tickets, first.numbers, identifier)
        and not is_present(known, second.tickets, second.numbers, identifier)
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
    position_identifier: int | None = None  # ``None`` : jamais lu

    def __post_init__(self) -> None:
        if self.first.account_ref != self.second.account_ref:
            raise ValueError("deux lectures de comptes différents : absence non prouvée")
        known = known_numbers(self.position_ticket, self.position_identifier)
        if not _proves(known, self.first, self.second, self.position_identifier):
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
        self._first: dict[tuple[str, int, int | None], PositionsSnapshot] = {}

    def observe(
        self,
        account_ref: str,
        position_ticket: int,
        snapshot: PositionsSnapshot,
        *,
        position_identifier: int | None = None,
    ) -> GoneProof | None:
        key = (account_ref, position_ticket, position_identifier)
        known = known_numbers(position_ticket, position_identifier)
        if snapshot.account_ref != account_ref:
            return None  # une lecture d'un autre compte ne compte pour rien
        if is_present(known, snapshot.tickets, snapshot.numbers, position_identifier):
            self.forget(*key)
            return None
        first = self._first.get(key)
        if first is None or snapshot.at < first.at or snapshot.monotonic < first.monotonic:
            self._first[key] = snapshot
            return None
        if not _proves(known, first, snapshot, position_identifier):
            return None
        return GoneProof(
            position_ticket=position_ticket, position_identifier=position_identifier, first=first, second=snapshot
        )

    def forget(self, account_ref: str, position_ticket: int, position_identifier: int | None = None) -> None:
        """À appeler une fois la fin écrite : jusque-là, la première lecture reste la référence, et une écriture qui
        échoue ne fait pas recommencer l'attente. L'attente commencée avant que l'identifiant soit lu s'oublie aussi :
        elle servirait de première lecture à une sortie suivante du même ticket."""
        for identifier in {position_identifier, None}:
            self._first.pop((account_ref, position_ticket, identifier), None)


class FlatWatch:
    """Compte prouvé vide : deux lectures complètes sans aucune position, distinctes et espacées comme pour une
    absence, toutes deux après le dernier envoi. Un seul fil, un seul compte."""

    def __init__(self) -> None:
        self._first: PositionsSnapshot | None = None
        self._proven = False

    @property
    def proven(self) -> bool:
        return self._proven

    def forget(self) -> None:
        """Un envoi commence, ou une lecture a manqué : la preuve recommence."""
        self._first, self._proven = None, False

    def look(self, snapshot: PositionsSnapshot) -> None:
        if snapshot.tickets:
            self.forget()
            return
        first = self._first
        if first is None or snapshot.at < first.at or snapshot.monotonic < first.monotonic:
            self._first, self._proven = snapshot, False
            return
        self._proven = _proves(frozenset(), first, snapshot, None)  # aucun numéro : seules les lectures se jugent
