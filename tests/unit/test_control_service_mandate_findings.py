"""``MandateExits.judge`` : ce qui n'est pas écrit et ce qui n'est pas décidé, séparés. ``decide`` ne change pas."""

from __future__ import annotations

from datetime import datetime

import pytest

from tests.factories import mandate
from tests.unit.test_control_service_mandate_exits import CUTOFF, MAGIC, THURSDAY, Bench, position
from traderia.control_service.mandate_exits import MandateFindings, Undecided
from traderia.core.contracts.cycles import HoldingRules

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("now", "signed", "magics", "expected"),
    [
        (THURSDAY, True, (MAGIC,), MandateFindings()),
        (CUTOFF, True, (MAGIC,), MandateFindings()),
        (THURSDAY, True, (MAGIC, 0), MandateFindings(undecided=frozenset({Undecided.FOREIGN_POSITION}))),
        (THURSDAY, True, (0,), MandateFindings(undecided=frozenset({Undecided.FOREIGN_POSITION}))),
        (THURSDAY, False, (MAGIC,), MandateFindings(undecided=frozenset({Undecided.NO_MANDATE}))),
        (THURSDAY, False, (MAGIC, 0), MandateFindings(undecided=frozenset(Undecided) - {Undecided.HOLDING_UNKNOWN})),
        (THURSDAY, False, (), MandateFindings()),
    ],
    ids=["rien", "due", "autre", "autre-seule", "sans-mandat", "sans-mandat-et-autre", "vide"],
)
def test_the_doubts_are_named(now: datetime, signed: bool, magics: tuple[int, ...], expected: MandateFindings) -> None:
    held = [position(ticket, magic=magic) for ticket, magic in enumerate(magics, start=1)]
    bench = Bench(now, signed=signed)
    assert bench.exits().judge(held, server_offset_seconds=7200) == expected
    assert Bench(now, signed=signed).decide(*held) is (expected == MandateFindings())


def test_an_exit_the_book_did_not_take_is_named() -> None:
    bench = Bench(CUTOFF)
    bench.store.broken = True
    assert bench.exits().judge([position(1), position(2)], server_offset_seconds=7200).unwritten == (1, 2)


def test_an_unread_opening_hour_holds_the_duration_only() -> None:
    bench = Bench(THURSDAY)
    bench.mandate = mandate(holding=HoldingRules(max_holding_days=0))
    dated, undated = position(1), position(2).model_copy(update={"opened_at": None})
    found = bench.exits().judge([dated, undated], server_offset_seconds=7200)
    assert found == MandateFindings(undecided=frozenset({Undecided.HOLDING_UNKNOWN}))
    assert bench.due() == [1]
