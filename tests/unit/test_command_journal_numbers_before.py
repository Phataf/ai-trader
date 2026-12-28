"""La liste d'avant l'envoi, telle que le journal des commandes la donne à la base.

Un compte vide donne une liste vide, jamais une liste absente. Une liste absente dirait « on ne sait pas » : la position
ouverte par cette entrée ne serait plus reconnue comme neuve, et la règle des 60 secondes ne la fermerait jamais. La
colonne elle-même se prouve dans ``tests/integration/test_pg_entry_start.py``, en CI.
"""

from __future__ import annotations

import pytest

from tests.command_journal_support import Fault
from tests.dispatch_support import closing, entry
from tests.unit.test_command_journal_exit_renewal import Desk
from traderia.core.contracts.enums import CommandStatus

pytestmark = pytest.mark.unit

S = CommandStatus


@pytest.mark.parametrize(
    ("numbers", "given"),
    [(frozenset[int](), []), (frozenset({12, 5, 11}), [5, 11, 12])],
    ids=["compte-vide", "trois-numeros"],
)
def test_the_list_goes_to_the_base_in_the_call_that_says_sending(numbers: frozenset[int], given: list[int]) -> None:
    desk = Desk(entry())
    desk.journal.start_entry(desk.command.command_id, "appel", numbers)
    [call] = desk.base.calls
    assert (call["before"], call["after"], call["tickets_before"]) == ("PENDING", "SENDING", given)
    assert desk.state is S.SENDING


def test_a_second_try_carries_the_same_list() -> None:
    desk = Desk(entry(), [Fault.LOST_BEFORE])
    desk.journal.start_entry(desk.command.command_id, "appel", frozenset())
    assert [call["tickets_before"] for call in desk.base.calls] == [[], []]


def test_a_departure_without_a_list_says_that_there_is_none() -> None:
    desk = Desk(closing())
    desk.send()
    assert [call["tickets_before"] for call in desk.base.calls] == [None]
