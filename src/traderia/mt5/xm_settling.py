"""Issues inconnues d'un compte XM : ce qu'on demande au courtier, et ce qu'on en fait (ADR 0058, § 7 et 9).

Même règle que la session simulée (``simulation_settling``) : on relit, on écrit au journal, puis seulement on libère
le registre ; les sorties d'abord. Rien n'est jamais renvoyé, et une absence de trace ne prouve jamais que rien n'est
parti. Cinq choses changent sur XM :

- **La période se demande à l'heure du serveur.** L'écart connu sert, avec une heure de marge : il a pu changer depuis
  l'envoi (heure d'été). Écart en doute, par exemple marché fermé : la période couvre tous les écarts possibles. Un
  ordre de plus ne peut qu'ajouter un doute, et une fermeture sans réponse n'attend pas la réouverture pour se prouver.
  La période finit peu après l'échéance de la commande, même relue des jours plus tard : rien ne part après elle, et un
  stop touché ailleurs entre-temps ajouterait un doute pour rien.
- **La liste d'avant l'envoi** vient du journal, telle quelle. Absente, elle reste absente : une liste vide dirait que
  rien n'était ouvert.
- **La position qu'une fermeture vise** vient de la commande signée et de la base (``tia.position_tickets``), jamais
  d'une lecture d'aujourd'hui : la position a pu disparaître. L'émetteur écrit un ticket changé avec la signature ; un
  ticket sans trace est donc aussi l'identifiant. Un stop touché sur une autre position ne fait plus douter.
- **Une entrée qui reste sans réponse se relit de moins en moins souvent** (``proof_schedule``) : le quota d'historique
  n'a pas de réserve pour les sorties. De même si le journal et le courtier se contredisent. Une fermeture se relit à
  chaque passage, car elle retient la suivante.
- **Une commande en échec ne cache pas les autres** (``OutcomesRead``) : une fermeture relue, même sans preuve, compte
  comme relue. Un quota occupé n'est pas notre panne : la fermeture qu'il retient compte aussi comme relue.
- **Chacune son tour.** Un passage n'attend le quota que deux secondes, soit deux ou trois fermetures relues. Celles que
  le quota a retenues passent donc les premières au passage suivant ; sinon la troisième ne serait jamais relue tant que
  les deux premières restent sans réponse. Les entrées suivent la même règle entre elles.
- **Une entrée n'attend pas sans fin derrière les fermetures.** Trois fermetures sans réponse prennent toutes les
  places, à chaque passage. L'entrée que le quota retient depuis une minute passe alors devant elles, une seule par
  passage, et jamais à deux passages de suite : à elle seule, elle peut user toute l'attente permise. Si le quota lui
  manque quand même, elle attend de nouveau une minute : elle a pu user une lecture pour rien.
- **Une fermeture dont le texte signé ne se lit plus** (``WithoutText``). Si ce programme la cherchait déjà quand le
  texte s'est abîmé, sa question est encore au registre, volume compris : rien ne change. Sinon, son issue se cherche
  avec ce que la base et le courtier disent encore (``lost_closes``). Une entrée dans ce cas reste sans issue.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from typing import Final, Protocol
from uuid import UUID

from traderia.control.proof_schedule import ProofSchedule
from traderia.core.contracts import OrderCommand
from traderia.core.contracts.enums import CommandStatus, ManagementAction, OrderType, Side
from traderia.core.ports import BrokerOrderType, Clock
from traderia.observability.logging import get_logger

from .dispatch import TRANSITIONS, Command, settled_status
from .outcome_reports import traced_for
from .position_numbers import RecordedNumbers
from .quota_patience import QuotaBusyError
from .reconcile import (
    Outstanding,
    OutstandingBook,
    ReconcileQuery,
    ReconcileResult,
    ReconcileStatus,
    TradeHistoryReader,
    reconcile,
    settles,
)

_log = get_logger(__name__)
_MARKET: Final = {Side.BUY: BrokerOrderType.BUY, Side.SELL: BrokerOrderType.SELL}
_MAY_STILL_COME: Final = frozenset({ReconcileStatus.INCOMPLETE, ReconcileStatus.NO_TRACE})

OFFSET_MARGIN: Final = timedelta(hours=1)  # changement d'heure entre l'envoi et la relecture ; réponse tardive
NOT_READ: Final = "NOT_READ"
FARTHEST_WEST: Final = timedelta(hours=-12)
FARTHEST_EAST: Final = timedelta(hours=14)
HELD_TOO_LONG: Final = timedelta(minutes=1)  # une entrée due que le quota retient depuis ce temps passe devant


class XmQueries:
    """La question à poser pour une commande ; ``None`` si elle n'exécute rien elle-même. Sert aussi à retrouver un
    numéro d'ordre manquant (``missing_numbers``)."""

    def __init__(
        self,
        *,
        numbers_before: Callable[[Iterable[UUID]], Mapping[UUID, frozenset[int] | None]],
        recorded: RecordedNumbers,
        server_offset: Callable[[], int | None],
        clock_skew: timedelta,
    ) -> None:
        """``numbers_before`` : ``PgCommandJournal.numbers_before``. ``recorded`` : ``PgRecordedNumbers`` ; en
        échec, l'erreur remonte et la fermeture se relit au passage suivant. ``server_offset`` : secondes de l'heure du
        serveur en avance sur l'UTC, ``None`` si elle est en doute."""
        self._numbers_before = numbers_before
        self._recorded = recorded
        self._server_offset = server_offset
        self._skew = clock_skew

    def __call__(self, command: Command) -> ReconcileQuery | None:
        if isinstance(command, OrderCommand):
            if command.order_type is not OrderType.MARKET:
                return None
            volume, kind, stop = command.volume_lots, _MARKET[command.side], command.stop_loss
            before = self._numbers_before((command.command_id,)).get(command.command_id)
            identifiers = None
        else:
            closed = {
                ManagementAction.CLOSE: command.position_volume_lots,
                ManagementAction.PARTIAL_CLOSE: command.close_volume_lots,
            }.get(command.action)
            if closed is None or command.position_ticket is None:
                return None
            volume, kind, stop, before = closed, None, None, None
            identifiers = self._identifiers(command.account_ref, command.position_ticket)
        start, end = self._window(command)
        return ReconcileQuery(
            comment=command.comment,
            magic=command.magic,
            symbol=command.symbol,
            volume=volume,
            window_start=start,
            window_end=end,
            order_type=kind,
            stop_loss=stop,
            tickets_before=before,
            position_identifiers=identifiers,
        )

    def _identifiers(self, account_ref: str, ticket: int) -> frozenset[int]:
        """Le ticket signé en fait partie : sans trace d'un changement, il est l'identifiant."""
        pairs = self._recorded(account_ref, frozenset({ticket}))
        return frozenset({ticket} | {identifier for one, identifier in pairs if one == ticket})

    def _window(self, command: Command) -> tuple[int, int]:
        """À l'heure du serveur, en secondes : [début, fin)."""
        return server_window(command.created_at - self._skew, command.expires_at + self._skew, self._server_offset())


def server_window(begin: datetime, end: datetime, offset: int | None) -> tuple[int, int]:
    """[début, fin) à l'heure du serveur, en secondes. ``offset`` : son avance sur l'UTC. ``None``, elle est en doute :
    la période couvre alors tous les écarts possibles."""
    if offset is None:
        return _seconds(begin + FARTHEST_WEST), _seconds(end + FARTHEST_EAST) + 1
    shift = timedelta(seconds=offset)
    return _seconds(begin + shift - OFFSET_MARGIN), _seconds(end + shift + OFFSET_MARGIN) + 1


class LostSearch(Protocol):
    """``lost_closes.LostCloses``."""

    def due(self, command_id: UUID) -> bool: ...

    def search(self, broker: TradeHistoryReader, command_id: UUID) -> ReconcileResult | None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class WithoutText:
    """Pour une fermeture dont le texte signé ne se lit plus. ``settle`` : ``Dispatcher.settle_without_text``."""

    lost: LostSearch
    settle: Callable[[UUID, ReconcileResult, bool], CommandStatus]


@dataclass(frozen=True, slots=True, kw_only=True)
class OutcomesRead:
    settled: bool  # aucune commande sans issue prouvée
    unread: frozenset[UUID] = frozenset()
    """Fermetures pas relues à ce passage, par notre faute, et commandes dont rien ne dit si c'en sont."""

    failures: tuple[Exception, ...] = ()
    """Les erreurs mises de côté, sauf un quota qui a manqué. À lever par l'appelant, la plus grave d'abord."""

    unproven: tuple[str, ...] = ()
    """La sorte de chaque commande encore sans issue prouvée, pour l'alerte : ``ENTRY``, une action de gestion, ou
    ``NOT_READ`` si la commande n'a pas été relue. Vide si et seulement si ``settled``."""


@dataclass(frozen=True, slots=True, kw_only=True)
class XmOutcomes:
    """``unsettled`` : commandes du compte sans issue certaine, telles que le journal les rend ; ``status`` relit au
    journal l'état d'une seule ; ``command`` relit une commande signée ; ``settle`` écrit l'issue
    (``Dispatcher.settle``)."""

    account_ref: str
    unsettled: Callable[[str], Mapping[UUID, CommandStatus | None]]
    status: Callable[[UUID], CommandStatus | None]
    command: Callable[[UUID], Command | None]
    query: Callable[[Command], ReconcileQuery | None]
    settle: Callable[[Command, ReconcileResult], CommandStatus]
    broker: TradeHistoryReader
    outstanding: OutstandingBook
    schedule: ProofSchedule
    clock: Clock
    without_text: WithoutText | None = None  # absent : l'issue d'une fermeture abîmée reste inconnue
    _told: set[UUID] = field(default_factory=set, init=False, repr=False)  # déjà dites : aucune question ne les règle
    _asked: dict[UUID, None] = field(default_factory=dict, init=False, repr=False)  # la plus récente à la fin
    _held: dict[UUID, datetime] = field(default_factory=dict, init=False, repr=False)  # retenues par le quota, depuis
    _ahead: set[UUID] = field(default_factory=set, init=False, repr=False)  # celle passée devant au dernier passage

    def run(self) -> OutcomesRead:
        """Lève seulement si le journal ne dit pas quelles commandes attendent."""
        found = self.unsettled(self.account_ref)
        entries = self.outstanding.entries()
        for gone in (set(self._asked) | set(self._held)) - set(found) - {entry.command_id for entry in entries}:
            self._asked.pop(gone, None)
            self._held.pop(gone, None)
        unknown = [command_id for command_id, status in found.items() if status is CommandStatus.UNKNOWN]
        errors: dict[UUID, Exception] = {}
        read = [self._apart(errors, command_id, partial(self._read, command_id)) for command_id in unknown]
        known = [one for one in read if one is not None]
        spaced = {one[0]: partial(self._one, *one) for one in known if isinstance(one[1], OrderCommand)}
        left = [entry for entry in entries if entry.command_id not in found]
        spaced |= {entry.command_id: partial(self._already_written, entry) for entry in left}
        question, first = frozenset(spaced), self._held_too_long(spaced)
        settled: dict[UUID, bool | None] = {}
        if first is not None:
            settled[first] = self._apart(errors, first, spaced.pop(first))
        settled |= {
            one[0]: self._apart(errors, one[0], partial(self._one, *one))
            for one in sorted(known, key=lambda one: self._turn(one[0]))
            if not isinstance(one[1], OrderCommand)
        }
        ours = {key for key, error in errors.items() if key != first and not isinstance(error, QuotaBusyError)}
        unread = frozenset(ours | (set(found) - set(unknown)))  # une commande mise de côté n'est pas relue non plus
        settled |= self._spaced(errors, {key: spaced[key] for key in sorted(spaced, key=self._turn)}, question)
        # ``SENDING`` attend une reconstruction ; une suite abîmée n'a pas d'état : ni l'un ni l'autre n'est réglé ici.
        waiting = (set(found) | question) - {key for key, proven in settled.items() if proven}
        kinds = {key: _kind(command) for key, command in known}
        return OutcomesRead(
            settled=not waiting,
            unread=unread,
            failures=tuple(error for error in errors.values() if not isinstance(error, QuotaBusyError)),
            unproven=tuple(sorted(kinds.get(key, NOT_READ) for key in waiting)),
        )

    def _held_too_long(self, waiting: Iterable[UUID]) -> UUID | None:
        """La plus ancienne. Une heure qui recule ne prolonge pas l'attente : l'entrée passe aussi."""
        if self._ahead:  # ce passage est aux fermetures
            self._ahead.clear()
            return None
        held = [command_id for command_id in waiting if command_id in self._held]
        first = min(held, key=self._held.__getitem__, default=None)
        if first is None or timedelta() <= self.clock.now() - self._held[first] < HELD_TOO_LONG:
            return None
        self._ahead.add(first)
        return first

    def _spaced(
        self, errors: dict[UUID, Exception], asked: Mapping[UUID, Callable[[], bool]], question: frozenset[UUID]
    ) -> dict[UUID, bool | None]:
        """Seulement quand c'est dû. Une commande de plus ou de moins est une question neuve."""
        if not asked or not self.schedule.due(question):
            return dict.fromkeys(asked, False)
        failures = len(errors)
        settled = {command_id: self._apart(errors, command_id, one) for command_id, one in asked.items()}
        may_come = any(
            isinstance(entry.last, ReconcileResult) and entry.last.status in _MAY_STILL_COME
            for entry in self.outstanding.entries()
            if entry.command_id in question
        )
        (self.schedule.failed if may_come or len(errors) > failures else self.schedule.read)(question)
        return settled

    def _turn(self, command_id: UUID) -> int:
        """Jamais demandée : avant toutes les autres. Puis celle dont la dernière réponse est la plus ancienne."""
        return list(self._asked).index(command_id) if command_id in self._asked else -1

    def _ask(self, command_id: UUID, query: ReconcileQuery) -> ReconcileResult:
        return self._in_turn(command_id, partial(reconcile, self.broker, query))

    def _in_turn[T](self, command_id: UUID, read: Callable[[], T]) -> T:
        """Une lecture en échec prend son tour aussi : elle a pu user le quota, et recommencerait à chaque passage. Un
        quota occupé garde son rang."""
        held = False
        try:
            return read()
        except QuotaBusyError:
            held, now = True, self.clock.now()
            self._held[command_id] = now if command_id in self._ahead else self._held.get(command_id, now)
            raise
        finally:
            if not held:
                self._held.pop(command_id, None)
                self._asked.pop(command_id, None)
                self._asked[command_id] = None

    def _apart[T](self, errors: dict[UUID, Exception], command_id: UUID, run: Callable[[], T]) -> T | None:
        """Met une erreur de côté : les autres commandes sont réglées."""
        try:
            return run()
        except Exception as error:  # rendue par ``run``, jamais perdue
            errors[command_id] = error
            _log.error(
                "xm_settling.one_failed",
                account_ref=self.account_ref,
                command_id=str(command_id),
                error_type=type(error).__name__,
            )
            return None

    def _read(self, command_id: UUID) -> tuple[UUID, Command | None]:
        return command_id, self.command(command_id)

    def _one(self, command_id: UUID, command: Command | None) -> bool:
        known = next((entry for entry in self.outstanding.entries() if entry.command_id == command_id), None)
        if command is None:
            return self._without_text(command_id, known)
        query = self.query(command) if known is None else known.query
        if query is None:
            self._tell_once(command_id, read=True)
            return False
        if known is None:
            self.outstanding.open(command_id, query, opened_at=self.clock.now(), stop_move_of=None)
        result = traced_for(command, self._ask(command_id, query))
        if settled_status(result) is not CommandStatus.UNKNOWN:
            self.settle(command, result)
        elif known is not None and _same(known, result):
            return False
        return self.outstanding.record(command_id, result)

    def _without_text(self, command_id: UUID, known: Outstanding | None) -> bool:
        """Le texte signé ne se lit plus, ou la commande manque à la base. ``known`` : la question que ce programme
        posait déjà, tirée du texte quand il se lisait encore."""
        found = None if self.without_text is None else self._sought(command_id, known, self.without_text.lost)
        if self.without_text is None or found is None or settled_status(found) is CommandStatus.UNKNOWN:
            self._tell_once(command_id, read=False)
            return False
        self.without_text.settle(command_id, found, known is None)
        return known is None or self.outstanding.record(command_id, found)

    def _sought(self, command_id: UUID, known: Outstanding | None, lost: LostSearch) -> ReconcileResult | None:
        if known is None:
            due = lost.due(command_id)
            return self._in_turn(command_id, partial(lost.search, self.broker, command_id)) if due else None
        ours = known.query.order_type is None and known.stop_move_of is None  # une fermeture, jamais une entrée
        return self._ask(command_id, known.query) if ours else None

    def _already_written(self, entry: Outstanding) -> bool:
        """Le journal ne garde plus cette commande sans issue. Rien ne s'écrit ici, sauf la sortie du registre."""
        written, result = self.status(entry.command_id), self._ask(entry.command_id, entry.query)
        if written is None or written in TRANSITIONS or not settles(result) or settled_status(result) is not written:
            _log.critical(
                "xm_settling.proofs_disagree",
                account_ref=self.account_ref,
                command_id=str(entry.command_id),
                journal=None if written is None else written.value,
                broker=result.status.value,
            )
            return False
        return self.outstanding.record(entry.command_id, result)

    def _tell_once(self, command_id: UUID, *, read: bool) -> None:
        """Stop déplacé, annulation, ou commande absente de la base : une autre étape la règle, ou le propriétaire."""
        if command_id not in self._told:
            self._told.add(command_id)
            _log.critical(
                "xm_settling.not_reconcilable",
                account_ref=self.account_ref,
                command_id=str(command_id),
                known=read,
            )


def _kind(command: Command | None) -> str:
    if command is None:
        return NOT_READ
    return "ENTRY" if isinstance(command, OrderCommand) else command.action.value


def _seconds(moment: datetime) -> int:
    return int(moment.timestamp())


def _same(known: Outstanding, result: ReconcileResult) -> bool:
    """Même état, mêmes motifs et mêmes numéros d'ordre qu'à la dernière lecture : rien de neuf à consigner."""
    return isinstance(known.last, ReconcileResult) and _facts(known.last) == _facts(result)


def _facts(result: ReconcileResult) -> tuple[ReconcileStatus, tuple[str, ...], frozenset[int]]:
    return result.status, result.reasons, frozenset(candidate.order_ticket for candidate in result.candidates)


__all__ = [
    "FARTHEST_EAST",
    "FARTHEST_WEST",
    "NOT_READ",
    "OFFSET_MARGIN",
    "LostSearch",
    "OutcomesRead",
    "WithoutText",
    "XmOutcomes",
    "XmQueries",
    "server_window",
]
