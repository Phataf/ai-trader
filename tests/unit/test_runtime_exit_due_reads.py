"""``SignedExitSender`` avec la réserve des lectures (ADR 0024, amendement 2) : une sortie qui ne peut rien signer ne
lit rien, et la réserve se referme avant l'envoi."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import replace
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from tests.unit.test_mt5_reconcile import position
from tests.unit.test_runtime_exit_sending import DUE_SINCE, HELD, A, Bench, events
from traderia.control.exits import CommandReading, ExitDuty
from traderia.control.position_identity import PositionNumbers
from traderia.control_service.exit_alerts import WaitCause
from traderia.control_service.loop import DueExit
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus, ManagementReason, RequestCategory
from traderia.mt5.dispatch import Command
from traderia.mt5.exit_reads import READS_OF_A_CLOSE
from traderia.runtime.exit_sending import SignedExitSender
from traderia.runtime.exit_turns import DueReads, ExitTurns
from traderia.storage.db.budget import SharedBudgetUnavailableError
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

DUE = DueExit(position_ticket=HELD, order_ticket=None, due_since=DUE_SINCE)


class Reserved(Bench):
    """Le même banc, avec la réserve et le bail. ``places`` : ce qu'il reste de lectures dans la minute. ``seen`` : la
    lecture générale de ce passage, ou ``None``. ``proofs`` : les réponses du bail à venir ; ensuite, il est prouvé.
    ``steps`` : ce qui est demandé, dans l'ordre."""

    journal_unread = False

    def __init__(self, *, last: CommandStatus | None = None) -> None:
        super().__init__(last=last)
        self.places = READS_OF_A_CLOSE
        self.sends, self.untried = 9, 0
        self.seen: frozenset[PositionNumbers] | None = None
        self.turns = ExitTurns()
        self.inside = False
        self.sent_inside: list[bool] = []
        self.proofs: list[bool] = []
        self.steps: list[str] = []
        self.sender = SignedExitSender(
            account_ref=A,
            recovery=self.recovery,
            broker=self.broker,
            spec=self.spec,
            issuer=self.issuer,
            send=self.leaves,
            read=self.read,
            clock=self.clock,
            lease_ready=self.proven,
            due_reads=DueReads(
                self,
                places=self,
                send=lambda _first: True,
                turns=self.turns,
                seen=lambda: self.seen,
                untried=lambda: self.untried,
            ),
        )

    def minute_places(self, category: RequestCategory, *, for_exit: bool = False) -> int:
        return self.sends if category is RequestCategory.TRADE else self.places

    def least_seconds(self, category: RequestCategory, requests: int, *, for_exit: bool = False) -> float:
        return 0.0

    def proven(self) -> bool:
        self.steps.append("bail")
        return self.proofs.pop(0) if self.proofs else True

    def signed(self, command: Command) -> AbstractContextManager[None]:
        return nullcontext()

    @contextmanager
    def due(self, duty: ExitDuty) -> Iterator[None]:
        self.inside = True
        self.steps.append("réserve")
        try:
            yield
        finally:
            self.inside = False

    def leaves(self, command: ManagementCommand) -> CommandStatus:
        """L'envoi rend une issue, comme ``XmSend.close`` : sans elle, l'émetteur dit la base coupée."""
        self.sent_inside.append(self.inside)
        self.send(command)
        return CommandStatus.FILLED


def test_the_reserve_closes_before_the_command_leaves() -> None:
    """L'envoi ouvre son propre bloc, sur la commande signée : les deux ne s'emboîtent pas."""
    bench = Reserved()
    assert bench.act() is True
    assert bench.sent == [bench.issuer.command] and bench.sent_inside == [False]


@pytest.mark.parametrize(
    ("last", "cause"),
    [
        pytest.param(CommandStatus.UNKNOWN, WaitCause.PREVIOUS_UNSETTLED, id="issue-inconnue"),
        pytest.param(CommandStatus.SENT, WaitCause.PREVIOUS_UNSETTLED, id="acceptee-sans-execution"),
        pytest.param(CommandStatus.SENDING, WaitCause.PREVIOUS_UNSETTLED, id="envoi-en-cours"),
        pytest.param(CommandStatus.PENDING, WaitCause.NEXT_TRY, id="remise-a-la-passerelle"),
    ],
)
def test_an_exit_whose_previous_command_may_still_act_reads_nothing(last: CommandStatus, cause: WaitCause) -> None:
    bench = Reserved(last=last)
    assert bench.sender.attempt(DUE) == (True, cause)
    assert bench.broker.calls == 0 and bench.issuer.calls == [] and bench.still_due()


def test_the_delay_after_a_certain_failure_reads_nothing_then_the_exit_leaves() -> None:
    bench = Reserved(last=CommandStatus.REJECTED)
    [command_id] = bench.readings
    bench.readings[command_id] = replace(bench.readings[command_id], at=bench.clock.now())
    bench.clock.advance(0.5)
    assert bench.sender.attempt(DUE) == (True, WaitCause.NEXT_TRY) and bench.broker.calls == 0
    bench.clock.advance(0.5)
    assert bench.act() is True and bench.broker.calls == 1 and bench.sent == [bench.issuer.command]


def test_without_the_room_of_a_whole_close_nothing_is_read() -> None:
    bench = Reserved()
    bench.places = READS_OF_A_CLOSE - 1
    assert bench.sender.attempt(DUE) == (False, WaitCause.QUOTA_BUSY) and bench.broker.calls == 0


@pytest.mark.parametrize(
    ("last", "sends", "leaves"),
    [
        pytest.param(CommandStatus.REJECTED, 2, False, id="nouvel-essai-sans-place-de-trop"),
        pytest.param(CommandStatus.REJECTED, 3, True, id="nouvel-essai-avec-une-place-de-trop"),
        pytest.param(None, 1, True, id="premier-essai"),
    ],
)
def test_a_new_try_leaves_a_send_place_to_every_position_never_tried(
    last: CommandStatus | None, sends: int, leaves: bool
) -> None:
    """Deux positions n'ont encore eu aucune fermeture. Sans leur place, un nouvel essai attend : il ne lit rien, ne
    signe rien, et n'est pas une panne du service."""
    bench = Reserved(last=last)
    bench.clock.advance(120)
    bench.sends, bench.untried = sends, 2
    done, cause = bench.sender.attempt(DUE)
    assert (done, cause) == ((True, None) if leaves else (False, WaitCause.QUOTA_BUSY))
    assert bench.broker.calls == int(leaves) and len(bench.sent) == int(leaves)


def test_a_quota_that_the_base_refuses_to_count_is_a_failure_of_the_base(monkeypatch: pytest.MonkeyPatch) -> None:
    """Jamais une erreur qui remonte : la sortie reste due, et les autres continuent."""
    bench = Reserved()

    def places(*_args: object, **_named: object) -> int:
        raise SharedBudgetUnavailableError("base")

    monkeypatch.setattr(bench, "minute_places", places)
    assert bench.sender.attempt(DUE) == (False, WaitCause.BASE_DOWN) and bench.broker.calls == 0


def test_an_unreadable_previous_command_reads_nothing_and_signs_nothing() -> None:
    bench = Reserved(last=CommandStatus.REJECTED)
    bench.read_error = CommandJournalError("illisible")
    done, cause = bench.sender.attempt(DUE)
    assert not done and cause in {WaitCause.BASE_DOWN, WaitCause.BASE_SLOW}
    assert bench.broker.calls == 0 and bench.issuer.calls == []


def test_the_alert_of_an_advice_is_written_once_per_attempt() -> None:
    bench = Reserved(last=CommandStatus.REJECTED)
    bench.clock.advance(120)
    with capture_logs() as logs:
        assert bench.act() is True
    assert len(events(logs, "runtime.exit_advice_alert")) == 1


def test_the_state_of_a_command_is_read_once_per_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    bench = Reserved(last=CommandStatus.REJECTED)
    bench.clock.advance(120)
    asked: list[UUID] = []

    def read(command_id: UUID) -> CommandReading | None:
        asked.append(command_id)
        return bench.readings.get(command_id)

    monkeypatch.setattr(bench.sender, "_read", read)
    assert bench.act() is True and len(asked) == 1


# --- le bail, prouvé avant de lire et avant de signer -----------------------------------------------------------------


def test_the_lease_is_proven_before_the_reserve_opens_and_before_signing() -> None:
    bench = Reserved()
    assert bench.act() is True and bench.steps == ["bail", "réserve", "bail"]


def test_without_a_proven_lease_nothing_is_read_and_the_exit_keeps_its_turn() -> None:
    """La base refuserait la première lecture. La réserve ne s'est pas ouverte : au même passage, elle est encore là."""
    bench = Reserved()
    bench.proofs = [False]
    assert bench.sender.attempt(DUE) == (False, WaitCause.BASE_SLOW)
    assert bench.steps == ["bail"] and bench.broker.calls == 0 and bench.issuer.calls == []
    assert bench.act() is True and bench.steps == ["bail", "bail", "réserve", "bail"]


def test_a_lease_too_old_after_the_reads_signs_nothing() -> None:
    bench = Reserved()
    bench.proofs = [True, False]
    assert bench.sender.attempt(DUE) == (False, WaitCause.BASE_SLOW)
    assert bench.broker.calls == 1 and bench.issuer.calls == [] and bench.sent == [] and bench.still_due()


@pytest.mark.parametrize(
    ("last", "places"),
    [
        pytest.param(CommandStatus.UNKNOWN, READS_OF_A_CLOSE, id="issue-inconnue"),
        pytest.param(None, READS_OF_A_CLOSE - 1, id="sans-place"),
    ],
)
def test_an_exit_that_reads_nothing_does_not_ask_for_the_lease(last: CommandStatus | None, places: int) -> None:
    bench = Reserved(last=last)
    bench.places = places
    assert bench.sender.attempt(DUE)[1] is not None and bench.steps == []


def test_without_the_reserve_the_lease_is_still_proven_before_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    bench = Reserved()
    monkeypatch.setattr(bench.sender, "_due_reads", None)
    bench.proofs = [False]
    assert bench.sender.attempt(DUE) == (False, WaitCause.BASE_SLOW) and bench.broker.calls == 0
    assert bench.act() is True and bench.steps == ["bail", "bail", "bail"]


# --- ce que la lecture générale du passage montre déjà ----------------------------------------------------------------

BORNE_AS = 71  # l'identifiant de la position, que le carnet a lu
RENAMED = 700  # le ticket qu'elle porte aujourd'hui


def identified(bench: Reserved) -> DueExit:
    """La sortie de ``HELD``, dont le carnet connaît maintenant l'identifiant."""
    book = bench.recovery.book
    assert book is not None
    book.decide(A, HELD, ManagementReason.MISSING_STOP, now=NOW, identifier=BORNE_AS)
    return replace(DUE, position_identifier=BORNE_AS)


def test_a_position_the_pass_no_longer_shows_is_not_read_again() -> None:
    """Fermée au passage d'avant : sa fin s'écrit à la seconde lecture générale, et rien d'autre n'est à lire."""
    bench = Reserved()
    bench.seen = frozenset()
    assert bench.sender.attempt(DUE) == (True, WaitCause.PREVIOUS_UNSETTLED)
    assert bench.broker.calls == 0 and bench.steps == [] and bench.issuer.calls == [] and bench.still_due()


def test_a_position_that_may_be_the_missing_one_is_a_doubt_without_any_reading() -> None:
    bench = Reserved()
    due = identified(bench)
    bench.seen = frozenset({PositionNumbers(ticket=RENAMED, identifier=RENAMED)})  # deux numéros neufs
    assert bench.sender.attempt(due) == (True, WaitCause.POSITION_DOUBT)
    assert bench.broker.calls == 0 and bench.sent == []


def test_a_position_under_another_ticket_is_not_missing_and_its_close_leaves() -> None:
    """Le ticket a changé, l'identifiant non : la prendre pour absente la laisserait ouverte, sans stop."""
    bench = Reserved()
    due = identified(bench)
    bench.seen = frozenset({PositionNumbers(ticket=RENAMED, identifier=BORNE_AS)})
    bench.broker.held = (replace(position(HELD), ticket=RENAMED, identifier=BORNE_AS),)
    assert bench.sender.attempt(due) == (True, None) and bench.sent == [bench.issuer.command]
    [(request, _, _)] = bench.issuer.calls
    assert request.position_ticket == RENAMED


def test_without_the_reading_of_the_pass_the_account_is_read() -> None:
    bench = Reserved()
    assert bench.seen is None and bench.act() is True and bench.broker.calls == 1


def test_an_exit_whose_turn_has_not_come_reads_nothing_and_keeps_its_turn() -> None:
    bench = Reserved()
    for other in range(1, 5):
        assert bench.turns.take(100 + other)
    assert bench.sender.attempt(DUE) == (False, WaitCause.QUOTA_BUSY)
    assert bench.broker.calls == 0 and bench.steps == []
    bench.turns.begin()
    assert bench.act() is True
