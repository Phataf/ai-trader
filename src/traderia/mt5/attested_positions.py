"""Lecture attestée des positions d'un compte, et preuve d'absence en deux lectures (ADR 0048, amendement 1, § 1).

**Une lecture est valable** si elle est complète (toutes les positions, aucun ticket en double), attestée par le
connecteur (même session vérifiée, compte relu identique), reliée au serveur (``connected`` juste avant et juste après),
faite sous un seul bail, et sans contradiction : une liste vide va avec une marge utilisée nulle. Une position dont le
numéro ne dit pas l'entrée fait aussi relire son ordre d'ouverture et ses transactions. Au moindre doute,
``UnprovenReadingError`` : rien n'est lu.

**Une absence est prouvée** par deux lectures valables et distinctes sans la position, ni aucune autre qui pourrait
être elle, rouverte sous d'autres numéros (``position_origin.Sought``, amendement 2) ; sous la même session et le même
bail, séparées d'au moins ``MIN_GAP_SECONDS``, de la fin de la première au début de la seconde, sur l'horloge murale
**et** sur l'horloge monotone. Un doute oublie la première ; une lecture seulement trop proche la garde.

Règle plus stricte que ``control.absence``, qui sert à finir une sortie : celle-ci permet une entrée. État en mémoire :
un redémarrage recommence l'attente.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterable
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Final, Protocol
from uuid import UUID

from traderia.control.absence import GONE_MIN_SECONDS
from traderia.control.position_origin import SeenPosition, SignedEntry, Sought
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerAccountInfo, BrokerPosition, BrokerTerminalInfo, Clock

from .position_origin import OrderHistory, seen_positions

MIN_GAP_SECONDS: Final = GONE_MIN_SECONDS


class UnprovenReadingError(RuntimeError):
    """Lecture non valable : elle ne prouve rien, et l'attente recommence."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AttestedPositions:
    """Une lecture valable. Ne se construit, hors des tests, que par ``AttestedReader.read``."""

    account_ref: str
    reading_id: UUID
    started_at: datetime  # horloge du connecteur
    ended_at: datetime
    started: float  # horloge monotone du même processus
    ended: float
    session_epoch: int
    lease_generation: int
    positions: tuple[SeenPosition, ...]

    @property
    def tickets(self) -> frozenset[int]:
        return frozenset(seen.numbers.ticket for seen in self.positions)

    @property
    def numbers(self) -> frozenset[int]:
        """Les deux numéros de chaque position lue."""
        return frozenset(n for seen in self.positions for n in (seen.numbers.ticket, seen.numbers.identifier))

    def __post_init__(self) -> None:
        if self.ended_at < self.started_at or self.ended < self.started:
            raise ValueError("lecture finie avant d'avoir commencé")

    def follows(self, first: AttestedPositions) -> bool:
        """Même compte, même session, même bail, et les deux horloges ont avancé depuis la fin de ``first``."""
        return (
            (self.account_ref, self.session_epoch, self.lease_generation)
            == (first.account_ref, first.session_epoch, first.lease_generation)
            and self.started_at >= first.ended_at
            and self.started >= first.ended
        )

    def distant_from(self, first: AttestedPositions) -> bool:
        return (
            self.reading_id != first.reading_id
            and (self.started_at - first.ended_at).total_seconds() >= MIN_GAP_SECONDS
            and self.started - first.ended >= MIN_GAP_SECONDS
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class ProvenAbsence:
    """Deux lectures sans aucune de ces positions. Elle ne se construit pas sans ses conditions."""

    sought: Sought
    first: AttestedPositions
    second: AttestedPositions

    def __post_init__(self) -> None:
        absent = all(self.sought.absent_from(reading.positions) for reading in (self.first, self.second))
        if not absent or not self.second.follows(self.first) or not self.second.distant_from(self.first):
            raise ValueError("absence non prouvée : deux lectures valables, distinctes et espacées sont exigées")


class AbsencePairs:
    """Première lecture sans la position, pour chaque chose attendue, jusqu'à la preuve ou au premier doute."""

    def __init__(self) -> None:
        self._first: dict[Hashable, tuple[Sought, AttestedPositions]] = {}

    @property
    def waiting(self) -> bool:
        return bool(self._first)

    def observe(
        self, key: Hashable, sought: Sought, reading: AttestedPositions, *, after: datetime | None = None
    ) -> ProvenAbsence | None:
        """``after`` : une lecture commencée à cet instant ou avant ne compte pas."""
        if not _still_counts(reading, sought, after):
            self.forget(key)
            return None
        _, first = self._first.get(key, (sought, None))
        if first is not None and first.reading_id == reading.reading_id:
            return None
        if first is None or not _still_counts(first, sought, after) or not reading.follows(first):
            self._first[key] = sought, reading
            return None
        if not reading.distant_from(first):
            return None
        return ProvenAbsence(sought=sought, first=first, second=reading)

    def seen(self, numbers: frozenset[int]) -> None:
        """Numéros des positions vues ouvertes par toute autre lecture : chaque attente qui vise l'une d'elles
        recommence."""
        for key in [key for key, (sought, _) in self._first.items() if sought.numbers & numbers]:
            self.forget(key)

    def forget(self, key: Hashable) -> None:
        self._first.pop(key, None)

    def doubt(self) -> None:
        """Toute attente recommence."""
        self._first.clear()


def _still_counts(reading: AttestedPositions, sought: Sought, after: datetime | None) -> bool:
    return sought.absent_from(reading.positions) and (after is None or reading.started_at > after)


class Attestation(Protocol):
    @property
    def account_ref(self) -> str: ...


class AttestedAccount(Protocol):
    """Ce qui entoure une lecture valable : des lectures, et rien qui envoie. ``Mt5Broker`` y répond sans être nommé
    ici."""

    @property
    def session_epoch(self) -> int: ...

    def terminal_info(self) -> BrokerTerminalInfo: ...

    def account_info(self) -> BrokerAccountInfo: ...

    def attest(self, epoch: int) -> Attestation:
        """Lève si la session a changé depuis ``epoch`` ou si le compte n'est plus le même."""
        ...


class AttestingBroker(AttestedAccount, OrderHistory, Protocol):
    def positions(self) -> tuple[BrokerPosition, ...]: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class ReadProof:
    account_ref: str
    session_epoch: int
    lease_generation: int


def prove_read[T](
    broker: AttestedAccount,
    *,
    lease: Callable[[], int],
    read: Callable[[], T],
    positions: Callable[[T], tuple[BrokerPosition, ...]],
) -> tuple[T, ReadProof]:
    """``read``, entourée de toutes les conditions d'une lecture valable. ``positions`` : les positions complètes du
    compte dans ce qu'elle rend. Au moindre doute, ``UnprovenReadingError`` ou l'erreur du courtier."""
    generation, epoch = lease(), broker.session_epoch
    _require_link(broker)
    found = read()
    held = positions(found)
    _refuse_twice(held)
    margin = broker.account_info().margin
    if not held and margin != 0:  # une marge illisible n'est pas nulle
        raise UnprovenReadingError("aucune position, mais une marge utilisée")
    _require_link(broker)
    attested = broker.attest(epoch)
    if lease() != generation:
        raise UnprovenReadingError("bail repris pendant la lecture")
    return found, ReadProof(account_ref=attested.account_ref, session_epoch=epoch, lease_generation=generation)


@dataclass(frozen=True, slots=True, kw_only=True)
class _Found:
    started_at: datetime
    ended_at: datetime
    started: float
    ended: float
    held: tuple[BrokerPosition, ...]
    seen: tuple[SeenPosition, ...]


class AttestedReader:
    """``lease`` rend la génération du bail tenu, et lève s'il ne l'est pas. Le fil est celui du connecteur."""

    def __init__(
        self, broker: AttestingBroker, *, clock: Clock, monotonic: Callable[[], float], lease: Callable[[], int]
    ) -> None:
        self._broker = broker
        self._clock = clock
        self._monotonic = monotonic
        self._lease = lease

    def linked(self) -> bool:
        """Le terminal se dit relié au serveur ; une question sans réponse vaut « non »."""
        try:
            return self._broker.terminal_info().connected
        except Exception:  # l'adaptateur a déjà journalisé l'échec ; le doute suffit ici
            return False

    def read(self, entries: Iterable[SignedEntry] = ()) -> AttestedPositions:
        """``entries`` : entrées signées du compte. L'ordre d'ouverture d'une position qu'aucun de leurs numéros ne
        nomme est relu dans l'historique ; introuvable, la position reste inconnue."""
        try:
            return self._read(tuple(entries))
        except UnprovenReadingError:
            raise
        except Exception as error:  # le texte de l'erreur peut nommer un serveur : seul son type est gardé
            raise UnprovenReadingError(f"lecture non attestée : {type(error).__name__}") from error

    def _read(self, entries: tuple[SignedEntry, ...]) -> AttestedPositions:
        found, proof = prove_read(
            self._broker, lease=self._lease, read=partial(self._found, entries), positions=lambda one: one.held
        )
        return AttestedPositions(
            account_ref=proof.account_ref,
            reading_id=uuid7(),
            started_at=found.started_at,
            ended_at=found.ended_at,
            started=found.started,
            ended=found.ended,
            session_epoch=proof.session_epoch,
            lease_generation=proof.lease_generation,
            positions=found.seen,
        )

    def _found(self, entries: tuple[SignedEntry, ...]) -> _Found:
        started_at, started = self._clock.now(), self._monotonic()
        held = self._broker.positions()
        ended_at, ended = self._clock.now(), self._monotonic()
        _refuse_twice(held)  # avant l'historique : une lecture incomplète n'en vaut pas les requêtes
        seen = seen_positions(self._broker, held, entries)
        return _Found(started_at=started_at, ended_at=ended_at, started=started, ended=ended, held=held, seen=seen)


def _require_link(broker: AttestedAccount) -> None:
    if not broker.terminal_info().connected:
        raise UnprovenReadingError("terminal sans liaison au serveur")


def _refuse_twice(positions: tuple[BrokerPosition, ...]) -> None:
    if len({position.ticket for position in positions}) != len(positions):
        raise UnprovenReadingError("ticket rendu deux fois : lecture incomplète")


__all__ = [
    "MIN_GAP_SECONDS",
    "AbsencePairs",
    "Attestation",
    "AttestedAccount",
    "AttestedPositions",
    "AttestedReader",
    "AttestingBroker",
    "ProvenAbsence",
    "ReadProof",
    "UnprovenReadingError",
    "prove_read",
]
