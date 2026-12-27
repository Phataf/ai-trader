"""L'issue d'une entrée et le numéro d'ordre du courtier, écrits ensemble (ADR 0048, amendement 2, partie A).

Les deux, ou aucun. Une exécution sans numéro n'est pas une issue connue, un compte rendu mal formé ne retient pas
l'issue pour toujours, et une entrée a un seul numéro, comme un numéro une seule entrée. Aucune sortie n'attend.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from itertools import count
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.dispatch_support import (
    Answer,
    Command,
    CrashError,
    World,
    closing,
    entry,
    moving_stop,
    partial_closing,
    pending_entry,
)
from tests.modification_support import no_previous_modification
from tests.simulated_service_support import Bench, MemoryJournal, MemoryLease
from tests.simulation_support import SESSION
from tests.stop_move_release_support import entry_deal, opening
from traderia.core.contracts import ExecutionReport, ManagementCommand
from traderia.core.contracts.enums import CommandStatus, DataOrigin
from traderia.core.ids import order_comment, uuid7
from traderia.core.ports import BrokerDeal, BrokerOrder, BrokerTradeResult, OrderState
from traderia.mt5.dispatch import Dispatcher
from traderia.mt5.fake_broker import Timeout
from traderia.mt5.outcome_reports import (
    DEAL_OF_ANOTHER_POSITION,
    DEAL_WITHOUT_POSITION,
    ORDER_NOT_READ,
    OutcomeReports,
    traced,
    traced_for,
)
from traderia.mt5.reconcile import Candidate, CommentMatch, ReconcileQuery, ReconcileResult, ReconcileStatus
from traderia.runtime.simulated_service import RunningSession
from traderia.runtime.simulated_stores import LeasedAccount, SimulatedStores
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

S = CommandStatus
R = ReconcileStatus


class Journal:
    """Journal du banc, qui garde aussi les comptes rendus. Comme une transaction : l'état et le compte rendu tiennent
    ensemble, même si l'appelant meurt avant de l'apprendre."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.rows: list[ExecutionReport] = []
        self.owners: dict[int, UUID] = {}  # numéros d'ordre déjà rattachés
        self.failure: Exception | None = None

    def move_entry(self, command_id: UUID, before: S, after: S, reason: str, report: ExecutionReport) -> bool:
        if self.failure is not None:
            raise self.failure
        assert report.order_ticket is not None
        others = {number for number, owner in self.owners.items() if owner == command_id} - {report.order_ticket}
        free = not others and self.owners.setdefault(report.order_ticket, command_id) == command_id
        written = len(self.world.moves)
        try:
            self.world.move(command_id, before, after, reason)
        finally:
            if free and len(self.world.moves) > written:
                self.rows.append(report)
        return free


def dispatcher(world: World, journal: Journal) -> Dispatcher:
    return Dispatcher(
        journal=world,
        verify=world.verify,
        prepare=world.prepare,
        entry_doubts=world.entry_doubts,
        stop_move_unknown=world.stop_move_unknown,
        stop_state=world.stop_state,
        clock=world.clock,
        modifications=no_previous_modification(),
        outcomes=OutcomeReports(journal, clock=world.clock, data_origin=DataOrigin.SIMULATED),
    )


class Reply(World):
    """Le courtier exécute, mais sa réponse est changée."""

    def __init__(self, command: Command, answer: Answer = Answer.DONE, **changed: Any) -> None:
        super().__init__(command, answer)
        self._changed = changed

    def _result(self) -> BrokerTradeResult:
        return replace(super()._result(), **self._changed)


def told(logs: Iterable[Mapping[str, Any]]) -> list[object]:
    return [line["event"] for line in logs if line["log_level"] == "critical"]


# --- la réponse du courtier -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("make", "answer", "status"),
    [(entry, Answer.DONE, S.FILLED), (entry, Answer.PARTIAL, S.PARTIALLY_FILLED), (pending_entry, Answer.DONE, S.SENT)],
    ids=["execution", "partielle", "attente"],
)
def test_the_number_is_written_with_the_outcome(make: Callable[[], Command], answer: Answer, status: S) -> None:
    sent = make()
    world = World(sent, answer)
    journal = Journal(world)
    assert dispatcher(world, journal).dispatch(sent) is status
    assert world.moves == [(S.PENDING, S.SENDING), (S.SENDING, status)]
    [row] = journal.rows
    assert (row.command_id, row.account_ref, row.mode) == (sent.command_id, sent.account_ref, sent.mode)
    assert (row.status, row.order_ticket, row.reported_at) == (status, 1, world.now())
    assert row.data_origin is DataOrigin.SIMULATED


def test_a_stop_at_any_moment_leaves_both_or_neither() -> None:
    """Le programme meurt à chaque étape, l'une après l'autre : jamais une issue connue sans son numéro."""
    for crash_at in count(1):
        sent = entry()
        world = World(sent)
        journal = Journal(world)
        world.restart(crash_at)
        try:
            dispatcher(world, journal).dispatch(sent)
        except CrashError:
            assert len(journal.rows) == (world.current is S.FILLED), crash_at
            continue
        assert (world.current, len(journal.rows)) == (S.FILLED, 1)
        assert crash_at > len(world.moves)  # des arrêts ont bien eu lieu
        return


@pytest.mark.parametrize("make", [closing, partial_closing, moving_stop])
def test_no_exit_ever_waits_for_it(make: Callable[[], Command]) -> None:
    sent = make()
    world = World(sent)
    journal = Journal(world)
    journal.failure = OSError("jamais appelé")
    assert dispatcher(world, journal).dispatch(sent) is world.current
    assert (world.sends, journal.rows) == (1, [])


def test_an_exit_without_a_number_keeps_its_known_outcome() -> None:
    sent = closing()
    world = Reply(sent, order_ticket=None)
    assert dispatcher(world, Journal(world)).dispatch(sent) is S.FILLED


@pytest.mark.parametrize("answer", [Answer.REFUSED, Answer.DISCONNECTED, Answer.LOST_EXECUTED, Answer.TIMEOUT_EXECUTED])
def test_an_answer_that_executes_nothing_for_sure_names_no_order(answer: Answer) -> None:
    sent = entry()
    world = World(sent, answer)
    journal = Journal(world)
    assert dispatcher(world, journal).dispatch(sent) is world.current
    assert world.current in (S.REJECTED, S.UNKNOWN)
    assert journal.rows == []


@pytest.mark.parametrize("number", [None, 0])
@pytest.mark.parametrize(
    ("make", "answer"),
    [(entry, Answer.DONE), (entry, Answer.PARTIAL), (pending_entry, Answer.DONE)],
    ids=["execution", "partielle", "attente"],
)
def test_an_execution_without_its_number_is_not_a_known_outcome(
    make: Callable[[], Command], answer: Answer, number: int | None
) -> None:
    """La réconciliation cherchera le numéro ; d'ici là, les entrées restent fermées."""
    sent = make()
    world = Reply(sent, answer, order_ticket=number)
    journal = Journal(world)
    with capture_logs() as logs:
        assert dispatcher(world, journal).dispatch(sent) is S.UNKNOWN
    assert (world.current, world.sends, journal.rows) == (S.UNKNOWN, 1, [])
    assert "sans numéro d'ordre" in world.reasons[-1]
    assert told(logs) == ["outcome_report.number_missing"]


@pytest.mark.parametrize("missing", ["price", "volume"])
def test_an_uncertain_answer_that_names_its_order_keeps_the_number(missing: str) -> None:
    """L'issue reste inconnue, mais la position se reconnaît déjà par son numéro d'ouverture."""
    sent = entry()
    absent: dict[str, Any] = {missing: None}
    world = Reply(sent, **absent)
    journal = Journal(world)
    assert dispatcher(world, journal).dispatch(sent) is S.UNKNOWN
    [row] = journal.rows
    assert (world.current, row.status, row.order_ticket) == (S.UNKNOWN, S.UNKNOWN, 1)


def test_a_malformed_report_is_made_again_by_the_reconciliation() -> None:
    """Un prix nul ne tient pas dans un compte rendu d'exécution. Une issue réglée ne se relit plus : l'écrire seule ici
    perdrait le numéro."""
    sent = entry()
    world = Reply(sent, price=Decimal(0))
    journal = Journal(world)
    the_dispatcher = dispatcher(world, journal)
    with capture_logs() as logs:
        assert the_dispatcher.dispatch(sent) is S.UNKNOWN
    assert (world.current, world.sends, journal.rows) == (S.UNKNOWN, 1, [])
    assert told(logs) == ["outcome_report.malformed"]
    assert the_dispatcher.settle(sent, found(R.FILLED, candidate(1))) is S.FILLED
    [row] = journal.rows
    assert (row.order_ticket, row.status) == (1, S.FILLED)


def test_a_number_is_never_attached_to_two_entries() -> None:
    """L'issue s'écrit, le numéro reste à la première : la position sera inconnue, donc retenue."""
    sent, first = entry(), uuid7()
    world = World(sent)
    journal = Journal(world)
    journal.owners[1] = first
    with capture_logs() as logs:
        assert dispatcher(world, journal).dispatch(sent) is S.FILLED
    assert (world.current, journal.rows, journal.owners) == (S.FILLED, [], {1: first})
    assert told(logs) == ["outcome_report.number_refused"]


def test_a_failed_writing_goes_up_and_writes_neither() -> None:
    sent = entry()
    world = World(sent)
    journal = Journal(world)
    journal.failure = OSError("base perdue")
    with pytest.raises(OSError, match="base perdue"):
        dispatcher(world, journal).dispatch(sent)
    assert (world.current, world.sends, journal.rows) == (S.SENDING, 1, [])


# --- la réconciliation ------------------------------------------------------------------------------------------------


def candidate(order: int, *, read: bool = True, deals: tuple[BrokerDeal, ...] | None = None) -> Candidate:
    return Candidate(
        order_ticket=order,
        order=opening(order) if read else None,
        deals=(entry_deal(order),) if deals is None else deals,
        position=None,
        comment_match=CommentMatch.EXACT,
        evidence=(),
        conflicts=(),
        confidence=None,
    )


def found(status: R, *matched: Candidate, final: bool = True, reasons: tuple[str, ...] = ()) -> ReconcileResult:
    volume = opening(1).volume_initial
    query = ReconcileQuery(
        comment=order_comment(uuid7()), magic=0, symbol="", volume=volume, window_start=0, window_end=60
    )
    return ReconcileResult(status, query, matched=matched, reasons=reasons, filled_volume=volume, final=final)


WHOLE = found(R.FILLED, candidate(7))
WITHOUT_ORDER = found(R.FILLED, candidate(7, read=False), final=False, reasons=(ORDER_NOT_READ,))
ELSEWHERE = found(R.FILLED, candidate(7, deals=(entry_deal(7, position_ticket=8),)))
NOWHERE = found(R.FILLED, candidate(7, deals=(entry_deal(7, position_ticket=None),)))


def settled(result: ReconcileResult | R, make: Callable[[], Command] = entry) -> tuple[S, Journal]:
    sent = make()
    world = World(sent, status=S.UNKNOWN)
    journal = Journal(world)
    after = dispatcher(world, journal).settle(sent, result)
    assert world.current is after
    return after, journal


def test_a_whole_proof_settles_with_its_number() -> None:
    after, journal = settled(WHOLE)
    [row] = journal.rows
    deal = WHOLE.matched[0].deals[0]
    assert (after, row.status, row.order_ticket) == (S.FILLED, S.FILLED, 7)
    assert (row.fill_price, row.filled_volume_lots) == (deal.price, deal.volume)


@pytest.mark.parametrize(
    ("read", "status", "reason"),
    [
        (WITHOUT_ORDER, R.INCOMPLETE, ORDER_NOT_READ),
        (NOWHERE, R.INCOMPLETE, DEAL_WITHOUT_POSITION),
        (ELSEWHERE, R.AMBIGUOUS, DEAL_OF_ANOTHER_POSITION),
    ],
    ids=["ordre-non-lu", "transaction-sans-position", "autre-position"],
)
def test_the_order_its_deals_and_the_position_must_agree(read: ReconcileResult, status: R, reason: str) -> None:
    after, journal = settled(read)
    assert (after, journal.rows) == (S.UNKNOWN, [])
    judged = traced(read)
    assert (judged.status, judged.reasons, judged.final) == (status, (reason,), False)
    assert traced(judged) == judged


def test_a_report_still_malformed_never_holds_the_outcome_for_ever() -> None:
    unpriced = found(R.FILLED, candidate(7, deals=(entry_deal(7, price=Decimal(0)),)))
    with capture_logs() as logs:
        after, journal = settled(unpriced)
    assert (after, journal.rows) == (S.FILLED, [])
    assert told(logs) == ["outcome_report.malformed"]


def test_an_order_executed_without_its_stop_is_settled_and_said() -> None:
    """L'exécution est réelle : la nier laisserait l'issue inconnue, sans protéger personne."""
    bare = replace(candidate(7), order=opening(7, stop_loss=None))
    sent = entry()
    world = World(sent, status=S.UNKNOWN)
    journal = Journal(world)
    with capture_logs() as logs:
        assert dispatcher(world, journal).settle(sent, found(R.FILLED, bare)) is S.FILLED
    assert [row.order_ticket for row in journal.rows] == [7]
    assert [(log["event"], log["command_id"]) for log in logs if log["log_level"] == "critical"] == [
        ("outcome_report.stop_missing", str(sent.command_id))
    ]


def test_a_second_number_for_the_same_entry_is_refused() -> None:
    """Le courtier avait nommé l'ordre 1, la relecture en trouve un autre : le premier reste, et l'alerte part."""
    sent = entry()
    world = Reply(sent, price=None)
    journal = Journal(world)
    the_dispatcher = dispatcher(world, journal)
    assert the_dispatcher.dispatch(sent) is S.UNKNOWN
    with capture_logs() as logs:
        assert the_dispatcher.settle(sent, WHOLE) is S.FILLED
    assert [row.order_ticket for row in journal.rows] == [1]
    assert told(logs) == ["outcome_report.number_refused"]


@pytest.mark.parametrize("status", [R.NO_TRACE, R.PROBABLE, R.AMBIGUOUS, R.INCOMPLETE])
def test_what_settles_nothing_is_left_as_it_is(status: R) -> None:
    result = found(status, candidate(7, read=False), final=False)
    assert traced(result) is result


def test_a_whole_proof_is_left_as_it_is() -> None:
    assert traced(WHOLE) is WHOLE


def test_two_possible_orders_name_none() -> None:
    after, journal = settled(found(R.PENDING, candidate(7), candidate(8)))
    assert (after, journal.rows) == (S.UNKNOWN, [])


def test_an_outcome_still_unknown_writes_nothing() -> None:
    after, journal = settled(found(R.PARTIALLY_FILLED, candidate(7), final=False))
    assert (after, journal.rows, journal.world.moves) == (S.UNKNOWN, [], [])


@pytest.mark.parametrize(
    ("status", "after"), [(R.FILLED, S.UNKNOWN), (R.PENDING, S.UNKNOWN), (R.NOT_EXECUTED, S.FAILED)]
)
def test_a_status_alone_names_no_order_and_proves_no_execution(status: R, after: S) -> None:
    seen, journal = settled(status)
    assert (seen, journal.rows) == (after, [])


@pytest.mark.parametrize("read", [WHOLE, WITHOUT_ORDER, ELSEWHERE, NOWHERE])
def test_an_exit_is_settled_as_before_and_writes_nothing(read: ReconcileResult) -> None:
    after, journal = settled(read, closing)
    assert (after, journal.rows) == (S.FILLED, [])
    assert traced_for(closing(), read) is read


# --- dans le service simulé -------------------------------------------------------------------------------------------


class NumberedJournal(MemoryJournal):
    """Le journal en mémoire du service, avec le numéro d'ordre de chaque entrée."""

    bench: ReportingBench

    def move_entry(self, command_id: UUID, before: S, after: S, reason: str, report: ExecutionReport) -> bool:
        if self.bench.failure is not None:
            raise self.bench.failure
        self.move(command_id, before, after, reason)
        self.bench.rows.append(report)
        return True


class ReportingBench(Bench):
    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        super().__init__(monkeypatch, tmp_path)
        self.rows: list[ExecutionReport] = []
        self.failure: Exception | None = None

    def stores(self) -> SimulatedStores:
        def account(account_ref: str) -> LeasedAccount:
            lease = MemoryLease(self.base, account_ref)
            journal = NumberedJournal(self.base, lease)
            journal.bench = self
            return LeasedAccount(lease=lease, journal=journal, entries=journal)

        return replace(super().stores(), open_account=account)


@pytest.mark.parametrize("lost", [False, True], ids=["reponse-recue", "reponse-perdue"])
def test_the_service_keeps_the_number_that_names_the_position(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, lost: bool
) -> None:
    """Le numéro écrit est l'identifiant de la position, même quand il a fallu relire l'historique."""
    bench = ReportingBench(monkeypatch, tmp_path)
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    if lost:
        running.account.broker.script_send(Timeout(executed=True))
    bench.publish(SESSION)
    bench.run(running, 4)
    (held,) = running.account.broker.positions()
    [row] = bench.rows
    assert (row.order_ticket, row.status) == (held.identifier, S.FILLED)
    assert (row.fill_price, row.filled_volume_lots) == (held.open_price, held.volume)
    assert isinstance(row.reported_at, datetime)
    running.account.stop.ask()
    bench.run(running, 6)
    assert running.account.broker.positions() == ()
    assert len(bench.rows) == 1  # la fermeture n'écrit rien
    running.close()


def passes_to_close(bench: ReportingBench, running: RunningSession) -> int:
    """Passages entre la demande d'arrêt et la fermeture chez le courtier."""
    running.account.stop.ask()
    for passes in range(1, 7):
        bench.run(running, 1)
        if not running.account.broker.positions():
            return passes
    raise AssertionError("position encore ouverte")


@pytest.mark.parametrize("before", range(3))
def test_a_number_that_cannot_be_written_never_delays_a_close(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, before: int
) -> None:
    """Le numéro est refusé à chaque passage, et l'issue avec lui. La fermeture part au même passage que sans panne,
    quel que soit le moment où elle devient due : la passerelle se reconstruit à un délai plus long qu'un passage."""
    waited = []
    for failure in (None, CommandJournalError("numéro refusé")):
        folder = tmp_path / ("sain" if failure is None else "en-panne")
        folder.mkdir()
        bench = ReportingBench(monkeypatch, folder)
        bench.sign(SESSION)
        running = bench.service().start(SESSION)
        bench.run(running, 2)
        bench.failure = failure
        bench.publish(SESSION)
        bench.run(running, 4 + before)
        (held,) = running.account.broker.positions()
        assert bench.statuses(SESSION) == [("order", S.FILLED if failure is None else S.UNKNOWN)]
        waited.append(passes_to_close(bench, running))
        bench.failure = None
        bench.run(running, 3)  # l'issue se relit, puis s'écrit avec son numéro
        [row] = bench.rows
        assert (row.order_ticket, row.status) == (held.identifier, S.FILLED)
        running.close()
    assert waited[0] == waited[1]


def refused_close(command: ManagementCommand) -> BrokerOrder:
    """L'ordre que le courtier garde d'une fermeture refusée après coup."""
    at = int(command.created_at.timestamp() * 1000)
    return opening(
        900,
        state=OrderState.REJECTED,
        symbol=command.symbol,
        volume_initial=command.position_volume_lots,
        volume_current=command.position_volume_lots,
        stop_loss=None,
        magic=command.magic,
        comment=command.comment,
        position_ticket=command.position_ticket,
        setup_time_msc=at,
        done_time_msc=at,
    )


def test_a_refused_close_is_decided_again_while_an_entry_waits_for_its_number(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Le numéro de l'entrée est refusé à chaque passage. Une fermeture plus récente reste sans réponse, et l'historique
    la dit refusée : elle est réglée quand même, puis une nouvelle part. Jamais plus."""
    bench = ReportingBench(monkeypatch, tmp_path)
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.failure = CommandJournalError("numéro refusé")
    bench.publish(SESSION)
    bench.run(running, 4)
    broker = running.account.broker
    genuine = broker.history_orders

    def closes() -> list[ManagementCommand]:
        return [command for command in bench.base.commands_.values() if isinstance(command, ManagementCommand)]

    def history(*args: Any, **kwargs: Any) -> tuple[BrokerOrder, ...]:
        return (*genuine(*args, **kwargs), *(refused_close(command) for command in closes()[:1]))

    monkeypatch.setattr(broker, "history_orders", history)
    broker.script_send(Timeout(executed=False))
    running.account.stop.ask()
    bench.run(running, 10)
    assert broker.positions() == ()
    assert [status for _, status in bench.statuses(SESSION)] == [S.UNKNOWN, S.FAILED, S.FILLED]
    assert (len(closes()), bench.rows) == (2, [])
    running.close()


def test_the_service_waits_for_the_order_and_still_closes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """La réponse est perdue, et l'ordre tarde dans l'historique : l'entrée reste sans issue, la sortie part quand
    même. Dès que l'ordre se lit, l'issue et le numéro s'écrivent."""
    bench = ReportingBench(monkeypatch, tmp_path)
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    broker = running.account.broker
    genuine = broker.history_orders
    broker.script_send(Timeout(executed=True))
    monkeypatch.setattr(broker, "history_orders", lambda *_, **__: ())
    bench.publish(SESSION)
    bench.run(running, 4)
    (held,) = broker.positions()
    assert (bench.statuses(SESSION), bench.rows) == ([("order", S.UNKNOWN)], [])
    running.account.stop.ask()
    bench.run(running, 6)
    assert broker.positions() == ()
    assert bench.rows == []
    monkeypatch.setattr(broker, "history_orders", genuine)
    bench.run(running, 2)
    [row] = bench.rows
    assert (row.order_ticket, row.status) == (held.identifier, S.FILLED)
    running.close()
