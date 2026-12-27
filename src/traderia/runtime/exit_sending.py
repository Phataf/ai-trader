"""Le pas « sortie due » du service simulé : relire, suivre l'avis de ``next_step``, signer, envoyer (ADR 0044).

Adaptation seulement : aucun seuil, aucun refus propre à ce module. ``next_step`` (``traderia.control.exits``) dit
s'il faut une nouvelle commande ; l'émetteur des sorties (``traderia.control.exit_issuance``) refuse tout le reste
avant de signer, et garde contre une seconde fermeture à l'aveugle. Une seule règle de composition : rien n'est signé
si l'avis n'est pas ``ISSUE``.

- **Carnet non relu** : ``False``, rien n'est lu ni signé. **Sortie qui n'est plus due** : ``True``.
- **Une lecture du courtier** par appel : positions, puis ordres en attente. Son début est ``positions_as_of`` pour
  l'émetteur. Positions illisibles : ``False``, rien n'est signé, la sortie reste due.
- **La liste des ordres ne retient aucune fermeture** (ADR 0058, § 5, point 9) : absente ou incomplète, la fermeture
  part, car elle n'en tire rien. Quota occupé, elle ne se lit pas : elle ne prend ni la place des positions, ni le temps
  de la boucle. Une panne plus large que cette liste, terminal, session ou base, retient encore la fermeture.
- **La position se reconnaît à son identifiant**, s'il a été lu, sinon à l'un de ses deux numéros
  (``traderia.control.position_identity``) : la fermeture vise le ticket relu, même s'il a changé depuis la décision.
  Deux positions pour une seule sortie : ``False``, journal critique, rien n'est signé.
- **Une position inconnue**, peut-être déjà fermée sous d'autres numéros : ``BookNoter.may_be`` les donne à l'émetteur,
  qui refuse tant que cette première fermeture est sans issue. Celle d'une autre entrée signée n'est pas inconnue
  (``ExitRecovery.positions_read``, à chaque lecture) : elle n'attend rien.
- **Commande précédente illisible** : ``False``, journal critique, rien n'est signé. « Non lu » ne vaut jamais
  « aucune commande », qui signerait deux fois ; le passage suivant relit.
- **Prix** (``price_ready``) : demandé après l'avis et **avant** de signer. ``False``, ou un prix illisible : rien n'est
  signé, la sortie reste due, et le passage suivant redemande. La préparation revérifie de son côté.
- **Bail** (``lease_ready``) : demandé avant de relire les positions, car la base refuse à un vrai terminal toute
  lecture sous un bail trop ancien, puis en dernier avant de signer. ``False`` : rien n'est lu ni signé, et la sortie
  reste due.
- **Avis** : une alerte de ``next_step`` laisse un journal critique ; un avis autre que ``ISSUE`` ne signe rien et
  rend ``True``. ``RECONCILE`` revient à la réconciliation, jamais à un renvoi.
- **Signature** : une fermeture entière, sous le motif que porte le carnet ; côté, volume et stop viennent de la
  lecture, dans l'émetteur. Un refus de l'émetteur, une signature, un contrat ou une base en échec : ``False``, rien
  n'est envoyé, la sortie reste due.
- **Envoi** : par l'appelant (le répartiteur et sa passerelle). Une erreur de l'envoi remonte à la boucle, qui finit
  les autres sorties avant de la lever.
- **Pourquoi elle attend** : chaque essai le dit à l'alerte (``exit_alerts``), si la composition en donne une. Aucune
  décision n'en dépend.
- **``True`` ne dit pas que la sortie est faite** : seulement que ce pas a suivi l'avis. Une fermeture qui attend, ou
  qui revient refusée ou annulée, reste due au carnet ; la boucle le relit et ne se dit pas saine.

``BookNoter`` donne à l'émetteur le carnet vivant : sans carnet relu, ``ExitBookError``, que l'émetteur journalise
sans retenir la sortie.

**Identité.** Le courtier lu est celui du compte annoncé : la composition donne un courtier, un émetteur et un envoi
par compte. Les journaux ne portent que le compte, le ticket, des codes et des types d'erreur.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Protocol
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from traderia.control.exit_book import ExitBook, ExitBookError
from traderia.control.exit_issuance import ExitRefusal, ExitRefusedError, ExitRequest
from traderia.control.exits import (
    CommandReading,
    ExitDuty,
    ExitStep,
    IssuedExit,
    PositionsReading,
    ReadCommand,
    next_step,
)
from traderia.control.position_identity import AmbiguousPositionError, PositionNumbers, numbers_of, the_one
from traderia.control_service.exit_alerts import ExitAlerts, WaitCause
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.loop import DueExit
from traderia.core.contracts import ManagementCommand, SymbolSpec
from traderia.core.contracts.enums import CommandStatus, ManagementAction, ManagementReason
from traderia.core.ports import BrokerOrder, BrokerPosition, Clock
from traderia.core.signing import SignatureError
from traderia.mt5.errors import TERMINAL_ERRORS, UnknownOrder, UnknownOrdersError
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.mt5.rate_limit import BudgetJournalError
from traderia.observability.logging import get_logger
from traderia.runtime.broker import _READ_ERRORS
from traderia.storage.db.budget import SharedBudgetUnavailableError
from traderia.storage.db.command_journal import CommandJournalError, _sqlstate
from traderia.storage.db.records import RecordIntegrityError

_log = get_logger(__name__)

_SIGNING_ERRORS: tuple[type[Exception], ...] = (SignatureError, ValidationError, SQLAlchemyError, RecordIntegrityError)
"""Rien n'est signé ni écrit : la sortie reste due, et les autres continuent. Tout autre défaut remonte."""

_LEFT: Final = frozenset(
    {CommandStatus.SENT, CommandStatus.FILLED, CommandStatus.PARTIALLY_FILLED, CommandStatus.UNKNOWN}
)
"""La fermeture est partie, ou a pu partir."""

_NEVER_LEFT: Final = frozenset(
    {
        CommandStatus.PENDING,
        CommandStatus.REJECTED,
        CommandStatus.EXPIRED,
        CommandStatus.CANCELLED,
        CommandStatus.FAILED,
    }
)
"""Rien n'a été exécuté, de façon certaine : ce n'est pas une issue à attendre."""

_WILL_BE_POSITIONS: Final = frozenset({UnknownOrder.STOP_LIMIT, UnknownOrder.CHANGING})
"""Ordres inconnus dont le numéro sera celui de leur position. Pour les autres, rien ne le dit : le doute reste."""

_TOO_SLOW: Final = frozenset({"57014", "55P03"})  # délai d'une requête, délai d'un verrou
_QUOTA_JOURNALS: Final = (SharedBudgetUnavailableError, BudgetJournalError)  # le quota partagé vit en base

type _Try = tuple[bool, WaitCause | None]
"""Ce que ``act`` rend, et pourquoi rien n'est parti ; ``None`` : une fermeture est partie."""


def _base_cause(error: Exception) -> WaitCause:
    """Une base qui coupe la requête trop longue répond encore ; toute autre erreur la dit injoignable."""
    inner = error.__cause__ if isinstance(error, (CommandJournalError, *_QUOTA_JOURNALS)) else error
    slow = isinstance(inner, DBAPIError) and _sqlstate(inner) in _TOO_SLOW
    return WaitCause.BASE_SLOW if slow else WaitCause.BASE_DOWN


def broker_cause(error: Exception) -> WaitCause:
    """Pourquoi un appel au courtier n'a pas eu lieu. Un quota que la base refuse d'écrire est une panne de la base :
    dite « courtier », elle ne compterait pas dans la durée au bout de laquelle le compte se ferme."""
    if isinstance(error, _QUOTA_JOURNALS):
        return _base_cause(error)
    return WaitCause.QUOTA_BUSY if isinstance(error, QuotaBusyError) else WaitCause.BROKER_DOWN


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
        alerts: ExitAlerts | None = None,
        price_ready: Callable[[str], bool] | None = None,
        room: Callable[[], bool] | None = None,
        under_the_stop: Callable[[], ExitIssuing | None] | None = None,
        lease_ready: Callable[[], bool] | None = None,
        brief: Callable[[], AbstractContextManager[None]] = nullcontext,
    ) -> None:
        """``room`` : ``SendQuota.room``, une place est libre dans le quota. Faux : rien ne se signe, donc aucun échec
        ne compte, et la sortie repart au passage où une place se libère.

        ``under_the_stop`` : l'émetteur qui cite l'arrêt d'urgence (``ExitIssuer.citing``), relu à chaque fermeture ;
        ``None`` : arrêt levé, ou copie pas encore confirmée. Absent, l'émetteur ordinaire refuse ce motif.

        ``lease_ready`` : ``LeaseInHand.ready``, le bail est prouvé assez récemment pour lire et pour qu'une commande
        parte. Absent, un passage trop long signe une fermeture qui ne part pas.

        ``brief`` : ``QuotaPatience.brief``, exigé d'un vrai terminal. Absent, un quota plein ferait dormir la fermeture
        jusqu'à une minute, pour la seule liste des ordres."""
        self._ref = account_ref
        self._recovery = recovery
        self._broker = broker
        self._spec = spec
        self._issuer = issuer
        self._send = send
        self._read = read
        self._clock = clock
        self._alerts = alerts
        self._price_ready = price_ready
        self._room = room
        self._under_the_stop = under_the_stop
        self._lease_ready = lease_ready
        self._brief = brief

    def act(self, due: DueExit) -> bool:
        """``False`` : rien n'a été signé alors qu'il le fallait peut-être ; la sortie reste due."""
        return self.attempt(due)[0]

    def attempt(self, due: DueExit) -> tuple[bool, WaitCause | None]:
        """Le même pas, avec la raison pour laquelle rien n'est parti ; ``None`` : une fermeture est partie."""
        done, cause = self._act(due)
        key = due.alert_key
        if self._alerts is not None and key is not None:
            if cause is None:
                self._alerts.left(key)
            else:
                self._alerts.held_back(key, cause)
        return done, cause

    def _act(self, due: DueExit) -> _Try:
        book = self._recovery.book
        ticket = due.position_ticket
        if book is None or ticket is None:  # une annulation d'ordre ne vient pas du carnet
            return False, WaitCause.BASE_DOWN
        named = due.position_identifier
        duty = next(
            (
                d
                for d in book.open_duties(self._ref)
                if d.position_ticket == ticket and named in {None, d.position_identifier}
            ),
            None,
        )
        if duty is None:
            return True, WaitCause.OTHER
        targets = self._no_lease() or self._targets()
        return (False, targets) if isinstance(targets, WaitCause) else self._follow(book, duty, targets)

    def _follow(self, book: ExitBook, duty: ExitDuty, targets: _Targets) -> _Try:
        """Suit l'avis sur cette lecture ; signe et envoie au plus une fermeture."""
        ticket = duty.position_ticket
        step = self._advised(duty, targets)
        if isinstance(step, WaitCause) and step is not WaitCause.NEXT_TRY:
            return False, step
        numbers = targets.reading.numbers
        book.learn(self._ref, numbers, orders=targets.waiting)
        if isinstance(step, WaitCause):
            return True, step
        if step is not ExitStep.ISSUE:
            doubtful = step is ExitStep.DONE and book.doubtful(
                self._ref, ticket, numbers, identifier=duty.position_identifier
            )
            return True, WaitCause.POSITION_DOUBT if doubtful else WaitCause.PREVIOUS_UNSETTLED
        try:
            held = the_one(duty.numbers, targets.positions, duty.position_identifier)
        except AmbiguousPositionError:
            _log.critical("runtime.exit_target_ambiguous", account_ref=self._ref, position_ticket=ticket)
            return False, WaitCause.POSITION_DOUBT
        return (False, WaitCause.OTHER) if held is None else self._closed(book, duty, held, targets)

    def _advised(self, duty: ExitDuty, targets: _Targets) -> ExitStep | WaitCause:
        """L'avis du suivi ; une cause d'attente si une commande précédente est illisible, ou si la dernière n'est pas
        partie et que la suivante attend son heure : rien ne se signe."""
        seen: list[CommandReading | None] = []

        def read(command_id: UUID) -> CommandReading | None:
            seen.append(self._read(command_id))
            return seen[-1]

        try:
            advice = next_step(duty, positions=targets.reading, read=read, now=self._clock.now())
        except CommandJournalError as error:
            _log.critical(
                "runtime.exit_command_unread",
                account_ref=self._ref,
                position_ticket=duty.position_ticket,
                error_type=type(error).__name__,
            )
            return _base_cause(error)
        if advice.alert:
            _log.critical(
                "runtime.exit_advice_alert",
                account_ref=self._ref,
                position_ticket=duty.position_ticket,
                step=advice.step.value,
            )
        last = next(iter(seen), None)  # ``next_step`` lit d'abord la dernière commande
        waiting = advice.step is ExitStep.WAIT and bool(seen)
        return WaitCause.NEXT_TRY if waiting and (last is None or last.status in _NEVER_LEFT) else advice.step

    def _closed(self, book: ExitBook, duty: ExitDuty, held: BrokerPosition, targets: _Targets) -> _Try:
        """Demande, signe et envoie une fermeture entière de cette position ; ``False`` si rien n'a été signé."""
        reasons = book.reasons(self._ref, duty.position_ticket, identifier=duty.position_identifier)
        others = [r for r in reasons if r is not ManagementReason.KILL_SWITCH]
        request = ExitRequest(
            account_ref=self._ref,
            reason=next(iter(others), duty.reason),
            action=ManagementAction.CLOSE,
            position_ticket=held.ticket,
        )
        command = self._signed(request, targets, held)
        if isinstance(command, WaitCause):
            unsettled = command is WaitCause.PREVIOUS_UNSETTLED
            doubt = unsettled and book.may_be(self._ref, numbers_of(held), targets.reading.numbers)
            return False, WaitCause.POSITION_DOUBT if doubt else command
        status = self._send(command)
        if isinstance(status, WaitCause):  # refusée chez nous, ou marché fermé (``xm_sending``)
            return False, status
        if status in _LEFT:
            return True, None
        return True, WaitCause.BASE_DOWN if status is None else WaitCause.OTHER

    def _no_lease(self) -> WaitCause | None:
        """``None`` : le bail est prouvé, ou personne ne le demande ici."""
        return None if self._lease_ready is None or self._lease_ready() else WaitCause.BASE_SLOW

    def _no_price(self, held: BrokerPosition) -> WaitCause | None:
        """``None`` : le prix est prêt, ou personne ne le demande ici."""
        try:
            ready = self._price_ready is None or self._price_ready(held.symbol)
        except _READ_ERRORS as error:
            _log.warning(
                "runtime.exit_price_unread",
                account_ref=self._ref,
                position_ticket=held.ticket,
                error_type=type(error).__name__,
            )
            return broker_cause(error)
        return None if ready else WaitCause.NO_PRICE

    def _no_room(self, held: BrokerPosition) -> WaitCause | None:
        """``None`` : une place est libre, ou personne ne le demande ici."""
        try:
            free = self._room is None or self._room()
        except _READ_ERRORS as error:
            _log.warning(
                "runtime.exit_room_unread",
                account_ref=self._ref,
                position_ticket=held.ticket,
                error_type=type(error).__name__,
            )
            return broker_cause(error)
        return None if free else WaitCause.QUOTA_BUSY

    def _targets(self) -> _Targets | WaitCause:
        """Une lecture : positions, puis ordres en attente ; son début vaut ``positions_as_of``."""
        started = self._clock.now()
        try:
            positions = self._broker.positions()
            orders, waiting = self._pending()
        except _READ_ERRORS as error:
            _log.warning("runtime.exit_target_unread", account_ref=self._ref, error_type=type(error).__name__)
            return broker_cause(error)
        reading = PositionsReading(
            at=started,
            tickets=frozenset(position.ticket for position in positions),
            numbers=frozenset(numbers_of(position) for position in positions),
        )
        return _Targets(reading=reading, positions=positions, orders=orders, waiting=waiting)

    def _pending(self) -> tuple[tuple[BrokerOrder, ...], frozenset[int]]:
        """Les ordres lus, et les numéros que le carnet retient. Une liste absente rend les deux vides : la fermeture
        n'en tire rien, et le carnet ne retient alors rien de neuf. Une panne plus large que la liste remonte."""
        unknown: Mapping[int, UnknownOrder] = {}
        try:
            with self._brief():
                orders = self._broker.open_orders()
        except TERMINAL_ERRORS:  # le quota partagé aussi : la base qui le refuse ne laisserait rien signer
            raise
        except _READ_ERRORS as error:
            _log.warning("runtime.exit_orders_unread", account_ref=self._ref, error_type=type(error).__name__)
            orders = ()
            if isinstance(error, UnknownOrdersError):
                orders, unknown = error.readable, error.unknown
        later = {ticket for ticket, why in unknown.items() if why in _WILL_BE_POSITIONS}
        return orders, frozenset(order.ticket for order in orders) | later

    def _signed(self, request: ExitRequest, targets: _Targets, held: BrokerPosition) -> ManagementCommand | WaitCause:
        unready = self._no_price(held) or self._no_room(held)
        if unready is not None:
            return unready
        emergency = self._under_the_stop if request.reason is ManagementReason.KILL_SWITCH else None
        issuer = self._issuer if emergency is None else emergency()  # relu après le prix, juste avant de signer
        if issuer is None:
            _log.critical("runtime.exit_waits_for_the_stop", account_ref=self._ref, position_ticket=held.ticket)
            return WaitCause.OTHER
        try:
            spec = self._spec(held.symbol)  # absente : l'émetteur refuse
            return self._no_lease() or issuer.issue(  # le bail en dernier : ce qui précède a pu durer
                request,
                positions=targets.positions,
                orders=targets.orders,
                spec=spec,
                positions_as_of=targets.reading.at,
                now=self._clock.now(),
            )
        except ExitRefusedError as refused:
            _log.warning(
                "runtime.exit_not_signed", account_ref=self._ref, position_ticket=held.ticket, code=refused.code.value
            )
            previous = refused.code is ExitRefusal.PREVIOUS_UNSETTLED
            return WaitCause.PREVIOUS_UNSETTLED if previous else WaitCause.OTHER
        except _READ_ERRORS + _SIGNING_ERRORS as error:
            busy = isinstance(error, QuotaBusyError)  # caractéristiques du symbole : rien n'est en panne
            tell = _log.warning if busy else _log.critical
            tell(
                "runtime.exit_signing_failed",
                account_ref=self._ref,
                position_ticket=held.ticket,
                error_type=type(error).__name__,
            )
            if busy:
                return WaitCause.QUOTA_BUSY
            return _base_cause(error) if isinstance(error, SQLAlchemyError) else WaitCause.OTHER


@dataclass(frozen=True, slots=True, kw_only=True)
class _Targets:
    reading: PositionsReading
    positions: tuple[BrokerPosition, ...]
    orders: tuple[BrokerOrder, ...]  # ceux qui ont pu se lire ; vide ne veut pas dire « aucun »
    waiting: frozenset[int]  # numéros d'ordres en attente, qui seront ceux de leurs positions


__all__ = ["BookNoter", "ExitBroker", "ExitIssuing", "SignedExitSender"]
