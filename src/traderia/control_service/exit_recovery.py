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

**Sortie décidée à tout moment** (``exit_decided``). Aucune sortie n'est retenue par l'état du carnet, ni par son
absence : la sortie part toujours, et son émission ne lit jamais le carnet. Avant la bascule, le devoir s'écrit en ajout
seul, sans lire, et se garde avec son numéro ; la relecture se fait par rattrapage (tout, puis les queues écrites
entre-temps), sans verrou pendant les entrées-sorties ; la bascule, sous un verrou court et sans entrée-sortie, fusionne
les ajouts gardés dont le numéro dépasse le dernier relu et ignore les autres, déjà relus. ``exit_decided`` n'attend
donc jamais une relecture. Une écriture qui échoue ne retient pas la sortie : journal critique.

**Limites.** L'alerte au propriétaire n'est ici qu'un journal critique : ``control_service`` n'importe pas
``traderia.notify``, et le relais se branche avec l'émission des sorties. Après la bascule, le carnet s'utilise depuis
le fil du service ; seule la fusion d'un ajout précoce tardif se fait sous le verrou. Rien ne branche ce module sur un
adaptateur réel avant le journal PostgreSQL (lot S4, après D11 et un accord distinct du propriétaire).
"""

from __future__ import annotations

import threading
from datetime import datetime
from enum import StrEnum

from traderia.control.absence import AbsenceWatch, PositionsSnapshot
from traderia.control.exit_book import ExitBook, ExitBookError, ExitDutyStore, ExitEvent, ExitOpened, ExitStoreError
from traderia.control.exits import exits_due
from traderia.control.risk.assemble import ExitsDue
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

_log = get_logger(__name__)


class RecoveryPhase(StrEnum):
    REBUILDING = "REBUILDING"
    EXITS_ONLY = "EXITS_ONLY"
    OPEN = "OPEN"


class ExitRecovery:
    def __init__(self, store: ExitDutyStore, clock: Clock, *, accounts: frozenset[str]) -> None:
        self._store = store
        self._clock = clock
        self._accounts = accounts
        self._book: ExitBook | None = None
        self._open: set[str] = set()
        self._lock = threading.Lock()  # bascule et ajouts précoces seulement, jamais pendant une entrée-sortie
        self._early: list[tuple[int, ExitEvent]] = []
        self._switched_after = 0  # dernier numéro relu au moment de la bascule
        self._absence = AbsenceWatch()  # première lecture sans la position, en attente de la seconde

    @property
    def book(self) -> ExitBook | None:
        """``None`` tant que le journal n'est pas relu."""
        return self._book

    def phase(self, account_ref: str) -> RecoveryPhase:
        if self._book is None:
            return RecoveryPhase.REBUILDING
        return RecoveryPhase.OPEN if account_ref in self._open else RecoveryPhase.EXITS_ONLY

    def rebuild(self) -> bool:
        """Relit le journal par rattrapage, puis bascule. ``False``, avec un journal critique, s'il est incohérent ou
        illisible : tout reste en ``REBUILDING``, et les sorties décidées entre-temps continuent de s'écrire."""
        if self._book is not None:
            return True
        book = ExitBook(self._store)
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
            self._switched_after = last
            self._book = book
        _log.info("exit_journal_rebuilt", open_exits=len(book.open_duties()))
        return True

    def exit_decided(self, account_ref: str, position_ticket: int, reason: ManagementReason) -> None:
        """Inscrit le devoir de sortie ; ne lève jamais et n'attend jamais une relecture. La sortie part quoi qu'il
        arrive ici."""
        if reason is ManagementReason.INTENT:
            _log.critical("exit_duty_not_tracked", account_ref=account_ref, position_ticket=position_ticket)
            return
        now = self._clock.now()
        with self._lock:
            book = self._book
        try:
            if book is not None:
                book.decide(account_ref, position_ticket, reason, now=now)
                return
            event = ExitOpened(account_ref=account_ref, position_ticket=position_ticket, reason=reason, at=now)
            number = self._store.append(event)
        except ExitStoreError as error:
            _log.critical(
                "exit_duty_not_written",
                account_ref=account_ref,
                position_ticket=position_ticket,
                error_type=type(error).__name__,
            )
            return
        with self._lock:
            if self._book is None:
                self._early.append((number, event))
            elif number > self._switched_after:
                self._book.merge(event)

    def positions_read(self, account_ref: str, snapshot: PositionsSnapshot) -> bool:
        """Lecture complète des positions du compte : termine les sorties dont l'absence est prouvée par cette lecture
        et une précédente (deux lectures distinctes à 10 s au moins), puis ouvre le compte. ``False`` avant la
        relecture du journal ou pour un compte non attendu. Une écriture qui lève remonte : la sortie reste due, et la
        lecture suivante la termine si l'absence est toujours prouvée."""
        book = self._book
        if book is None or account_ref not in self._accounts:
            return False
        for duty in book.open_duties(account_ref):
            gone = self._absence.observe(account_ref, duty.position_ticket, snapshot)
            if gone is not None:
                book.done(account_ref, duty.position_ticket, gone=gone, now=self._clock.now())
                self._absence.forget(account_ref, duty.position_ticket)
        if account_ref not in self._open:
            self._open.add(account_ref)
            _log.info("exit_account_open", account_ref=account_ref)
        return True

    def exits_due(self, account_ref: str, *, as_of: datetime) -> ExitsDue | None:
        """Sorties dues du compte à ``as_of`` ; ``None`` tant que le compte n'est pas en ``OPEN``."""
        book = self._book
        if book is None or account_ref not in self._open:
            return None
        return exits_due(book.held(), account_ref, as_of=as_of, read_at=self._clock.now())
