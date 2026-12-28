"""Les entrées d'un compte XM relues en base pour juger les stops (``runtime.xm_entries``)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from tests.factories import NOW
from traderia.control.unprotected import EntryRecord
from traderia.core.contracts.enums import CommandStatus, Side
from traderia.core.ids import uuid7
from traderia.runtime.xm_entries import EntryRecords
from traderia.storage.db.command_journal import CommandJournalError, CommandState
from traderia.storage.db.records import RecordIntegrityError
from traderia.storage.db.signed_entries import SignedEntryRecord

pytestmark = pytest.mark.unit

A = "xm-a"
S = CommandStatus


class Base:
    """Les trois lectures, dans l'ordre où elles sont faites."""

    def __init__(self) -> None:
        self.entries: list[SignedEntryRecord] = []
        self.statuses: dict[UUID, CommandStatus] = {}
        self.before: dict[UUID, frozenset[int] | None] = {}
        self.calls: list[tuple[str, object]] = []
        self.failing: str | None = None

    def add(self, status: CommandStatus, *numbers: int, before: Iterable[int] | None = None) -> UUID:
        command_id = uuid7()
        self.entries.append(
            SignedEntryRecord(
                command_id=command_id,
                symbol="EURUSD",
                side=Side.BUY,
                volume_lots=Decimal("0.05"),
                stop_loss=Decimal("1.0900"),
                order_tickets=frozenset(numbers),
            )
        )
        self.statuses[command_id] = status
        self.before[command_id] = None if before is None else frozenset(before)
        return command_id

    def _asked(self, name: str, what: object) -> None:
        self.calls.append((name, what))
        if self.failing == name:
            raise CommandJournalError("coupure")

    def signed(self, account_ref: str) -> tuple[SignedEntryRecord, ...]:
        self._asked("signed", account_ref)
        return tuple(self.entries)

    def states(self, account_ref: str) -> tuple[CommandState, ...]:
        self._asked("states", account_ref)
        return tuple(
            CommandState(
                command_id=command_id,
                kind="order",
                account_ref=account_ref,
                created_at=NOW,
                expires_at=NOW + timedelta(minutes=1),
                seq=1,
                status=status,
                reason=None,
                noted_at=NOW,
                clock_stepped_back=False,
            )
            for command_id, status in self.statuses.items()
        )

    def numbers_before(self, command_ids: Iterable[UUID]) -> Mapping[UUID, frozenset[int] | None]:
        wanted = list(command_ids)
        self._asked("before", wanted)
        return {one: self.before[one] for one in wanted if self.statuses[one] is not S.PENDING}

    def read(self) -> tuple[EntryRecord, ...]:
        return EntryRecords(A, signed=self.signed, states=self.states, numbers_before=self.numbers_before)()


@pytest.mark.parametrize("status", [S.SENDING, S.UNKNOWN])
def test_an_entry_without_an_outcome_comes_with_its_volume_and_its_list(status: CommandStatus) -> None:
    base = Base()
    base.add(status, before=[7, 8])
    assert base.read() == (
        EntryRecord(
            symbol="EURUSD",
            side=Side.BUY,
            status=status,
            volume=Decimal("0.05"),
            numbers_before=frozenset({7, 8}),
        ),
    )


@pytest.mark.parametrize(("before", "read"), [(None, None), ([], frozenset())], ids=["absente", "vide"])
def test_a_list_never_written_is_not_an_empty_list(before: list[int] | None, read: frozenset[int] | None) -> None:
    base = Base()
    base.add(S.UNKNOWN, before=before)
    assert [one.numbers_before for one in base.read()] == [read]


def test_the_list_is_read_only_when_it_can_decide_something() -> None:
    base = Base()
    base.add(S.FILLED, 41, before=[1])
    base.add(S.REJECTED, before=[1])
    base.add(S.PENDING)
    base.read()
    assert [name for name, _ in base.calls] == ["signed", "states"]


def test_only_the_doubtful_entries_ask_for_their_list_and_each_gets_its_own() -> None:
    base = Base()
    settled = base.add(S.FILLED, 41, before=[1])
    unknown = base.add(S.UNKNOWN, before=[2])
    lost = base.add(S.FILLED, before=[3])
    read = base.read()
    assert base.calls[-1] == ("before", [unknown, lost])
    assert settled not in (unknown, lost)
    assert [one.numbers_before for one in read] == [None, frozenset({2}), frozenset({3})]
    assert [one.numbers for one in read] == [frozenset({41}), frozenset(), frozenset()]


@pytest.mark.parametrize(
    ("status", "confirmed"),
    [(S.SENT, True), (S.FILLED, True), (S.PARTIALLY_FILLED, True), (S.UNKNOWN, False), (S.REJECTED, False)],
)
def test_a_stop_is_confirmed_only_by_an_executed_entry(status: CommandStatus, confirmed: bool) -> None:
    base = Base()
    base.add(status, 41, before=[])
    assert [one.confirmed_stop for one in base.read()] == [Decimal("1.0900") if confirmed else None]


@pytest.mark.parametrize("name", ["signed", "states", "before"])
def test_a_reading_that_fails_gives_no_partial_list(name: str) -> None:
    base = Base()
    base.add(S.UNKNOWN, before=[])
    base.failing = name
    with pytest.raises(CommandJournalError):
        base.read()


def test_an_entry_without_a_state_is_refused() -> None:
    base = Base()
    base.statuses.pop(base.add(S.FILLED, 41))
    with pytest.raises(RecordIntegrityError):
        base.read()
