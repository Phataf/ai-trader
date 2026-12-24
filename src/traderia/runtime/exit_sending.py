"""Le pas « sortie due » du service simulé : relire, suivre l'avis de ``next_step``, signer, envoyer (ADR 0044).

Adaptation seulement : aucun seuil, aucun refus propre à ce module. ``next_step`` (``traderia.control.exits``) dit
s'il faut une nouvelle commande ; l'émetteur des sorties (``traderia.control.exit_issuance``) refuse tout le reste
avant de signer, et garde contre une seconde fermeture à l'aveugle. Une seule règle de composition : rien n'est signé
si l'avis n'est pas ``ISSUE``.

- **Carnet non relu** : ``False``, rien n'est lu ni signé. **Sortie qui n'est plus due** : ``True``.
- **Une lecture du courtier** par appel : positions, puis ordres en attente. Son début est ``positions_as_of`` pour
  l'émetteur. Une lecture en échec : ``False``, rien n'est signé, la sortie reste due.
- **La position se reconnaît à ses deux numéros** (``traderia.control.position_identity``) : la fermeture vise le ticket
  relu, même s'il a changé depuis la décision. Deux positions pour une seule sortie : ``False``, journal critique, rien
  n'est signé.
- **Une position inconnue**, peut-être déjà fermée sous d'autres numéros : ``BookNoter.may_be`` les donne à l'émetteur,
  qui refuse tant que cette première fermeture est sans issue. Celle d'une autre entrée signée n'est pas inconnue
  (``ExitRecovery.positions_read``, à chaque lecture) : elle n'attend rien.
- **Commande précédente illisible** : ``False``, journal critique, rien n'est signé. « Non lu » ne vaut jamais
  « aucune commande », qui signerait deux fois ; le passage suivant relit.
- **Avis** : une alerte de ``next_step`` laisse un journal critique ; un avis autre que ``ISSUE`` ne signe rien et
  rend ``True``. ``RECONCILE`` revient à la réconciliation, jamais à un renvoi.
- **Signature** : une fermeture entière, sous le motif que porte le carnet ; côté, volume et stop viennent de la
  lecture, dans l'émetteur. Un refus de l'émetteur, une signature, un contrat ou une base en échec : ``False``, rien
  n'est envoyé, la sortie reste due.
- **Envoi** : par l'appelant (le répartiteur et sa passerelle). Une erreur de l'envoi remonte à la boucle, qui finit
  les autres sorties avant de la lever.
- **``True`` ne dit pas que la sortie est faite** : seulement que ce pas a suivi l'avis. Une fermeture qui attend, ou
  qui revient refusée ou annulée, reste due au carnet ; la boucle le relit et ne se dit pas saine.

``BookNoter`` donne à l'émetteur le carnet vivant : sans carnet relu, ``ExitBookError``, que l'émetteur journalise
sans retenir la sortie.

**Identité.** Le courtier lu est celui du compte annoncé : la composition donne un courtier, un émetteur et un envoi
par compte. Les journaux ne portent que le compte, le ticket, des codes et des types d'erreur.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from traderia.control.exit_book import ExitBookError
from traderia.control.exit_issuance import ExitRefusedError, ExitRequest
from traderia.control.exits import ExitDuty, ExitStep, IssuedExit, PositionsReading, ReadCommand, next_step
from traderia.control.position_identity import AmbiguousPositionError, PositionNumbers, numbers_of, the_one
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.loop import DueExit
from traderia.core.contracts import ManagementCommand, SymbolSpec
from traderia.core.contracts.enums import ManagementAction
from traderia.core.ports import BrokerOrder, BrokerPosition, Clock
from traderia.core.signing import SignatureError
from traderia.observability.logging import get_logger
from traderia.runtime.broker import _READ_ERRORS
from traderia.storage.db.command_journal import CommandJournalError
from traderia.storage.db.records import RecordIntegrityError

_log = get_logger(__name__)

_SIGNING_ERRORS: tuple[type[Exception], ...] = (SignatureError, ValidationError, SQLAlchemyError, RecordIntegrityError)
"""Rien n'est signé ni écrit : la sortie reste due, et les autres continuent. Tout autre défaut remonte."""


class ExitBroker(Protocol):
    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]: ...

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]: ...


class ExitIssuing(Protocol):
    def issue(
        self,
        request: ExitRequest,
        *,
        positions: Sequence[BrokerPosition],
        orders: Sequence[BrokerOrder],
        spec: SymbolSpec | None,
        positions_as_of: datetime,
        now: datetime,
    ) -> ManagementCommand: ...


class BookNoter:
    """Le carnet des sorties vivant, réduit à ce que l'émetteur en demande : noter une commande émise, et dire ses
    doutes sur une position."""

    def __init__(self, recovery: ExitRecovery) -> None:
        self._recovery = recovery

    def issued(self, account_ref: str, position_ticket: int, command: IssuedExit, *, now: datetime) -> object:
        book = self._recovery.book
        if book is None:
            raise ExitBookError("carnet des sorties non relu")
        return book.issued(account_ref, position_ticket, command, now=now)

    def may_be(self, account_ref: str, position: PositionNumbers, read: Iterable[PositionNumbers]) -> frozenset[int]:
        """Un carnet non relu ne sait rien et ne retient aucune sortie ; ``SignedExitSender``, lui, ne signe rien sans
        carnet."""
        book = self._recovery.book
        return frozenset() if book is None else book.may_be(account_ref, position, read)


class SignedExitSender:
    """``act_on_exit`` de la boucle : une sortie due, une lecture, un avis, au plus une commande signée."""

    def __init__(
        self,
        *,
        account_ref: str,
        recovery: ExitRecovery,
        broker: ExitBroker,
        spec: Callable[[str], SymbolSpec | None],
        issuer: ExitIssuing,
        send: Callable[[ManagementCommand], object],
        read: ReadCommand,
        clock: Clock,
    ) -> None:
        self._ref = account_ref
        self._recovery = recovery
        self._broker = broker
        self._spec = spec
        self._issuer = issuer
        self._send = send
        self._read = read
        self._clock = clock

    def act(self, due: DueExit) -> bool:
        """``False`` : rien n'a été signé alors qu'il le fallait peut-être ; la sortie reste due."""
        book = self._recovery.book
        ticket = due.position_ticket
        if book is None or ticket is None:  # une annulation d'ordre ne vient pas du carnet
            return False
        duty = next((d for d in book.open_duties(self._ref) if d.position_ticket == ticket), None)
        if duty is None:
            return True
        targets = self._targets()
        step = None if targets is None else self._advised(duty, targets)
        if targets is None or step is None:
            return False
        numbers = targets.reading.numbers
        book.learn(self._ref, numbers, orders=[order.ticket for order in targets.orders])
        if step is not ExitStep.ISSUE:
            return True
        try:
            held = the_one(duty.numbers, targets.positions)
        except AmbiguousPositionError:
            _log.critical("runtime.exit_target_ambiguous", account_ref=self._ref, position_ticket=ticket)
            return False
        return held is not None and self._closed(duty, held, targets)

    def _advised(self, duty: ExitDuty, targets: _Targets) -> ExitStep | None:
        """L'avis du suivi ; ``None`` : une commande précédente est illisible, donc rien ne se signe."""
        try:
            advice = next_step(duty, positions=targets.reading, read=self._read, now=self._clock.now())
        except CommandJournalError as error:
            _log.critical(
                "runtime.exit_command_unread",
                account_ref=self._ref,
                position_ticket=duty.position_ticket,
                error_type=type(error).__name__,
            )
            return None
        if advice.alert:
            _log.critical(
                "runtime.exit_advice_alert",
                account_ref=self._ref,
                position_ticket=duty.position_ticket,
                step=advice.step.value,
            )
        return advice.step

    def _closed(self, duty: ExitDuty, held: BrokerPosition, targets: _Targets) -> bool:
        """Demande, signe et envoie une fermeture entière de cette position ; ``False`` si rien n'a été signé."""
        request = ExitRequest(
            account_ref=self._ref,
            reason=duty.reason,
            action=ManagementAction.CLOSE,
            position_ticket=held.ticket,
        )
        command = self._signed(request, targets, held)
        if command is not None:
            self._send(command)
        return command is not None

    def _targets(self) -> _Targets | None:
        """Une lecture : positions, puis ordres en attente ; son début vaut ``positions_as_of``."""
        started = self._clock.now()
        try:
            positions = self._broker.positions()
            orders = self._broker.open_orders()
        except _READ_ERRORS as error:
            _log.warning("runtime.exit_target_unread", account_ref=self._ref, error_type=type(error).__name__)
            return None
        reading = PositionsReading(
            at=started,
            tickets=frozenset(position.ticket for position in positions),
            numbers=frozenset(numbers_of(position) for position in positions),
        )
        return _Targets(reading=reading, positions=positions, orders=orders)

    def _signed(self, request: ExitRequest, targets: _Targets, held: BrokerPosition) -> ManagementCommand | None:
        try:
            return self._issuer.issue(
                request,
                positions=targets.positions,
                orders=targets.orders,
                spec=self._spec(held.symbol),  # absente : l'émetteur refuse
                positions_as_of=targets.reading.at,
                now=self._clock.now(),
            )
        except ExitRefusedError as refused:
            _log.warning(
                "runtime.exit_not_signed", account_ref=self._ref, position_ticket=held.ticket, code=refused.code.value
            )
        except _READ_ERRORS + _SIGNING_ERRORS as error:
            _log.critical(
                "runtime.exit_signing_failed",
                account_ref=self._ref,
                position_ticket=held.ticket,
                error_type=type(error).__name__,
            )
        return None


@dataclass(frozen=True, slots=True, kw_only=True)
class _Targets:
    reading: PositionsReading
    positions: tuple[BrokerPosition, ...]
    orders: tuple[BrokerOrder, ...]


__all__ = ["BookNoter", "ExitBroker", "ExitIssuing", "SignedExitSender"]
