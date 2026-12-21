"""A stop move whose position is gone closes only on two readings (``close_gone_position``, 1.7.3 S2 correction).

On a single reading without the position the move stays ``UNKNOWN`` and keeps blocking: the list may be empty because
the terminal is not synchronised yet. ``settle_stop_move_gone`` closes it on a proof made of two distinct readings,
at least 10 s apart on both clocks, and keeps both identifiers.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest

from tests.dispatch_support import moving_stop
from tests.factories import NOW
from tests.mt5_support import ACCOUNT_REF
from tests.unit.test_mt5_settlement import opened, position
from traderia.control.absence import GoneProof, PositionsSnapshot
from traderia.core.contracts.enums import CommandStatus
from traderia.mt5.settlement import settle_stop_move, settle_stop_move_gone

pytestmark = pytest.mark.unit


def proof(ticket: int, *, wall: float = 10) -> GoneProof:
    first = PositionsSnapshot(account_ref=ACCOUNT_REF, reading_id=uuid4(), at=NOW, monotonic=100.0, tickets=frozenset())
    second = PositionsSnapshot(
        account_ref=ACCOUNT_REF,
        reading_id=uuid4(),
        at=NOW + timedelta(seconds=wall),
        monotonic=100.0 + wall,
        tickets=frozenset(),
    )
    return GoneProof(position_ticket=ticket, first=first, second=second)


def test_a_single_reading_without_the_position_keeps_the_move_blocking() -> None:
    command = moving_stop()
    settlement = settle_stop_move(command, ())
    assert (settlement.status, settlement.closes, settlement.gone_readings) == (CommandStatus.UNKNOWN, False, None)
    book, _ = opened(command)
    assert not book.apply(command.command_id, settlement)
    assert book.blocking


def test_two_readings_without_the_position_close_the_move_and_keep_both_identifiers() -> None:
    command = moving_stop()
    gone = proof(command.position_ticket or 0)
    settlement = settle_stop_move_gone(command, gone)
    assert (settlement.status, settlement.closes) == (CommandStatus.UNKNOWN, True)  # closed, never proven
    assert settlement.gone_readings == (gone.first_reading_id, gone.second_reading_id)
    book, audit = opened(command)
    assert book.apply(command.command_id, settlement)
    assert not book.blocking
    assert audit.events[-1][1] == "order.outcome.no_longer_blocking"


def test_a_proof_for_another_position_is_refused() -> None:
    command = moving_stop()
    with pytest.raises(ValueError, match="position"):
        settle_stop_move_gone(command, proof((command.position_ticket or 0) + 1))


def test_a_present_position_is_still_settled_by_one_reading() -> None:
    """Only the absence needs two readings; a stop read at the requested level is a proof on its own."""
    command = moving_stop()
    settlement = settle_stop_move(command, (position(str(command.new_stop_loss)),))
    assert (settlement.status, settlement.closes) == (CommandStatus.SENT, True)
