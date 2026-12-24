"""Le numéro d'ordre du courtier, écrit avec l'issue de chaque entrée (ADR 0048, amendement 2, partie A, prérequis).

Il s'écrit après l'issue, pour une entrée seulement, et son échec ne change rien d'autre. Une réponse perdue le retrouve
par la réconciliation.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from tests.dispatch_support import Answer, Command, World, closing, entry, moving_stop, partial_closing, pending_entry
from tests.modification_support import no_previous_modification
from tests.simulated_service_support import Bench
from tests.simulation_support import SESSION
from traderia.core.contracts import ExecutionReport
from traderia.core.contracts.enums import CommandStatus, DataOrigin
from traderia.core.ids import order_comment, uuid7
from traderia.mt5.dispatch import Dispatcher
from traderia.mt5.fake_broker import Timeout
from traderia.mt5.outcome_reports import OutcomeReports
from traderia.mt5.reconcile import Candidate, CommentMatch, ReconcileQuery, ReconcileResult, ReconcileStatus
from traderia.runtime.simulated_stores import SimulatedStores

pytestmark = pytest.mark.unit

S = CommandStatus


class Reports:
    """La table des comptes rendus, en mémoire."""

    def __init__(self) -> None:
        self.rows: list[ExecutionReport] = []
        self.broken = False
        self.before: Callable[[], None] = lambda: None

    def put(self, model: ExecutionReport) -> object:
        self.before()
        if self.broken:
            raise OSError("texte-interne")
        self.rows.append(model)
        return None


def dispatcher(world: World, reports: Reports) -> Dispatcher:
    return Dispatcher(
        journal=world,
        verify=world.verify,
        prepare=world.prepare,
        entry_doubts=world.entry_doubts,
        stop_move_unknown=world.stop_move_unknown,
        stop_state=world.stop_state,
        clock=world.clock,
        modifications=no_previous_modification(),
        reports=OutcomeReports(reports, clock=world.clock, data_origin=DataOrigin.SIMULATED),
    )


def found(status: ReconcileStatus, *orders: int, final: bool = True, volume: str = "0.01") -> ReconcileResult:
    query = ReconcileQuery(
        comment=order_comment(uuid7()), magic=0, symbol="", volume=Decimal("0.01"), window_start=0, window_end=60
    )
    matched = tuple(
        Candidate(
            order_ticket=order,
            order=None,
            deals=(),
            position=None,
            comment_match=CommentMatch.EXACT,
            evidence=(),
            conflicts=(),
            confidence=None,
        )
        for order in orders
    )
    return ReconcileResult(status, query, matched=matched, filled_volume=Decimal(volume), final=final)


@pytest.mark.parametrize(
    ("make", "answer", "status"),
    [(entry, Answer.DONE, S.FILLED), (entry, Answer.PARTIAL, S.PARTIALLY_FILLED), (pending_entry, Answer.DONE, S.SENT)],
    ids=["execution", "partielle", "attente"],
)
def test_the_number_is_written_once_the_outcome_is(make: Callable[[], Command], answer: Answer, status: S) -> None:
    sent, reports = make(), Reports()
    world = World(sent, answer)

    def outcome_first() -> None:
        assert world.current is status

    reports.before = outcome_first
    assert dispatcher(world, reports).dispatch(sent) is status
    [row] = reports.rows
    assert (row.command_id, row.account_ref, row.mode) == (sent.command_id, sent.account_ref, sent.mode)
    assert (row.status, row.order_ticket, row.reported_at) == (status, 1, world.now())
    assert row.data_origin is DataOrigin.SIMULATED


@pytest.mark.parametrize("make", [closing, partial_closing, moving_stop])
def test_no_exit_ever_waits_for_it(make: Callable[[], Command]) -> None:
    sent, reports = make(), Reports()
    dispatcher(World(sent), reports).dispatch(sent)
    assert reports.rows == []


@pytest.mark.parametrize("answer", [Answer.REFUSED, Answer.DISCONNECTED, Answer.LOST_EXECUTED, Answer.TIMEOUT_EXECUTED])
def test_without_a_number_nothing_is_written(answer: Answer) -> None:
    sent, reports = entry(), Reports()
    dispatcher(World(sent, answer), reports).dispatch(sent)
    assert reports.rows == []


def test_a_failed_writing_is_told_and_changes_nothing_else() -> None:
    sent, reports = entry(), Reports()
    world, reports.broken = World(sent), True
    with capture_logs() as logs:
        assert dispatcher(world, reports).dispatch(sent) is S.FILLED
    assert world.current is S.FILLED
    assert world.sends == 1
    assert [entry["event"] for entry in logs if entry["log_level"] == "critical"] == ["outcome_report.not_written"]
    assert "texte-interne" not in str(logs)


def test_two_possible_orders_name_none() -> None:
    sent, reports = entry(), Reports()
    world = World(sent, status=S.UNKNOWN)
    dispatcher(world, reports).settle(sent, found(ReconcileStatus.PENDING, 7, 8))
    assert reports.rows == []


def test_an_outcome_still_unknown_writes_nothing() -> None:
    sent, reports = entry(), Reports()
    world = World(sent, status=S.UNKNOWN)
    result = found(ReconcileStatus.PARTIALLY_FILLED, 7, final=False)
    assert dispatcher(world, reports).settle(sent, result) is S.UNKNOWN
    assert reports.rows == []


def test_a_status_alone_settles_and_names_no_order() -> None:
    sent, reports = entry(), Reports()
    world = World(sent, status=S.UNKNOWN)
    assert dispatcher(world, reports).settle(sent, ReconcileStatus.PENDING) is S.SENT
    assert reports.rows == []


def test_a_settled_exit_writes_nothing() -> None:
    sent, reports = closing(), Reports()
    world = World(sent, status=S.UNKNOWN)
    assert dispatcher(world, reports).settle(sent, found(ReconcileStatus.FILLED, 7)) is S.FILLED
    assert reports.rows == []


# --- dans le service simulé -------------------------------------------------------------------------------------------


class ReportingBench(Bench):
    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        super().__init__(monkeypatch, tmp_path)
        self.reports = Reports()

    def stores(self) -> SimulatedStores:
        return replace(super().stores(), reports=self.reports)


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
    [row] = bench.reports.rows
    assert (row.order_ticket, row.status) == (held.identifier, S.FILLED)
    assert (row.fill_price, row.filled_volume_lots) == (held.open_price, held.volume)
    running.account.stop.ask()
    bench.run(running, 6)
    assert running.account.broker.positions() == ()
    assert len(bench.reports.rows) == 1  # la fermeture n'écrit rien
    running.close()
