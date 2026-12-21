"""Lectures des positions transmises au carnet des sorties (ADR 0044, jalon 1.7.3).

``ExitRecovery`` (``traderia.control_service.exit_recovery``) sert ``exits_due`` en échec fermé ; il ne voit les
positions d'un compte que si on lui transmet chaque lecture complète. ``ExitPositionsFeed`` le fait pour un compte :
une lecture par ``control.absence.read_snapshot``, sans filtre, avec l'horloge et l'horloge monotone injectées, puis
``ExitRecovery.positions_read``. La règle des deux lectures distantes reste dans ``control.absence`` ; ce module n'en
porte aucune.

- Une lecture qui échoue ne transmet rien : avertissement ``runtime.exit_positions_unread``. Les erreurs attrapées
  sont celles de ``runtime/broker.py`` (``_READ_ERRORS`` : ``BrokerError`` et ``ValueError``, dont un ticket rendu deux
  fois) ; un test vérifie que les deux ensembles restent égaux.
- Une écriture du journal qui échoue (``ExitStoreError``) laisse un journal critique
  ``runtime.exit_journal_write_failed`` : la sortie reste due, et la lecture suivante la termine.
- Les journaux ne portent que le compte et le type d'erreur, jamais le contenu d'une lecture.
- Toute autre erreur remonte.

**Identité.** Le lecteur est supposé lié au compte qu'il annonce : l'identifiant et le serveur se vérifient dans la
liaison du connecteur, pas ici. La composition doit donner un lecteur par compte.
"""

from __future__ import annotations

from collections.abc import Callable

from traderia.control.absence import PositionsReader, read_snapshot
from traderia.control.exit_book import ExitStoreError
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.core.ports import BrokerError, Clock
from traderia.observability.logging import get_logger

_log = get_logger(__name__)

_READ_ERRORS: tuple[type[Exception], ...] = (BrokerError, ValueError)


class ExitPositionsFeed:
    """Une lecture complète des positions d'un compte, transmise au carnet des sorties."""

    def __init__(
        self,
        *,
        recovery: ExitRecovery,
        reader: PositionsReader,
        account_ref: str,
        clock: Clock,
        monotonic: Callable[[], float],
    ) -> None:
        self._recovery = recovery
        self._reader = reader
        self._account_ref = account_ref
        self._clock = clock
        self._monotonic = monotonic

    def read(self) -> bool:
        """``True`` si la lecture a été transmise et acceptée par le carnet ; ``False`` sinon."""
        try:
            snapshot = read_snapshot(
                self._reader, account_ref=self._account_ref, clock=self._clock, monotonic=self._monotonic
            )
        except _READ_ERRORS as error:
            _log.warning(
                "runtime.exit_positions_unread", account_ref=self._account_ref, error_type=type(error).__name__
            )
            return False
        try:
            return self._recovery.positions_read(self._account_ref, snapshot)
        except ExitStoreError as error:
            _log.critical(
                "runtime.exit_journal_write_failed", account_ref=self._account_ref, error_type=type(error).__name__
            )
            return False
