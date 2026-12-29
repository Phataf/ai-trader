"""L'issue d'une fermeture dont le texte signé ne se lit plus : qui la demande, et ce qui s'écrit.

- ``XmOutcomes`` : la question que ce programme posait déjà, ou la recherche de ``lost_closes`` ;
- ``Dispatcher.settle_without_text`` : l'écriture, qui dit si le volume signé a pu être comparé.

Banc de ``test_mt5_xm_settling`` et de ``tests.dispatch_support`` : aucun courtier, aucune base.
"""

from __future__ import annotations

from dataclasses import replace
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.dispatch_support import World, closing, entry
from tests.fault.test_mt5_ambiguous_retcodes import dispatcher
from tests.unit.test_mt5_xm_settling import UNKNOWN, Bench, Broker, broker
from traderia.core.contracts.enums import CommandStatus
from traderia.mt5.dispatch import Command, TransitionError, settled_status
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.mt5.reconcile import ReconcileQuery, ReconcileResult, ReconcileStatus, TradeHistoryReader
from traderia.mt5.xm_settling import WithoutText

pytestmark = pytest.mark.unit
__all__ = ["broker"]  # le montage du banc

PROOFS = ReconcileStatus
NOT_READ = ("NOT_READ",)


class Lost(Bench):
    """Le même banc, dont une commande peut perdre son texte."""

    def __init__(self, *commands: Command) -> None:
        super().__init__(*commands)
        self.found: ReconcileResult | None = None
        self.searched: list[UUID] = []
        self.search_failure: Exception | None = None
        self.is_due = True
        self.written: list[tuple[UUID, bool]] = []  # numéro, et « volume signé perdu »
        self.outcomes = replace(self.outcomes, without_text=WithoutText(lost=self, settle=self.settle_without_text))

    def due(self, command_id: UUID) -> bool:
        return self.is_due

    def search(self, broker: TradeHistoryReader, command_id: UUID) -> ReconcileResult | None:
        self.searched.append(command_id)
        if self.search_failure is not None:
            raise self.search_failure
        return self.found

    def settle_without_text(self, command_id: UUID, found: ReconcileResult, signed_volume_lost: bool) -> CommandStatus:
        if self.failure is not None:
            raise self.failure
        self.written.append((command_id, signed_volume_lost))
        self.states[command_id] = settled_status(found)
        return settled_status(found)

    def loses(self, command: Command) -> None:
        del self.commands[command.command_id]


def proven(bench: Bench, command: Command) -> ReconcileResult:
    query = bench.queries(command)
    assert query is not None
    return ReconcileResult(PROOFS.FILLED, query, filled_volume=query.volume, final=True)


# --- la question que ce programme posait déjà -------------------------------------------------------------------------


def test_the_question_asked_before_the_damage_keeps_its_signed_volume(broker: Broker) -> None:
    command = closing()
    bench = Lost(command)
    assert not bench.outcomes.run().settled
    bench.loses(command)
    broker.answer = PROOFS.FILLED
    assert bench.outcomes.run().settled
    assert bench.written == [(command.command_id, False)] and bench.searched == [] and not bench.book.blocking
    first, second = broker.asked
    assert first == second


def test_no_trace_stays_without_outcome_and_says_so_once(broker: Broker) -> None:
    command = closing()
    bench = Lost(command)
    bench.outcomes.run()
    bench.loses(command)
    with capture_logs() as logs:
        found = [bench.outcomes.run() for _ in range(3)]
    assert {one.unproven for one in found} == {NOT_READ} and bench.written == [] and bench.book.blocking
    assert len([line for line in logs if line["event"] == "xm_settling.not_reconcilable"]) == 1


def test_only_a_close_is_settled_without_its_text(broker: Broker) -> None:
    """Une entrée abîmée reste sans issue, même si sa question est encore au registre et que le courtier répond."""
    command = entry()
    bench = Lost(command)
    bench.outcomes.run()
    bench.loses(command)
    broker.answer = PROOFS.FILLED
    bench.now += 3600
    assert not bench.outcomes.run().settled and bench.written == [] and len(broker.asked) == 1


def test_an_outcome_that_could_not_be_written_is_asked_again(broker: Broker) -> None:
    command = closing()
    bench = Lost(command)
    bench.outcomes.run()
    bench.loses(command)
    broker.answer, bench.failure = PROOFS.FILLED, OSError("écriture")
    assert [type(error) for error in bench.outcomes.run().failures] == [OSError] and bench.book.blocking
    bench.failure = None
    assert bench.outcomes.run().settled and bench.written == [(command.command_id, False)]


# --- après un redémarrage : la recherche ------------------------------------------------------------------------------


@pytest.fixture
def lost() -> Lost:
    """Aucune question au registre, et le texte ne se lit plus. ``found`` : ce que la recherche rendra."""
    command = closing()
    bench = Lost(command)
    bench.found = proven(bench, command)
    bench.loses(command)
    return bench


def test_what_the_search_proves_is_written_without_the_signed_volume(broker: Broker, lost: Lost) -> None:
    [command_id] = lost.states
    assert lost.outcomes.run().settled
    assert lost.written == [(command_id, True)] and broker.asked == [] and not lost.book.blocking


def test_a_search_in_doubt_settles_nothing(lost: Lost) -> None:
    lost.found = None
    found = lost.outcomes.run()
    assert (found.settled, found.unproven, found.failures, found.unread) == (False, NOT_READ, (), frozenset())
    assert lost.written == []


def test_a_search_that_is_not_due_is_not_made(lost: Lost) -> None:
    lost.is_due = False
    assert not lost.outcomes.run().settled and lost.searched == []


def test_a_busy_quota_keeps_the_search_for_later(lost: Lost) -> None:
    lost.search_failure = QuotaBusyError("historique")
    found = lost.outcomes.run()
    assert (found.settled, found.failures, found.unread) == (False, (), frozenset())
    lost.search_failure = None
    assert lost.outcomes.run().settled


def test_without_the_two_readings_nothing_changes(broker: Broker, lost: Lost) -> None:
    """Un service monté sans elles : la commande reste sans issue, comme avant."""
    lost.outcomes = replace(lost.outcomes, without_text=None)
    assert lost.outcomes.run().unproven == NOT_READ and lost.searched == [] and broker.asked == []


# --- l'écriture -------------------------------------------------------------------------------------------------------


def answer(status: ReconcileStatus, *, final: bool = True) -> ReconcileResult:
    command = closing()
    assert command.position_volume_lots is not None
    query = ReconcileQuery(
        comment=command.comment,
        magic=command.magic,
        symbol=command.symbol,
        volume=command.position_volume_lots,
        window_start=1,
        window_end=2,
    )
    return ReconcileResult(status, query, filled_volume=query.volume, final=final)


@pytest.mark.parametrize("volume_lost", [False, True])
@pytest.mark.parametrize("status", [PROOFS.FILLED, PROOFS.PARTIALLY_FILLED, PROOFS.NOT_EXECUTED])
def test_the_reason_says_whether_the_signed_volume_was_compared(status: ReconcileStatus, volume_lost: bool) -> None:
    command, found = closing(), answer(status)
    world = World(command, status=UNKNOWN)
    after = dispatcher(world).settle_without_text(command.command_id, found, volume_lost)
    assert after is settled_status(found) is world.current and world.moves == [(UNKNOWN, after)]
    [reason] = world.reasons
    assert status.value in reason and ("volume signé perdu, non comparé" in reason) is volume_lost
    assert world.sends == 0


@pytest.mark.parametrize("found", [answer(PROOFS.NO_TRACE), answer(PROOFS.PARTIALLY_FILLED, final=False)])
def test_an_answer_that_is_not_final_writes_nothing(found: ReconcileResult) -> None:
    command = closing()
    world = World(command, status=UNKNOWN)
    assert dispatcher(world).settle_without_text(command.command_id, found, True) is UNKNOWN and world.moves == []


@pytest.mark.parametrize("status", [None, CommandStatus.PENDING, CommandStatus.FILLED, CommandStatus.EXPIRED])
def test_only_a_command_without_outcome_is_settled(status: CommandStatus | None) -> None:
    """Jamais partie, ou déjà finie : rien ne se réécrit."""
    command = closing()
    world = World(command, status=status)
    with pytest.raises(TransitionError):
        dispatcher(world).settle_without_text(command.command_id, answer(PROOFS.FILLED), True)
    assert world.moves == []
