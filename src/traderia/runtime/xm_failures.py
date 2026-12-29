"""Ce qu'une erreur connue annonce à la boucle d'un compte XM (ADR 0058, § 7 et 8).

Une étape rend ``False`` pour un échec qui ne regarde qu'elle. Certaines erreurs dépassent l'étape ; elles se
reconnaissent ici, et nulle part ailleurs :

- **deux fils**, **bail pris**, **autre compte** : tout s'arrête (``ServiceHaltError``) ;
- **base perdue** : la liaison est tombée, ou ne s'ouvre pas (``BaseLostError``) ;
- **terminal perdu** : lui, sa liaison, ou une session qui n'est plus celle qu'on a vérifiée (``TerminalLostError``). La
  reprise prouve de nouveau le compte : c'est elle qui voit qu'il a changé.

**Une base lente n'est pas une base perdue.** Une requête coupée par son délai, ou un verrou trop attendu, laisse passer
la suite : l'étape échoue, et chaque sortie s'essaie quand même. Une sortie que cette lenteur retient se compte à part
(``base_outage``). Sans cette différence, une requête lente qui ne sert qu'aux entrées ferait fermer le compte entier.

**Une base qui répond et refuse** laisse son nom à l'étape (``base_refused``) : si rien ne peut alors se décider ni
s'essayer, le passage compte dans la règle des longues coupures.

**Une pièce qui garde l'erreur pour elle** ne rend qu'un échec : la passerelle, quand elle relit les positions. Cette
lecture passe par ``noting`` ; ``broker_failed`` dit ensuite que le terminal y a manqué, et non la base.

**Le quota partagé vit en base** : son refus ne dit rien du terminal, l'appel n'a pas eu lieu. S'il vient d'une base
perdue, c'est elle qui est nommée ; sinon l'étape échoue, sans plus.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator
from typing import Final

from sqlalchemy.exc import DBAPIError, InterfaceError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from traderia.control.exit_book import ExitBookError, ExitStoreError
from traderia.control_service.xm_loop import BaseLostError, Halt, ServiceHaltError, TerminalLostError
from traderia.core.ports import BrokerError
from traderia.mt5.attested_positions import UnprovenReadingError
from traderia.mt5.errors import TERMINAL_ERRORS, AccountVerificationError, WrongThreadError
from traderia.mt5.gateway import GatewayClosedError, GatewayThreadError
from traderia.mt5.rate_limit import BudgetJournalError
from traderia.observability.logging import get_logger
from traderia.storage.db.budget import LeaseError, SharedBudgetUnavailableError
from traderia.storage.db.command_journal import (
    CommandJournalError,
    CommandMoveRefusedError,
    MoveRefusal,
    connection_lost,
)
from traderia.storage.db.records import RecordError

_log = get_logger(__name__)

KNOWN: Final[tuple[type[Exception], ...]] = (
    BrokerError,
    UnprovenReadingError,
    SQLAlchemyError,
    RecordError,
    LeaseError,
    CommandJournalError,
    ExitStoreError,
    ExitBookError,
    GatewayClosedError,
    GatewayThreadError,
    WrongThreadError,
)
"""Échecs qu'une étape attend. Tout autre est une panne imprévue : il remonte, et la boucle verrouille les entrées."""

_THREADS: Final = (GatewayThreadError, WrongThreadError)
_QUOTAS: Final = (SharedBudgetUnavailableError, BudgetJournalError)


class XmFailures:
    def __init__(self, *, account_ref: str, lease_taken: Callable[[], bool]) -> None:
        """``lease_taken`` : la base a déjà dit qu'un autre programme tient le bail ; se lit sans elle."""
        self._ref = account_ref
        self._lease_taken = lease_taken
        self._refused: set[str] = set()  # étapes de ce passage que la base a refusées, ou trop fait attendre
        self._unanswered: set[str] = set()  # lectures de ``noting`` manquées à ce passage, la base n'y étant pour rien

    def begin(self) -> None:
        """À la première étape de chaque passage."""
        self._refused.clear()
        self._unanswered.clear()

    def base_refused(self, steps: Collection[str]) -> bool:
        """La base a répondu à ce passage, et refusé l'une de ces étapes de ``done``."""
        return not self._refused.isdisjoint(steps)

    def broker_failed(self, read: str) -> bool:
        """Le terminal a manqué cette lecture de ``noting`` à ce passage, et la base n'y est pour rien."""
        return read in self._unanswered

    def noting(self, what: str, read: Callable[[], object]) -> None:
        """``read``, pour une pièce qui garde l'erreur pour elle. L'erreur remonte telle quelle."""
        self._unanswered.discard(what)
        try:
            read()
        except Exception as error:
            if not _from_the_base(error):
                self._unanswered.add(what)
            raise

    def interruption(self, error: Exception) -> Exception | None:
        """L'exception que la boucle attend ; ``None`` : l'échec ne regarde que l'étape."""
        causes = tuple(_chain(error))
        if _any_is(causes, _THREADS):
            return ServiceHaltError(Halt.TWO_THREADS)
        if self._lease_taken() or any(_lease_not_held(cause) for cause in causes):
            return ServiceHaltError(Halt.LEASE_TAKEN)
        if _any_is(causes, (AccountVerificationError,)):
            return ServiceHaltError(Halt.OTHER_ACCOUNT)
        if any(_base_is_lost(cause) for cause in causes):
            return BaseLostError(type(error).__name__)
        if _any_is(causes, TERMINAL_ERRORS) and not _any_is(causes, _QUOTAS):
            return TerminalLostError(type(error).__name__)
        return None

    def raise_if_interrupted(self, error: Exception) -> None:
        found = self.interruption(error)
        if found is not None:
            raise found from error

    def worst(self, errors: Iterable[Exception]) -> Exception | None:
        """Celle à lever quand plusieurs ont été mises de côté : une panne imprévue, qui verrouille les entrées, puis
        une interruption, puis un échec qui ne regarde que l'étape."""

        def rank(error: Exception) -> tuple[bool, bool]:
            return isinstance(error, KNOWN), self.interruption(error) is None

        return min(errors, key=rank, default=None)

    def done(self, what: str, run: Callable[[], bool]) -> bool:
        """``run`` ; un échec connu vaut ``False``, sauf s'il interrompt la boucle."""
        try:
            return run()
        except KNOWN as error:
            self.raise_if_interrupted(error)
            if _from_the_base(error):
                self._refused.add(what)
            _log.error("xm_steps.failed", account_ref=self._ref, what=what, error_type=type(error).__name__)
            return False

    def watched[**P, T](self, call: Callable[P, T]) -> Callable[P, T]:
        """Le même appel, dont une erreur qui interrompt la boucle remonte sous le nom qu'elle attend. Pour ce que des
        pièces communes avec la simulation appellent : elles gardent pour elles une erreur du courtier ou du journal."""

        def run(*args: P.args, **kwargs: P.kwargs) -> T:
            try:
                return call(*args, **kwargs)
            except KNOWN as error:
                self.raise_if_interrupted(error)
                raise

        return run


def _any_is(causes: tuple[BaseException, ...], kinds: tuple[type[Exception], ...]) -> bool:
    return any(isinstance(cause, kinds) for cause in causes)


def _from_the_base(error: Exception) -> bool:
    """La base, ou le quota partagé, qui vit en elle."""
    return _any_is(tuple(_chain(error)), (SQLAlchemyError, *_QUOTAS))


def _chain(error: BaseException) -> Iterator[BaseException]:
    """L'erreur, puis ce qui l'a causée : chaque journal enveloppe celle de la base."""
    current: BaseException | None = error
    while current is not None:
        yield current
        current = current.__cause__


def _base_is_lost(error: BaseException) -> bool:
    if isinstance(error, (PoolTimeoutError, InterfaceError)):
        return True
    return isinstance(error, DBAPIError) and connection_lost(error)


def _lease_not_held(error: BaseException) -> bool:
    return isinstance(error, CommandMoveRefusedError) and error.refusal is MoveRefusal.LEASE_NOT_HELD


__all__ = ["KNOWN", "XmFailures"]
