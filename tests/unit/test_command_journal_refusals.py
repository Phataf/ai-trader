"""Deux refus du journal des commandes qui ne touchent jamais la base.

- Un compte rendu donné avec le départ d'une commande serait perdu : ce passage n'écrit aucun numéro.
- Un programme remplacé n'écrit pas un numéro retrouvé, et ne dispute pas le bail à son successeur.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tests.command_journal_support import Command, server_error
from tests.dispatch_support import closing, entry
from tests.factories import NOW
from tests.unit.test_command_journal_exit_renewal import Desk
from traderia.core.contracts import ExecutionReport
from traderia.core.contracts.enums import CommandStatus, DataOrigin
from traderia.core.ids import uuid7
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

S = CommandStatus


def report(command: Command) -> ExecutionReport:
    return ExecutionReport(
        report_id=uuid7(),
        command_id=command.command_id,
        reported_at=NOW,
        account_ref=command.account_ref,
        mode=command.mode,
        status=S.SENT,
        order_ticket=41,
        data_origin=DataOrigin.SIMULATED,
    )


@pytest.mark.parametrize("make", [entry, closing])
def test_a_report_never_goes_with_the_departure_of_a_command(make: Callable[[], Command]) -> None:
    desk = Desk(make())
    command_id = desk.command.command_id
    assert desk.journal.status(command_id) is S.PENDING
    read = list(desk.base.statements)
    with pytest.raises(ValueError, match="aucune issue"):
        desk.journal.move_entry(command_id, S.PENDING, S.SENDING, "appel", report(desk.command))
    assert (desk.state, desk.base.statements) == (S.PENDING, read)


def test_an_excluded_program_never_calls_the_base_for_a_late_number() -> None:
    desk = Desk(entry())
    desk.lease.record_failure(server_error("55P03"), proves_loss=True)  # refus du battement : un autre tient le bail
    assert desk.lease.excluded()
    with pytest.raises(CommandJournalError):
        desk.journal.attach_number(report(desk.command))
    assert desk.base.statements == []
