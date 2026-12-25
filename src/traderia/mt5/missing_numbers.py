"""Entrées exécutées sans numéro d'ordre : le retrouver chez le courtier (second des deux points avant XM).

L'issue d'une entrée et son numéro s'écrivent ensemble (``outcome_reports``). Il ne devrait donc rien rester à chercher
ici : c'est un filet, au démarrage puis pendant un doute, pour une issue écrite seule après un compte rendu mal formé.

- **Une preuve entière, ou rien** : un seul ordre, notre commentaire, et le même symbole, le même sens, le même volume
  et le même stop ; ses transactions nomment sa position (``outcome_reports.traced``). Le seul commentaire ne suffit
  jamais. Un ordre lu **sans stop** n'a pas le même stop.
- **L'issue écrite ne change pas** : un courtier qui dit autre chose est un doute.
- **Jamais un numéro déjà rattaché** à une autre entrée : la base le refuse.
- **Une seule lecture du compte** pour toutes les entrées, au rythme de ``ProofSchedule``. Elle tourne dans le fil des
  sorties : elle n'attend jamais le quota plus longtemps que ``brief`` ne le permet.
- **Une entrée en échec n'en cache aucune autre** : chacune est jugée, et celles qui restent se disent au journal, même
  si le courtier n'a pas répondu.

Une entrée sans numéro retient les entrées du compte, sans limite de temps. Elle ne retient aucune sortie de plus.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import Enum, auto
from functools import partial
from typing import Final, Protocol
from uuid import UUID

from traderia.control.proof_schedule import ProofSchedule
from traderia.core.contracts import ExecutionReport, OrderCommand
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import BrokerDeal, BrokerError, BrokerOrder, BrokerPosition
from traderia.observability.logging import get_logger

from .outcome_reports import OutcomeReports, traced
from .quota_patience import QuotaBusyError, ReadsMade
from .reconcile import ReconcileQuery, ReconcileResult, ReconcileStatus, TradeHistoryReader, reconcile

_log = get_logger(__name__)

_AFTER_SENT: Final = frozenset({CommandStatus.SENT, CommandStatus.FILLED, CommandStatus.PARTIALLY_FILLED})
_MAY_STILL_COME: Final = frozenset({ReconcileStatus.INCOMPLETE, ReconcileStatus.NO_TRACE})
_UNREAD: Final = (BrokerError, ValueError)


class ExecutedEntry(Protocol):
    @property
    def command(self) -> OrderCommand: ...
    @property
    def status(self) -> CommandStatus: ...


class NumberStore(Protocol):
    def executed_without_number(self) -> Sequence[ExecutedEntry]: ...

    def attach_number(self, report: ExecutionReport) -> bool:
        """``False`` : ce numéro est à une autre entrée du compte, ou celle-ci en a déjà un autre."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class NumberSearch:
    left: frozenset[UUID]  # entrées encore sans numéro : elles retiennent les entrées du compte
    whole: bool  # faux : le courtier n'a pas été lu, ou un numéro prouvé n'a pas pu s'écrire


class _Found(Enum):
    ATTACHED = auto()
    NOT_YET = auto()  # l'historique peut encore arriver
    DOUBT = auto()  # lu en entier : ce n'est pas une preuve
    UNWRITTEN = auto()


@dataclass(frozen=True, slots=True)
class _Reading:
    """Les quatre lectures d'une réconciliation, faites une fois. La période couvre toutes les entrées cherchées : un
    ordre de plus ne peut qu'ajouter un doute."""

    held: tuple[BrokerPosition, ...]
    waiting: tuple[BrokerOrder, ...]
    ended: tuple[BrokerOrder, ...]
    deals: tuple[BrokerDeal, ...]

    @classmethod
    def of(cls, broker: TradeHistoryReader, queries: Iterable[ReconcileQuery], reads: ReadsMade) -> _Reading:
        asked = tuple(queries)
        start, end = min(one.window_start for one in asked), max(one.window_end for one in asked)
        return cls(
            held=reads(broker.positions),
            waiting=reads(broker.open_orders),
            ended=reads(partial(broker.history_orders, start, end)),
            deals=reads(partial(broker.history_deals, start, end)),
        )

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        return _of(self.held, symbol=symbol, magic=magic, comment=comment)

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        return _of(self.waiting, symbol=symbol, magic=magic, comment=comment)

    def history_orders(
        self, start: int, end: int, *, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        return _of(self.ended, magic=magic, comment=comment)

    def history_deals(
        self,
        start: int,
        end: int,
        *,
        magic: int | None = None,
        comment: str | None = None,
        position_ticket: int | None = None,
    ) -> tuple[BrokerDeal, ...]:
        return _of(self.deals, magic=magic, comment=comment, position_ticket=position_ticket)


class MissingNumbers:
    """``query`` : la période et les attributs d'une entrée, comme pour réconcilier une issue inconnue ; ``None`` si
    elle ne se réconcilie pas. ``brief`` : ``QuotaPatience.brief``. ``unwritten`` : les erreurs connues d'une écriture
    en base ; toute autre erreur est un défaut, et remonte."""

    def __init__(
        self,
        store: NumberStore,
        broker: TradeHistoryReader,
        *,
        query: Callable[[OrderCommand], ReconcileQuery | None],
        reports: OutcomeReports,
        schedule: ProofSchedule,
        brief: Callable[[], AbstractContextManager[None]],
        unwritten: tuple[type[Exception], ...],
    ) -> None:
        self._store = store
        self._broker = broker
        self._query = query
        self._reports = reports
        self._schedule = schedule
        self._brief = brief
        self._unwritten = unwritten
        self._last = NumberSearch(left=frozenset(), whole=False)
        self._told = self._last

    def run(self) -> NumberSearch:
        """À chaque passage qui en a besoin : la base se relit toujours, le courtier seulement quand c'est dû. Une liste
        illisible en base remonte : rien n'est alors connu."""
        entries = {entry.command.command_id: entry for entry in self._store.executed_without_number()}
        sought = frozenset(entries)
        if sought and not self._schedule.due(sought):
            return self._last
        self._last = self._search(sought, entries) if sought else NumberSearch(left=sought, whole=True)
        read_now = self._last.whole and not self._told.whole
        if self._last.left - self._told.left or (self._last.left and read_now):
            _log.critical(
                "missing_numbers.not_found",
                command_ids=sorted(str(command_id) for command_id in self._last.left),
                broker_read=self._last.whole,
            )
        self._told = self._last
        return self._last

    def _search(self, sought: frozenset[UUID], entries: Mapping[UUID, ExecutedEntry]) -> NumberSearch:
        queries = {command_id: _whole_query(self._query(entry.command)) for command_id, entry in entries.items()}
        asked = {command_id: query for command_id, query in queries.items() if query is not None}
        reads = ReadsMade()
        try:
            with self._brief():
                reading = _Reading.of(self._broker, asked.values(), reads) if asked else None
        except QuotaBusyError:
            if reads.some:
                self._schedule.failed(sought)
            return NumberSearch(left=sought, whole=False)
        except _UNREAD as error:
            _log.warning("missing_numbers.broker_unread", error_type=type(error).__name__)
            self._schedule.failed(sought)
            return NumberSearch(left=sought, whole=False)
        found = dict.fromkeys(sought, _Found.DOUBT)
        if reading is not None:
            found |= {command_id: self._one(entries[command_id], query, reading) for command_id, query in asked.items()}
        answers = frozenset(found.values())
        if answers & {_Found.NOT_YET, _Found.UNWRITTEN}:
            self._schedule.failed(sought)
        else:
            self._schedule.read(sought)
        return NumberSearch(
            left=frozenset(command_id for command_id, answer in found.items() if answer is not _Found.ATTACHED),
            whole=_Found.UNWRITTEN not in answers,
        )

    def _one(self, entry: ExecutedEntry, query: ReconcileQuery, reading: _Reading) -> _Found:
        seen = traced(reconcile(reading, query))
        if seen.status in _MAY_STILL_COME:
            return _Found.NOT_YET
        if not _same_stop(entry.command, seen):
            return _Found.DOUBT
        outcome = self._reports.found(entry.command, seen)
        if outcome.report is None or not _agree(entry.status, outcome.status):
            return _Found.DOUBT
        try:
            if not self._store.attach_number(outcome.report):
                return _Found.DOUBT
        except self._unwritten as error:
            _log.error(
                "missing_numbers.not_written",
                command_id=str(entry.command.command_id),
                error_type=type(error).__name__,
            )
            return _Found.UNWRITTEN
        _log.warning("missing_numbers.found", command_id=str(entry.command.command_id))
        return _Found.ATTACHED


def _whole_query(query: ReconcileQuery | None) -> ReconcileQuery | None:
    """Sans sens ou sans stop, la question ne compare pas tout : elle ne se pose pas."""
    return None if query is None or query.order_type is None or query.stop_loss is None else query


def _same_stop(command: OrderCommand, seen: ReconcileResult) -> bool:
    """``reconcile`` ne compare le stop que si l'ordre en porte un."""
    return all(one.order is not None and one.order.stop_loss == command.stop_loss for one in seen.matched)


def _agree(written: CommandStatus, seen: CommandStatus) -> bool:
    """Un ordre seulement accepté a pu s'exécuter depuis."""
    return seen is written or (written is CommandStatus.SENT and seen in _AFTER_SENT)


def _of[T](read: tuple[T, ...], **wanted: object) -> tuple[T, ...]:
    """Le même filtre que le port : ``None`` ne filtre rien."""
    asked = {name: value for name, value in wanted.items() if value is not None}
    return tuple(one for one in read if all(getattr(one, name) == value for name, value in asked.items()))


__all__ = ["ExecutedEntry", "MissingNumbers", "NumberSearch", "NumberStore"]
