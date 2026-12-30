"""Reconstruction du carnet des sorties au démarrage (jalon 1.7.3, partie sorties, lot S2).

Un processus neuf ne sait pas, seul, quelles sorties restaient dues : il relit le journal des sorties, puis les
lectures complètes des positions de chaque compte terminent les sorties dont la position est partie, sur une preuve en
deux lectures distinctes à 10 s au moins (``traderia.control.absence``) : une seule lecture vide ne termine rien. La
première lecture complète ouvre le compte, car l'ouvrir ne conclut aucune absence. Trois phases :

- ``REBUILDING`` : journal pas encore relu, ou illisible. ``exits_due`` rend ``None`` ;
- ``EXITS_ONLY`` : carnet relu ; les sorties se décident et s'écrivent ; pas encore de lecture complète des positions
  du compte. ``exits_due`` rend encore ``None`` ;
- ``OPEN`` : ``exits_due`` lit le carnet.

``None`` n'est jamais « aucune sortie due » : le juge des entrées refuse alors de juger (173-Q3).

**Sortie décidée à tout moment** (``exit_decided``). Décider n'attend jamais le carnet. **Envoyer, si** : les boucles
lisent les fermetures dues au carnet et ne signent rien sans lui ; une décision pas encore écrite part donc une fois son
écriture confirmée. Avant la bascule, le devoir s'écrit en ajout seul, sans lire, et se garde avec son numéro ; la
relecture se fait par rattrapage (tout, puis les queues écrites entre-temps), sans verrou pendant les entrées-sorties ;
la bascule, sous un verrou court et sans entrée-sortie, fusionne les ajouts gardés dont le numéro dépasse le dernier
relu et ignore les autres, déjà relus. ``exit_decided`` n'attend donc jamais une relecture. Une écriture qui échoue
laisse un journal critique et se reprend au passage suivant.

**Verrou par compte** (S5). Les lectures des positions, les décisions de sortie et ``exits_due`` d'un même compte se
font sous le verrou de ce compte : une passe d'entrée ne lit jamais le carnet pendant qu'une fin de sortie du compte
s'écrit, et deux lectures du même compte n'écrivent qu'une fin. Un compte n'attend jamais un autre. Ce verrou ordonne le
travail d'un compte ; il ne borne aucune durée : si le fil qui le tient est suspendu, ce compte attend.

**Identité du compte.** Une photographie d'un autre compte que celui annoncé est refusée (journal critique, rien ne
change, elle ne compte pas pour une preuve d'absence) ; une sortie décidée pour un compte non attendu n'est pas écrite
(journal critique) : absente du carnet, elle ne part pas non plus.

**Lignes ignorées à la relecture.** Le carnet ne juge que les lignes des comptes attendus. Une ligne arrivée après la
fin de sa sortie ne le rend pas illisible (``ExitBook``) : elle se dit, critique, à chaque relecture réussie
(``exit_journal_line_ignored``).

**Écriture à issue inconnue.** Une écriture qui lève a pu aboutir. L'événement est gardé et repris **tel quel**, avec
son ``event_id``, au prochain passage du compte : le journal rend alors son numéro sans rien ajouter, et aucun second
événement n'est créé. Tant qu'une ouverture n'est pas confirmée, ``exits_due`` rend ``None`` pour ce compte (aucune
entrée jugée) ; tant qu'une fin ne l'est pas, la sortie reste due.

**Décision mise de côté** (``put_off``). Tant que la base refuse d'écrire, une décision peut n'avoir aucun événement,
même en attente : une écriture plus ancienne du compte passe d'abord. Elle se reprend au passage suivant, avec une heure
neuve. Son ticket, l'identifiant de sa position et l'heure du premier refus se gardent ici **pour l'alerte seulement** :
rien ne s'écrit, ne part, ne se retient ni ne se compte d'après eux.

**Limites.** L'alerte au propriétaire n'est ici qu'un journal critique : ``control_service`` n'importe pas
``traderia.notify``, et le relais se branche avec l'émission des sorties. Rien ne branche ce module sur un adaptateur
réel avant l'accord sur la passerelle.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from traderia.control.absence import AbsenceWatch, PositionsSnapshot
from traderia.control.exit_book import (
    ExitBook,
    ExitBookError,
    ExitDone,
    ExitDutyStore,
    ExitEvent,
    ExitOpened,
    ExitStoreError,
)
from traderia.control.exits import ExitDuty, exits_due
from traderia.control.position_identity import PositionNumbers
from traderia.control.risk.assemble import ExitsDue
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

_log = get_logger(__name__)


class RecoveryPhase(StrEnum):
    REBUILDING = "REBUILDING"
    EXITS_ONLY = "EXITS_ONLY"
    OPEN = "OPEN"


class PositionOrigins(Protocol):
    def others(
        self, account_ref: str, sought: Sequence[frozenset[int]], read: frozenset[PositionNumbers]
    ) -> tuple[frozenset[PositionNumbers], ...]:
        """Pour chaque position cherchée, donnée par tous ses numéros : parmi ``read``, celles qui viennent d'une autre
        entrée signée, preuve à l'appui (``control.position_origin``). Une seule lecture pour toutes. Ne lève pas : une
        lecture en échec ne prouve rien."""
        ...


class ExitRecovery:
    """``origins`` : sans lui, une position jamais lue avec l'autre reste un doute."""

    def __init__(
        self, store: ExitDutyStore, clock: Clock, *, accounts: frozenset[str], origins: PositionOrigins | None = None
    ) -> None:
        self._store = store
        self._origins = origins
        self._clock = clock
        self._accounts = accounts
        self._book: ExitBook | None = None
        self._open: set[str] = set()
        self._lock = threading.Lock()  # bascule et ajouts précoces seulement, jamais pendant une entrée-sortie
        self._accounts_locks = {account: threading.RLock() for account in accounts}  # un verrou par compte
        self._early: list[tuple[int, ExitEvent]] = []
        self._early_unconfirmed: list[ExitEvent] = []  # ajouts précoces à issue inconnue, repris tels quels
        self._switched_after = 0  # dernier numéro relu au moment de la bascule
        self._absence = AbsenceWatch()  # première lecture sans la position, en attente de la seconde
        self._numbers: dict[str, frozenset[PositionNumbers]] = {}  # dernière lecture complète de chaque compte
        self._told: dict[tuple[str, int, int | None], frozenset[PositionNumbers]] = {}  # doutes déjà signalés
        self._put_off: dict[tuple[str, int, int | None], datetime] = {}  # décisions refusées : heure du premier refus

    def keeps(self, account_ref: str) -> bool:
        """Ce carnet tient les sorties de ce compte. Faux : ``exit_decided`` les refuserait toutes, sans fin."""
        return account_ref in self._accounts

    @property
    def book(self) -> ExitBook | None:
        """``None`` tant que le journal n'est pas relu."""
        return self._book

    def unconfirmed(self, account_ref: str) -> tuple[ExitEvent, ...]:
        """Événements du compte que la base n'a pas confirmés, avant ou après la relecture du journal. Une ouverture
        parmi eux est une sortie due que le carnet ne montre pas encore."""
        with self._lock:
            book, early = self._book, tuple(e for e in self._early_unconfirmed if e.account_ref == account_ref)
        return early if book is None else book.unconfirmed(account_ref)

    def put_off(self, account_ref: str) -> tuple[tuple[int, datetime], ...]:
        """Pour l'alerte seulement : tickets dont une décision n'a pas pu s'écrire, et l'heure du premier refus. Chacun
        en sort quand le carnet relu le porte. Il peut être aussi parmi ``unconfirmed``."""
        with self._lock:
            book = self._book
            if book is not None:
                self._put_off = {
                    (ref, ticket, identifier): at
                    for (ref, ticket, identifier), at in self._put_off.items()
                    if book.due_since(ref, ticket, identifier=identifier) is None
                }
            return tuple((ticket, since) for (ref, ticket, _), since in self._put_off.items() if ref == account_ref)

    def decided_unread(self, account_ref: str) -> frozenset[int]:
        """Pour l'alerte seulement, tant que le journal n'est pas relu : tickets des sorties décidées depuis le
        démarrage, écrites ou non. Celles d'avant sont dans ce journal, et personne ne les connaît."""
        with self._lock:
            early = [event for _, event in self._early] + self._early_unconfirmed
            opened = {e.position_ticket for e in early if isinstance(e, ExitOpened) and e.account_ref == account_ref}
            aside = {ticket for ref, ticket, _ in self._put_off if ref == account_ref}
            return frozenset(opened | aside)

    def all_decided(self, account_ref: str) -> None:
        """Toutes les règles sont allées au bout, et rien ne manque au carnet : une décision encore de côté n'a plus de
        motif."""
        with self._lock:
            self._put_off = {key: since for key, since in self._put_off.items() if key[0] != account_ref}

    def phase(self, account_ref: str) -> RecoveryPhase:
        if self._book is None:
            return RecoveryPhase.REBUILDING
        return RecoveryPhase.OPEN if account_ref in self._open else RecoveryPhase.EXITS_ONLY

    def rebuild(self) -> bool:
        """Relit le journal par rattrapage, puis bascule. ``False``, avec un journal critique, s'il est incohérent ou
        illisible : tout reste en ``REBUILDING``, et les sorties décidées entre-temps continuent de s'écrire."""
        if self._book is not None:
            return True
        book = ExitBook(self._store, accounts=self._accounts)
        try:
            book.read_journal()
        except ExitBookError as error:
            _log.critical("exit_journal_unreadable", why=str(error))
            return False
        except ExitStoreError as error:
            _log.critical("exit_journal_unreadable", error_type=type(error).__name__)
            return False
        with self._lock:
            last = book.last_read
            for number, event in self._early:
                if number > last:
                    book.merge(event)
            self._early.clear()
            for event in self._early_unconfirmed:
                book.adopt(event)
            self._early_unconfirmed.clear()
            self._switched_after = last
            self._book = book
        for line in book.ignored:
            _log.critical(
                "exit_journal_line_ignored",
                account_ref=line.event.account_ref,
                position_ticket=line.event.position_ticket,
                line=line.number,
                kind=type(line.event).__name__,
                why=line.why,
            )
        _log.info("exit_journal_rebuilt", open_exits=len(book.open_duties()))
        return True

    def exit_decided(self, account_ref: str, position_ticket: int, reason: ManagementReason) -> None:
        """Inscrit le devoir de sortie ; ne lève jamais et n'attend jamais une relecture. Pas encore inscrite,
        la sortie ne part pas : les boucles lisent le carnet."""
        if reason is ManagementReason.INTENT:
            _log.critical("exit_duty_not_tracked", account_ref=account_ref, position_ticket=position_ticket)
            return
        if account_ref not in self._accounts:
            _log.critical("exit_duty_foreign_account", account_ref=account_ref, position_ticket=position_ticket)
            return
        with self._accounts_locks[account_ref]:
            try:
                self._decide(account_ref, position_ticket, reason)
            except ExitStoreError as error:
                self._set_aside(account_ref, position_ticket)
                _log.critical(
                    "exit_duty_not_written",
                    account_ref=account_ref,
                    position_ticket=position_ticket,
                    error_type=type(error).__name__,
                )

    def _set_aside(self, account_ref: str, position_ticket: int) -> None:
        """Deux positions peuvent avoir porté le même ticket : chacune garde son heure. Mise de côté avant que son
        identifiant soit lu, une décision garde l'heure de ce premier refus."""
        identifier, now = self._identifier(account_ref, position_ticket), self._clock.now()
        with self._lock:
            first = self._put_off.pop((account_ref, position_ticket, None), now)
            self._put_off.setdefault((account_ref, position_ticket, identifier), first)

    def _identifier(self, account_ref: str, position_ticket: int) -> int | None:
        """L'identifiant de cette position dans la dernière lecture, même égal au ticket. Celui qui décide ne connaît
        que le ticket. ``None`` : jamais lu."""
        read = self._numbers.get(account_ref, frozenset())
        return next((n.identifier for n in read if n.ticket == position_ticket), None)

    def _decide(self, account_ref: str, position_ticket: int, reason: ManagementReason) -> None:
        now = self._clock.now()
        identifier = self._identifier(account_ref, position_ticket)
        with self._lock:
            book = self._book
        if book is not None:
            self._confirm(book, account_ref)
            book.decide(account_ref, position_ticket, reason, now=now, identifier=identifier)
            book.learn(account_ref, self._numbers.get(account_ref, frozenset()))  # celles lues avec elle
            return
        with self._lock:
            pending = [e for e in self._early_unconfirmed if e.account_ref == account_ref]
        for event in pending:
            self._keep_early(self._store.append(event), event)
        with self._lock:
            if self._book is None and any(
                (e.account_ref, e.position_ticket, e.position_identifier) == (account_ref, position_ticket, identifier)
                and isinstance(e, ExitOpened)
                and e.reason is reason
                for _, e in self._early
            ):
                return  # déjà écrit : la reprise l'a confirmé
        event = ExitOpened(
            account_ref=account_ref,
            position_ticket=position_ticket,
            position_identifier=identifier,
            reason=reason,
            at=now,
        )
        try:
            number = self._store.append(event)
        except ExitStoreError:
            with self._lock:
                if self._book is None:
                    self._early_unconfirmed.append(event)
                else:
                    self._book.adopt(event)
            raise
        self._keep_early(number, event)

    def _keep_early(self, number: int, event: ExitEvent) -> None:
        with self._lock:
            if event in self._early_unconfirmed:
                self._early_unconfirmed.remove(event)
            if self._book is None:
                self._early.append((number, event))
            elif number > self._switched_after:
                self._book.merge(event)

    def _confirm(self, book: ExitBook, account_ref: str) -> None:
        """Reprend tels quels les événements du compte à issue inconnue ; ``ExitStoreError`` remonte."""
        while (event := book.confirm_next(account_ref)) is not None:
            if isinstance(event, ExitDone):
                self._absence.forget(account_ref, event.position_ticket, event.position_identifier)

    def positions_read(self, account_ref: str, snapshot: PositionsSnapshot) -> bool:
        """Lecture complète des positions du compte : termine les sorties dont l'absence est prouvée par cette lecture
        et une précédente (deux lectures distinctes à 10 s au moins), puis ouvre le compte. ``False`` avant la
        relecture du journal ou pour un compte non attendu. Une écriture qui lève remonte : la sortie reste due, et la
        lecture suivante la termine si l'absence est toujours prouvée. Une position inconnue, peut-être la même sous
        d'autres numéros, garde la sortie due (``ExitBook.doubtful``)."""
        if account_ref in self._accounts and snapshot.account_ref == account_ref:
            self._numbers[account_ref] = snapshot.numbers  # avant même la relecture : une décision précoce s'en sert
        book = self._book
        if book is None or account_ref not in self._accounts:
            return False
        if snapshot.account_ref != account_ref:
            _log.critical(
                "exit_positions_account_mismatch", account_ref=account_ref, snapshot_account_ref=snapshot.account_ref
            )
            return False
        with self._accounts_locks[account_ref]:
            self._confirm(book, account_ref)
            book.learn(account_ref, snapshot.numbers)
            self._recognise(book, account_ref, snapshot.numbers)
            for duty in book.open_duties(account_ref):
                if self._in_doubt(book, duty, snapshot):
                    continue
                gone = self._absence.observe(
                    account_ref, duty.position_ticket, snapshot, position_identifier=duty.position_identifier
                )
                if gone is not None:
                    book.done(account_ref, duty.position_ticket, gone=gone, now=self._clock.now())
                    self._absence.forget(account_ref, duty.position_ticket, duty.position_identifier)
            if account_ref not in self._open:
                self._open.add(account_ref)
                _log.info("exit_account_open", account_ref=account_ref)
        return True

    def recognise_again(self, account_ref: str) -> None:
        """La même question, sans nouvelle lecture des positions : une preuve vient d'arriver (``SpacedOrigins``). Les
        sorties que ce doute retenait peuvent partir au même passage."""
        book, read = self._book, self._numbers.get(account_ref)
        if book is None or read is None:
            return
        with self._accounts_locks[account_ref]:
            self._recognise(book, account_ref, read)

    def _recognise(self, book: ExitBook, account_ref: str, read: frozenset[PositionNumbers]) -> None:
        """Une position d'une autre entrée signée n'attend pas l'issue d'une première fermeture qui n'est pas la sienne.
        Rien ne se lit sans un doute."""
        if self._origins is None:
            return
        exits = [(duty.position_ticket, duty.position_identifier) for duty in book.open_duties(account_ref)]
        doubts = {
            (ticket, identifier): found
            for ticket, identifier in exits
            if (found := book.doubtful(account_ref, ticket, read, identifier=identifier))
        }
        if not doubts:
            return
        sought = [book.known(account_ref, ticket, identifier=identifier) for ticket, identifier in doubts]
        others = self._origins.others(account_ref, sought, frozenset().union(*doubts.values()))
        for (ticket, identifier), proven in zip(doubts, others, strict=True):
            book.recognised(account_ref, ticket, proven, identifier=identifier)

    def _in_doubt(self, book: ExitBook, duty: ExitDuty, snapshot: PositionsSnapshot) -> bool:
        """La position n'est plus lue, et une position inconnue est ouverte : c'est peut-être la même. La sortie reste
        due, donc les entrées du compte restent refusées ; une alerte par doute."""
        key = (duty.account_ref, duty.position_ticket, duty.position_identifier)
        doubtful = book.doubtful(
            duty.account_ref, duty.position_ticket, snapshot.numbers, identifier=duty.position_identifier
        )
        if not doubtful:
            self._told.pop(key, None)
            return False
        self._absence.forget(*key)
        if self._told.get(key) != doubtful:
            self._told[key] = doubtful
            _log.critical(
                "exit_position_unrecognised",
                account_ref=duty.account_ref,
                position_ticket=duty.position_ticket,
                unknown_tickets=sorted(numbers.ticket for numbers in doubtful),
            )
        return True

    def exits_due(self, account_ref: str, *, as_of: datetime) -> ExitsDue | None:
        """Sorties dues du compte à ``as_of`` ; ``None`` tant que le compte n'est pas en ``OPEN``."""
        book = self._book
        if book is None or account_ref not in self._open:
            return None
        with self._accounts_locks[account_ref]:
            if any(isinstance(e, ExitOpened) for e in book.unconfirmed(account_ref)):
                return None  # une ouverture peut-être écrite manque au carnet : aucune réponse
            return exits_due(book.held(), account_ref, as_of=as_of, read_at=self._clock.now())
