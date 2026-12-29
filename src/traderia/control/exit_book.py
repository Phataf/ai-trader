"""Carnet des sorties décidées, écrit dans un journal en ajout seul (jalon 1.7.3, partie sorties, lot S1 ; option U).

Une seule sortie due par compte et position. Une seconde raison s'ajoute à la sortie ouverte, sans nouvelle sortie ni
nouvelle commande. Seule une preuve d'absence en deux lectures (``traderia.control.absence.GoneProof`` : deux
lectures distinctes sans la position, à 10 s au moins sur les deux horloges) termine la sortie ; une nouvelle décision
ensuite ouvre une nouvelle sortie, que les lectures suivantes termineront si la position est partie : une sortie
protectrice n'est jamais refusée.

Chaque changement s'écrit au journal (port ``ExitDutyStore``) avant de changer le carnet : un changement qui ne s'écrit
pas n'a pas lieu. Une position se reconnaît à son identifiant, s'il a été lu, sinon à l'un de ses deux numéros
(``traderia.control.position_identity``) : ``learn`` rattache chaque nouveau ticket lu à la sortie ouverte, dont les
événements gardent le ticket d'origine. Une position lue sous deux numéros inconnus, quand la première n'est plus lue,
est peut-être la même, rouverte : ``doubtful`` et ``may_be`` le disent, tant qu'elle n'a pas été lue **en même temps**
que l'autre, et que son ordre d'ouverture ne la rattache pas à une autre entrée signée (``recognised``).

**Deux sorties peuvent être ouvertes sous un même ticket**, pour deux identifiants différents : chaque événement porte
donc l'identifiant, dès qu'il a été lu, même égal au ticket. Un événement sans identifiant veut dire « jamais lu ». Un
événement se range d'après le journal seul, jamais d'après ce que le carnet a appris en mémoire : la relecture le range
donc au même endroit.

Un carnet relu depuis son journal est donc celui qui l'a écrit. Un journal qui enfreint ces règles n'est pas relu : sans
carnet, ``exits_due`` reste absent et aucune entrée n'est jugée.

**Une ligne arrivée trop tard ne rend pas le carnet illisible.** Un programme figé, puis remplacé, peut écrire encore
une ligne à son réveil. À la relecture seulement :

- une ligne sur une sortie **déjà finie** ne change rien ;
- une fin prouvée **avant la réouverture** de la sortie, ou au même instant, ne la termine pas : elle reste due.

Les deux restent au journal, et ``ignored`` les nomme. ``accounts`` : les comptes que ce carnet juge ; les lignes d'un
autre compte ne comptent que par leur numéro. Tout autre défaut refuse le carnet entier : un trou, un doublon, une
sortie jamais ouverte, une ligne illisible ou dont le compte n'est pas certain.

Une sortie peut s'écrire avant la relecture du journal (S2 : aucune sortie n'est retenue par l'état du carnet). La
relecture fusionne donc une ouverture sur une sortie déjà ouverte : sa raison rejoint la sortie ; une raison déjà portée
ne change rien. L'ordre des raisons d'une sortie peut alors différer entre le carnet en mémoire et la relecture suivante
(un ajout précoce fusionné à la bascule) ; l'ensemble des raisons et des sorties reste le même.

**Limites.** Le journal en mémoire ne survit pas au processus. Le journal PostgreSQL (lot S4) attend D11 et un accord
distinct du propriétaire ; la reconstruction au démarrage est le lot S2.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

from traderia.control.absence import GoneProof
from traderia.control.exits import ExitDuty, HeldExit, IssuedExit
from traderia.control.position_identity import PositionNumbers, is_same, known_numbers
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ids import uuid7


class ExitBookError(ValueError):
    """Changement impossible sur le carnet, ou journal incohérent."""


class ExitStoreError(RuntimeError):
    """Écriture ou lecture du journal impossible. Toute implémentation du port la lève pour tout échec, et seulement
    elle : l'appelant n'a pas à attraper d'autre erreur."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ExitOpened:
    account_ref: str
    position_ticket: int
    reason: ManagementReason
    at: datetime
    # Fixé à la création : une reprise réécrit le même événement. Hors de l'égalité, qui compare le contenu.
    event_id: UUID = field(default_factory=uuid7, compare=False)
    position_identifier: int | None = None  # ``None`` : jamais lu


@dataclass(frozen=True, slots=True, kw_only=True)
class ReasonAdded:
    account_ref: str
    position_ticket: int
    reason: ManagementReason
    at: datetime
    event_id: UUID = field(default_factory=uuid7, compare=False)
    position_identifier: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class CommandIssued:
    account_ref: str
    position_ticket: int
    command_id: UUID
    expires_at: datetime
    at: datetime
    event_id: UUID = field(default_factory=uuid7, compare=False)
    position_identifier: int | None = None
    others: frozenset[int] = frozenset()  # numéros lus en même temps qu'elle : d'autres positions, à coup sûr


@dataclass(frozen=True, slots=True, kw_only=True)
class ExitDone:
    account_ref: str
    position_ticket: int
    positions_read_at: datetime  # horloge de la seconde lecture sans la position, celle qui prouve l'absence
    first_reading_id: UUID
    second_reading_id: UUID
    at: datetime
    event_id: UUID = field(default_factory=uuid7, compare=False)
    position_identifier: int | None = None


type ExitEvent = ExitOpened | ReasonAdded | CommandIssued | ExitDone


@dataclass(frozen=True, slots=True, kw_only=True)
class UnreadLine:
    """Ligne que cette version ne sait pas lire, d'un compte certain : sa colonne et son corps le nomment tous deux. Une
    version plus récente a pu l'écrire. Seul le carnet d'un autre compte peut s'en passer."""

    account_ref: str


@dataclass(frozen=True, slots=True, kw_only=True)
class IgnoredLine:
    """Ligne relue qui ne change pas le carnet : elle est arrivée après la fin de sa sortie."""

    number: int
    event: ExitEvent
    why: str


class ExitDutyStore(Protocol):
    """Journal des sorties, en ajout seul : relu dans l'ordre d'écriture, à l'identique.

    Chaque ajout reçoit un numéro, à partir de 1, strictement croissant dans l'ordre où les ajouts deviennent lisibles :
    ``read_after(n)`` rend exactement ce qui suit ``n``. **Contrainte pour une base (lot S4)** : un compteur
    auto-incrémenté ne suffit pas, car deux transactions peuvent valider hors de l'ordre de leurs numéros, et une
    relecture « après n » manquerait un numéro validé plus tard ; les ajouts se sérialisent sous le verrou de la tête.

    **Écriture idempotente** : un ajout se reconnaît à son ``event_id``. Réécrire le même événement rend son numéro sans
    rien ajouter : une écriture à issue inconnue se reprend telle quelle, sans jamais créer un second événement. Le même
    ``event_id`` avec un autre contenu est refusé (``ExitStoreError``). **Intégralité** : une relecture qui trouve le
    journal entamé (queue tronquée, trou, compte d'une ligne différent de son événement, événement illisible) lève
    ``ExitStoreError`` ; elle ne rend jamais une partie du journal pour le tout. Un événement illisible dont le compte
    est certain peut se rendre comme ``UnreadLine`` : le carnet décide."""

    def append(self, event: ExitEvent) -> int: ...

    def read_after(self, after: int) -> tuple[tuple[int, ExitEvent | UnreadLine], ...]: ...

    def events(self) -> tuple[ExitEvent, ...]: ...


class MemoryExitDutyStore:
    """Double en mémoire du journal ; ne survit pas au processus. Numérote sous son propre verrou."""

    def __init__(self) -> None:
        self._events: list[ExitEvent] = []
        self._lock = threading.Lock()

    def append(self, event: ExitEvent) -> int:
        with self._lock:
            for number, written in enumerate(self._events, start=1):
                if written.event_id == event.event_id:
                    if written != event:
                        raise ExitStoreError("identifiant d'événement déjà écrit avec un autre contenu")
                    return number
            self._events.append(event)
            return len(self._events)

    def read_after(self, after: int) -> tuple[tuple[int, ExitEvent], ...]:
        with self._lock:
            return tuple(enumerate(self._events[after:], start=after + 1))

    def events(self) -> tuple[ExitEvent, ...]:
        with self._lock:
            return tuple(self._events)


@dataclass(slots=True)
class _Exit:
    account_ref: str
    position_ticket: int
    reasons: list[ManagementReason]
    opened_at: datetime  # première décision, telle que le journal la porte
    commands: list[IssuedExit] = field(default_factory=list)
    done_at: datetime | None = None
    identifier: int | None = None
    numbers: set[int] = field(default_factory=set)  # tous les numéros vus de cette position
    written: set[int] = field(default_factory=set)  # parmi eux, ceux que le journal donne
    noted: int | None = None  # l'identifiant, tel que le journal le donne ; ``None`` : appris en mémoire, ou jamais lu
    others: set[int] = field(default_factory=set)  # numéros d'autres positions, lus en même temps qu'elle

    def duty(self) -> ExitDuty:
        return ExitDuty(
            account_ref=self.account_ref,
            position_ticket=self.position_ticket,
            reason=self.reasons[0],
            commands=tuple(self.commands),
            position_identifier=self.identifier,
        )

    def identified(self, identifier: int | None) -> None:
        """Le premier identifiant lu reste : il ne change pas pendant la vie d'une position."""
        if identifier is not None and self.identifier is None:
            self.identifier = identifier
            self.numbers.add(identifier)

    def note(self, position_ticket: int, identifier: int | None) -> None:
        """Ce qu'un événement du journal dit de cette position."""
        self.written.add(position_ticket)
        if identifier is not None:
            self.written.add(identifier)
            self.noted = identifier if self.noted is None else self.noted
        self.identified(identifier)
        self.numbers |= self.written

    def held(self) -> HeldExit:
        return HeldExit(duty=self.duty(), done_at=self.done_at)


def _doubtful(current: _Exit, read: tuple[PositionNumbers, ...]) -> frozenset[PositionNumbers]:
    """Rouverte par le serveur, une position a **deux** numéros neufs : celle qui porte un numéro déjà vu, sous un autre
    identifiant, est une autre position."""
    known, others = frozenset(current.numbers), frozenset(current.others)
    if any(is_same(known, numbers, current.identifier) for numbers in read):
        return frozenset()
    return frozenset(numbers for numbers in read if not is_same(known | others, numbers))


def _pick(
    number: int,
    identifier: int | None,
    exits: Iterable[tuple[_Exit, int | None, set[int]]],
    *,
    opened_as: bool = False,
) -> _Exit | None:
    """La sortie de la position ``number``, ``identifier``, parmi des sorties données chacune avec l'identifiant et les
    numéros qu'on lui connaît. Un identifiant connu des deux côtés compte seul ; sinon un numéro commun suffit. De
    plusieurs, d'abord celle du même identifiant, puis celle que ce numéro a ouverte ; ``opened_as`` : l'inverse, car
    toute ligne qui suit une ouverture porte le ticket de cette ouverture."""
    wanted, sure = known_numbers(number, identifier), number if identifier is None else identifier
    found: list[tuple[tuple[bool, bool], _Exit]] = []
    for current, its, numbers in exits:
        same, own = its == sure, current.position_ticket == number
        if same or (wanted & numbers and (identifier is None or its is None)):
            found.append(((own, same) if opened_as else (same, own), current))
    best = max(found, key=lambda one: one[0], default=None)  # à égalité, la plus ancienne
    return None if best is None else best[1]


class ExitBook:
    def __init__(self, store: ExitDutyStore, *, accounts: frozenset[str] | None = None) -> None:
        """``accounts`` : les comptes jugés à la relecture ; ``None`` : tous."""
        self._store = store
        self._accounts = accounts
        self._ignored: list[IgnoredLine] = []
        self._exits: list[_Exit] = []  # dans l'ordre d'ouverture
        self._open: list[_Exit] = []
        self._read: dict[str, tuple[PositionNumbers, ...]] = {}  # par compte, la dernière lecture apprise
        self._last_read = 0
        self._unconfirmed: list[ExitEvent] = []  # écrits peut-être : repris tels quels, jamais refaits
        self._state = threading.Lock()  # état en mémoire seulement, jamais pendant une entrée-sortie

    @classmethod
    def load(cls, store: ExitDutyStore) -> ExitBook:
        """Carnet relu depuis le journal ; ``ExitBookError`` si le journal enfreint les règles."""
        book = cls(store)
        book.read_journal()
        return book

    @property
    def last_read(self) -> int:
        """Numéro du dernier ajout relu ; 0 avant toute relecture."""
        return self._last_read

    @property
    def ignored(self) -> tuple[IgnoredLine, ...]:
        return tuple(self._ignored)

    def read_journal(self) -> None:
        """Rattrapage : relit tout, puis les queues écrites entre-temps, jusqu'à une queue vide. Les numéros se suivent
        sans trou ni doublon depuis 1, tous comptes ensemble : sinon ``ExitBookError``, et rien n'est relu pour le
        tout."""
        while tail := self._store.read_after(self._last_read):
            for number, event in tail:
                if number != self._last_read + 1:
                    raise ExitBookError("numéros du journal discontinus : trou ou doublon")
                if self._accounts is None or event.account_ref in self._accounts:
                    self._replay(number, event)
                self._last_read = number

    def _replay(self, number: int, event: ExitEvent | UnreadLine) -> None:
        if isinstance(event, UnreadLine):
            raise ExitBookError("événement illisible")
        why = self._too_late(event)
        if why is None:
            self._apply(event, replay=True)
        else:
            self._ignored.append(IgnoredLine(number=number, event=event, why=why))

    def _too_late(self, event: ExitEvent) -> str | None:
        """Pourquoi cette ligne ne change rien ; ``None`` : elle compte, ou le carnet la refusera. Les sorties finies ne
        se parcourent que pour une ligne douteuse : les fermetures dues attendent la fin de la relecture."""
        if isinstance(event, ExitOpened):
            return None
        if isinstance(event, ReasonAdded) and event.reason is ManagementReason.INTENT:
            return None  # toujours refusée, même tardive
        current = self._of(event)
        if current is None:
            return "sortie déjà finie" if self._ended(event) else None
        if isinstance(event, ExitDone) and event.positions_read_at <= current.opened_at and self._ended(event):
            return "fin prouvée avant la réouverture de la sortie, ou au même instant"
        return None

    def _ended(self, event: ExitEvent) -> bool:
        """Le journal porte déjà une sortie finie de cette position. Deux positions peuvent avoir porté le même
        ticket : l'identifiant, s'il est écrit, dit laquelle."""
        noted = event.position_identifier
        numbers = known_numbers(event.position_ticket, noted)
        return any(
            one.done_at is not None
            and one.account_ref == event.account_ref
            and bool(numbers & one.numbers)
            and (noted is None or one.identifier in (None, noted))
            for one in self._exits
        )

    def unconfirmed(self, account_ref: str) -> tuple[ExitEvent, ...]:
        """Événements du compte dont l'écriture a levé : peut-être écrits, pas encore appliqués au carnet."""
        with self._state:
            return tuple(e for e in self._unconfirmed if e.account_ref == account_ref)

    def adopt(self, event: ExitEvent) -> None:
        """Reprend un événement écrit avant la relecture dont l'issue est inconnue."""
        with self._state:
            self._unconfirmed.append(event)

    def confirm_next(self, account_ref: str) -> ExitEvent | None:
        """Réécrit **tel quel** le plus ancien événement non confirmé du compte (même ``event_id`` : le journal rend son
        numéro s'il était déjà écrit), puis l'applique s'il n'a pas déjà été relu. ``None`` s'il n'en reste aucun ;
        ``ExitStoreError`` remonte, et l'événement reste à reprendre."""
        pending = self.unconfirmed(account_ref)
        if not pending:
            return None
        event = pending[0]
        number = self._store.append(event)
        with self._state:
            self._unconfirmed.remove(event)
            if number > self._last_read:
                self._apply(event, replay=True)
        return event

    def merge(self, event: ExitEvent) -> None:
        """Applique, sans l'écrire, un ajout déjà écrit au journal mais pas relu (bascule de S2)."""
        with self._state:
            self._apply(event, replay=True)

    def learn(self, account_ref: str, read: Iterable[PositionNumbers], *, orders: Iterable[int] = ()) -> None:
        """Une lecture complète des positions du compte : chaque sortie ouverte retient les numéros actuels de la
        sienne, et ceux des positions lues avec elle. ``orders`` : ordres en attente, dont le ticket sera l'identifiant
        de leur position. En mémoire ; la prochaine commande écrit le tout au journal. Deux positions pour une sortie
        dont l'identifiant n'a jamais été lu : le doute reste, aucun identifiant n'est retenu."""
        seen, waiting = tuple(read), frozenset(orders)
        with self._state:
            self._read[account_ref] = seen
            for current in self._of_account(account_ref):
                known = frozenset(current.numbers)
                mine = [numbers for numbers in seen if is_same(known, numbers, current.identifier)]
                for numbers in mine:
                    current.numbers |= {numbers.ticket, numbers.identifier}
                if len(mine) == 1:
                    current.identified(mine[0].identifier)
                if mine:
                    current.others |= waiting
                    for numbers in seen:
                        if numbers not in mine:
                            current.others |= {numbers.ticket, numbers.identifier}

    def doubtful(
        self, account_ref: str, position_ticket: int, read: Iterable[PositionNumbers], *, identifier: int | None = None
    ) -> frozenset[PositionNumbers]:
        """Les positions lues qui sont peut-être celle de cette sortie, rouverte par le serveur sous deux numéros
        neufs : la sienne n'est plus lue, et rien ne prouve que celles-ci sont d'autres positions. Une fermeture déjà
        partie ou non n'y change rien."""
        with self._state:
            current = self._find(account_ref, position_ticket, identifier)
            return frozenset() if current is None else _doubtful(current, tuple(read))

    def known(self, account_ref: str, position_ticket: int, *, identifier: int | None = None) -> frozenset[int]:
        """Tous les numéros vus de la position de cette sortie."""
        with self._state:
            current = self._find(account_ref, position_ticket, identifier)
            return frozenset() if current is None else frozenset(current.numbers)

    def aimed_at(self, account_ref: str, command_id: UUID) -> frozenset[int]:
        """Les numéros de la position pour laquelle cette commande a été notée, même si sa sortie est finie ; vide :
        jamais notée. Dit seulement ce qu'elle vise, jamais ce qu'elle est devenue : une note peut manquer."""
        with self._state:
            return frozenset(
                number
                for one in self._exits
                if one.account_ref == account_ref and any(issued.command_id == command_id for issued in one.commands)
                for number in one.numbers
            )

    def recognised(
        self,
        account_ref: str,
        position_ticket: int,
        others: Iterable[PositionNumbers],
        *,
        identifier: int | None = None,
    ) -> None:
        """Ces positions viennent d'une autre entrée signée, preuve à l'appui : elles ne sont pas celle de cette sortie.
        En mémoire, comme ``learn`` : après un redémarrage, la preuve se refait."""
        with self._state:
            current = self._find(account_ref, position_ticket, identifier)
            if current is not None:
                current.others |= {n for numbers in others for n in (numbers.ticket, numbers.identifier)}

    def may_be(self, account_ref: str, position: PositionNumbers, read: Iterable[PositionNumbers]) -> frozenset[int]:
        """Les numéros sous lesquels cette position a peut-être déjà reçu une fermeture (``doubtful``, vu de l'autre
        côté). L'émetteur y cherche les fermetures sans issue avant d'en signer une autre."""
        seen = tuple(read)
        with self._state:
            return frozenset(
                number
                for current in self._of_account(account_ref)
                if position in _doubtful(current, seen)
                for number in current.numbers
            )

    def _of_account(self, account_ref: str) -> tuple[_Exit, ...]:
        return tuple(current for current in self._open if current.account_ref == account_ref)

    def _read_as(self, account_ref: str, ticket: int) -> int | None:
        """L'identifiant que la dernière lecture donne à ce ticket."""
        last = self._read.get(account_ref, ())
        return next((read.identifier for read in last if read.ticket == ticket), None)

    def _find(self, account_ref: str, number: int, identifier: int | None = None) -> _Exit | None:
        """La sortie ouverte de cette position, d'après tout ce que le carnet a appris. ``identifier`` absent : celui
        que la dernière lecture donne à ce ticket."""
        known = self._read_as(account_ref, number) if identifier is None else identifier
        return _pick(number, known, ((one, one.identifier, one.numbers) for one in self._of_account(account_ref)))

    def decide(
        self,
        account_ref: str,
        position_ticket: int,
        reason: ManagementReason,
        *,
        now: datetime,
        identifier: int | None = None,
    ) -> ExitDuty:
        """Ouvre la sortie de la position, ou y ajoute la raison ; la même raison deux fois n'écrit rien."""
        if identifier is None:
            identifier = self._read_as(account_ref, position_ticket)
        current = self._find(account_ref, position_ticket, identifier)
        if current is not None and reason in current.reasons:
            return current.duty()
        if current is None:
            return self._opened(account_ref, position_ticket, identifier, reason, now)
        return self._record(
            ReasonAdded(
                account_ref=account_ref,
                position_ticket=current.position_ticket,
                position_identifier=identifier if current.identifier is None else current.identifier,
                reason=reason,
                at=now,
            )
        ).duty()

    def _opened(
        self, account_ref: str, position_ticket: int, identifier: int | None, reason: ManagementReason, now: datetime
    ) -> ExitDuty:
        """Une sortie de plus. Si une autre a ce numéro au journal et que son identifiant n'a été appris qu'en mémoire,
        il s'écrit d'abord, avec une raison qu'elle porte déjà : sans cette ligne, la relecture fondrait les deux
        sorties. Une ligne qui échoue garde les suivantes, dans l'ordre : aucune décision ne se perd."""
        numbers = known_numbers(position_ticket, identifier)
        events: list[ExitEvent] = [
            ReasonAdded(
                account_ref=account_ref,
                position_ticket=one.position_ticket,
                position_identifier=one.identifier,
                reason=one.reasons[0],
                at=now,
            )
            for one in self._of_account(account_ref)
            if one.identifier is not None and one.noted is None and numbers & one.written
        ]
        opening = ExitOpened(
            account_ref=account_ref,
            position_ticket=position_ticket,
            position_identifier=identifier,
            reason=reason,
            at=now,
        )
        for done, event in enumerate(events):
            try:
                self._record(event)
            except ExitStoreError:
                for later in [*events[done + 1 :], opening]:
                    self.adopt(later)
                raise
        return self._record(opening).duty()

    def issued(self, account_ref: str, position_ticket: int, command: IssuedExit, *, now: datetime) -> ExitDuty:
        current = self._find(account_ref, position_ticket)
        event = CommandIssued(
            account_ref=account_ref,
            position_ticket=position_ticket if current is None else current.position_ticket,
            position_identifier=None if current is None else current.identifier,
            others=frozenset() if current is None else frozenset(current.others),
            command_id=command.command_id,
            expires_at=command.expires_at,
            at=now,
        )
        return self._record(event).duty()

    def done(self, account_ref: str, position_ticket: int, *, gone: GoneProof, now: datetime) -> None:
        """Termine la sortie sur une preuve d'absence en deux lectures ; une lecture seule ne la termine jamais."""
        if gone.position_ticket != position_ticket:
            raise ExitBookError("preuve d'absence d'une autre position : la sortie reste due")
        self._record(
            ExitDone(
                account_ref=account_ref,
                position_ticket=position_ticket,
                position_identifier=gone.position_identifier,
                positions_read_at=gone.read_at,
                first_reading_id=gone.first_reading_id,
                second_reading_id=gone.second_reading_id,
                at=now,
            )
        )

    def open_duties(self, account_ref: str | None = None) -> tuple[ExitDuty, ...]:
        with self._state:
            return tuple(
                e.duty()
                for e in self._exits
                if e.done_at is None and (account_ref is None or e.account_ref == account_ref)
            )

    def due_since(self, account_ref: str, position_ticket: int, *, identifier: int | None = None) -> datetime | None:
        """Instant de la première décision de la sortie ouverte, tel que le journal le porte ; ``None`` : rien de dû."""
        with self._state:
            current = self._find(account_ref, position_ticket, identifier)
        return None if current is None else current.opened_at

    def held(self) -> tuple[HeldExit, ...]:
        """Sorties ouvertes et terminées, pour ``exits_due``."""
        with self._state:
            return tuple(e.held() for e in self._exits)

    def reasons(
        self, account_ref: str, position_ticket: int, *, identifier: int | None = None
    ) -> tuple[ManagementReason, ...]:
        current = self._find(account_ref, position_ticket, identifier)
        if current is None:
            raise ExitBookError("aucune sortie ouverte sur cette position")
        return tuple(current.reasons)

    def _record(self, event: ExitEvent) -> _Exit:
        """Vérifie, écrit au journal, puis change le carnet : une écriture qui échoue ne change rien. Son issue est
        pourtant inconnue (l'écriture a pu aboutir) : l'événement est gardé pour être repris tel quel
        (``confirm_next``), jamais refait sous un autre identifiant."""
        with self._state:
            self._check(event, replay=False)
        try:
            self._store.append(event)
        except ExitStoreError:
            with self._state:
                self._unconfirmed.append(event)
            raise
        with self._state:
            return self._apply(event, replay=False)

    def _check(self, event: ExitEvent, *, replay: bool) -> None:
        """À la relecture, une ouverture sur une sortie ouverte et une raison en double se fusionnent ; en écriture,
        elles ne se produisent pas."""
        current = self._of(event)
        if isinstance(event, ExitOpened | ReasonAdded) and event.reason is ManagementReason.INTENT:
            raise ExitBookError("sortie décidée par une intention : suivi impossible avant l'ADR 0039")
        if isinstance(event, ExitOpened):
            if current is not None and not replay:
                raise ExitBookError("une sortie est déjà ouverte sur cette position")
            return
        if current is None:
            raise ExitBookError("aucune sortie ouverte sur cette position")
        tells_apart = current.noted is None and event.position_identifier is not None
        if isinstance(event, ReasonAdded) and event.reason in current.reasons and not (replay or tells_apart):
            raise ExitBookError("raison déjà portée par la sortie")

    def _apply(self, event: ExitEvent, *, replay: bool) -> _Exit:
        self._check(event, replay=replay)
        current = self._of(event)
        if isinstance(event, ExitOpened) and current is None:
            opened = _Exit(
                account_ref=event.account_ref,
                position_ticket=event.position_ticket,
                reasons=[event.reason],
                opened_at=event.at,
            )
            opened.note(event.position_ticket, event.position_identifier)
            self._exits.append(opened)
            self._open.append(opened)
            return opened
        if current is None:  # exclu par _check
            raise ExitBookError("aucune sortie ouverte sur cette position")
        current.note(event.position_ticket, event.position_identifier)  # la même position, peut-être un autre ticket
        if isinstance(event, ExitOpened | ReasonAdded):
            if event.reason not in current.reasons:
                current.reasons.append(event.reason)
        elif isinstance(event, CommandIssued):
            current.others |= event.others
            current.commands.append(IssuedExit(command_id=event.command_id, expires_at=event.expires_at))
        else:
            current.done_at = event.positions_read_at
            self._open = [other for other in self._open if other is not current]
        return current

    def _of(self, event: ExitEvent) -> _Exit | None:
        """D'après le journal seul : la relecture rangera cet événement au même endroit."""
        return _pick(
            event.position_ticket,
            event.position_identifier,
            ((one, one.noted, one.written) for one in self._of_account(event.account_ref)),
            opened_as=not isinstance(event, ExitOpened),
        )
