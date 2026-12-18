"""Reconstruction du carnet des sorties au démarrage (jalon 1.7.3, partie sorties, lot S2).

Un processus neuf ne sait pas, seul, quelles sorties restaient dues : il relit le journal des sorties, puis la première
lecture complète des positions de chaque compte termine les sorties dont la position est partie. Trois phases :

- ``REBUILDING`` : journal pas encore relu, ou illisible. ``exits_due`` rend ``None`` ;
- ``EXITS_ONLY`` : carnet relu ; les sorties se décident et s'écrivent ; pas encore de lecture complète des positions
  du compte. ``exits_due`` rend encore ``None`` ;
- ``OPEN`` : ``exits_due`` lit le carnet.

``None`` n'est jamais « aucune sortie due » : le juge des entrées refuse alors de juger (173-Q3).

**Limites.** Ce lot ne dit pas que faire d'une sortie décidée pendant ``REBUILDING`` : le carnet n'existe pas encore, et
rien ne l'écrit. Rien ne branche ce module sur un adaptateur réel avant le journal PostgreSQL (lot S4, après D11 et un
accord distinct du propriétaire).
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from traderia.control.exit_book import ExitBook, ExitBookError, ExitDutyStore
from traderia.control.exits import PositionsReading, exits_due
from traderia.control.risk.assemble import ExitsDue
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

    @property
    def book(self) -> ExitBook | None:
        """``None`` tant que le journal n'est pas relu."""
        return self._book

    def phase(self, account_ref: str) -> RecoveryPhase:
        if self._book is None:
            return RecoveryPhase.REBUILDING
        return RecoveryPhase.OPEN if account_ref in self._open else RecoveryPhase.EXITS_ONLY

    def rebuild(self) -> bool:
        """Relit le journal. ``False`` s'il est incohérent : tout reste en ``REBUILDING``. Une lecture qui lève
        propage son erreur, sans rien changer."""
        if self._book is not None:
            return True
        try:
            book = ExitBook.load(self._store)
        except ExitBookError as error:
            _log.critical("exit_journal_unreadable", why=str(error))
            return False
        self._book = book
        _log.info("exit_journal_rebuilt", open_exits=len(book.open_duties()))
        return True

    def positions_read(self, account_ref: str, positions: PositionsReading) -> bool:
        """Lecture complète des positions du compte : termine les sorties dont la position est partie, puis ouvre le
        compte. ``False`` avant la relecture du journal ou pour un compte non attendu. Une écriture qui lève laisse
        le compte en ``EXITS_ONLY``."""
        book = self._book
        if book is None or account_ref not in self._accounts:
            return False
        for duty in book.open_duties(account_ref):
            if duty.position_ticket not in positions.tickets:
                book.done(account_ref, duty.position_ticket, positions=positions, now=self._clock.now())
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
