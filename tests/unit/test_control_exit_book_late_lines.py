"""Relire un carnet qui porte une ligne arrivée trop tard, écrite par un programme déjà remplacé.

- Une ligne sur une sortie **déjà finie** ne retient plus rien : elle se dit, et ne change pas le carnet.
- Une ligne sur une sortie **jamais ouverte** reste refusée : un carnet incohérent ne se devine pas
  (``test_control_exit_book``).
- Le carnet d'un compte ne dépend pas des lignes d'un autre.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from traderia.control.exit_book import (
    CommandIssued,
    ExitDone,
    ExitEvent,
    ExitOpened,
    MemoryExitDutyStore,
    ReasonAdded,
)
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.loop import due_closes
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

HERE, ELSEWHERE = "compte-a", "compte-b"
FINISHED, DUE = 7, 8
R = ManagementReason


def opened(ticket: int, *, account: str = HERE, at: datetime = NOW) -> ExitOpened:
    return ExitOpened(account_ref=account, position_ticket=ticket, reason=R.MISSING_STOP, at=at)


def done(ticket: int, *, read_at: datetime) -> ExitDone:
    return ExitDone(
        account_ref=HERE,
        position_ticket=ticket,
        positions_read_at=read_at,
        first_reading_id=uuid4(),
        second_reading_id=uuid4(),
        at=read_at,
    )


def reread(*events: ExitEvent, account: str = HERE) -> ExitRecovery:
    store = MemoryExitDutyStore()
    for event in events:
        store.append(event)
    return ExitRecovery(store, FixedClock(NOW + timedelta(minutes=5)), accounts=frozenset({account}))


def due(recovery: ExitRecovery, account: str = HERE) -> set[int | None] | None:
    closes = due_closes(recovery, account)
    return None if closes is None else {one.position_ticket for one in closes}


ENDED = NOW + timedelta(seconds=10)
LATE = NOW + timedelta(seconds=60)


@pytest.mark.parametrize(
    "late",
    [
        pytest.param(
            CommandIssued(account_ref=HERE, position_ticket=FINISHED, command_id=uuid4(), expires_at=LATE, at=LATE),
            id="note",
        ),
        pytest.param(
            ReasonAdded(account_ref=HERE, position_ticket=FINISHED, reason=R.HOLDING_RULE, at=LATE), id="raison"
        ),
        pytest.param(done(FINISHED, read_at=LATE), id="fin"),
    ],
)
def test_a_line_on_a_finished_exit_is_told_and_holds_nothing(late: ExitEvent) -> None:
    recovery = reread(opened(DUE), opened(FINISHED), done(FINISHED, read_at=ENDED), late)
    with capture_logs() as logs:
        assert recovery.rebuild()
    assert due(recovery) == {DUE}
    [told] = [log for log in logs if log["log_level"] == "critical"]
    assert (told["account_ref"], told["position_ticket"]) == (HERE, FINISHED)


def test_a_late_end_never_ends_an_exit_opened_after_its_reading() -> None:
    """La position a reparu, et sa sortie s'est rouverte. L'ancienne preuve ne dit rien de la nouvelle : dans le doute,
    la sortie reste due, et deux lectures neuves la finiront. La ligne écartée se dit."""
    again = opened(FINISHED, at=NOW + timedelta(seconds=30))
    recovery = reread(
        opened(FINISHED), done(FINISHED, read_at=ENDED), again, done(FINISHED, read_at=NOW + timedelta(seconds=20))
    )
    with capture_logs() as logs:
        assert recovery.rebuild()
    assert due(recovery) == {FINISHED}
    [told] = [log for log in logs if log["log_level"] == "critical"]
    assert (told["account_ref"], told["position_ticket"]) == (HERE, FINISHED)


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param(
            ReasonAdded(account_ref=ELSEWHERE, position_ticket=FINISHED, reason=R.HOLDING_RULE, at=NOW),
            id="jamais-ouverte",
        ),
        pytest.param(
            CommandIssued(account_ref=ELSEWHERE, position_ticket=FINISHED, command_id=uuid4(), expires_at=NOW, at=NOW),
            id="note-seule",
        ),
    ],
)
def test_a_broken_line_of_another_account_holds_nothing_here(broken: ExitEvent) -> None:
    recovery = reread(opened(DUE), broken)
    assert recovery.rebuild()
    assert due(recovery) == {DUE}


def test_the_account_of_the_broken_line_stays_refused() -> None:
    """La règle d'aujourd'hui, inchangée : sur son propre compte, ce qui ne s'explique pas ne se devine pas."""
    broken = ReasonAdded(account_ref=ELSEWHERE, position_ticket=FINISHED, reason=R.HOLDING_RULE, at=NOW)
    recovery = reread(opened(DUE), broken, account=ELSEWHERE)
    assert not recovery.rebuild()
    assert due(recovery, ELSEWHERE) is None
