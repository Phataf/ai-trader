"""Fermetures exigées par le mandat (``traderia.control_service.mandate_exits``) : week-end et durée maximale.

Les deux règles existent déjà (``control.risk.rules``) et ont leurs tests. Ici, leur branchement au carnet des
sorties : quelles positions, quel mandat, une seule inscription, et un échec visible quand rien n'a pu être décidé.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from structlog.testing import capture_logs

from tests.factories import mandate
from traderia.control.exit_book import ExitEvent, ExitOpened, ExitStoreError, MemoryExitDutyStore, ReasonAdded
from traderia.control.risk.rules import RiskSettings
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.mandate_exits import MandateExits
from traderia.core.contracts import Mandate, Side
from traderia.core.contracts.account import PositionState
from traderia.core.contracts.cycles import HoldingRules
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

A = "xm-demo-a"
MAGIC = 7001
THURSDAY = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
FRIDAY = datetime(2026, 12, 25, tzinfo=UTC)
CUTOFF = FRIDAY + timedelta(hours=18)
SECOND = timedelta(seconds=1)
RULE = ManagementReason.HOLDING_RULE


def position(ticket: int = 1, *, opened_at: datetime = THURSDAY, magic: int = MAGIC) -> PositionState:
    return PositionState(
        position_ticket=ticket,
        symbol="EURUSD",
        side=Side.BUY,
        volume_lots=Decimal("0.01"),
        open_price=Decimal("1.1000"),
        stop_loss=Decimal("1.0950"),
        opened_at=opened_at,
        magic=magic,
        profit=Decimal(0),
        swap=Decimal(0),
    )


class Journal(MemoryExitDutyStore):
    """``broken`` : l'écriture échoue sans rien écrire."""

    def __init__(self) -> None:
        super().__init__()
        self.broken = False

    def append(self, event: ExitEvent) -> int:
        if self.broken:
            raise ExitStoreError("coupure")
        return super().append(event)


class Bench:
    def __init__(self, now: datetime, *, holding: HoldingRules | None = None, signed: bool = True) -> None:
        self.clock = FixedClock(now)
        self.store = Journal()
        self.recovery = ExitRecovery(self.store, self.clock, accounts=frozenset({A}))
        assert self.recovery.rebuild()
        self.mandates = 0
        self.mandate: Mandate | None = mandate(holding=holding or HoldingRules()) if signed else None
        self.settings = RiskSettings()

    def exits(self) -> MandateExits:
        return MandateExits(
            self.recovery, account_ref=A, magic=MAGIC, mandate=self.read, settings=self.settings, clock=self.clock
        )

    def read(self) -> Mandate | None:
        self.mandates += 1
        return self.mandate

    def decide(self, *positions: PositionState, offset: int | None = 7200) -> bool:
        return self.exits().decide(positions, server_offset_seconds=offset)

    def due(self) -> list[int]:
        assert self.recovery.book is not None
        return [duty.position_ticket for duty in self.recovery.book.open_duties(A)]


# --- week-end ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("now", "due"),
    [
        (THURSDAY, []),
        (CUTOFF - SECOND, []),
        (CUTOFF, [1, 2]),
        (FRIDAY + timedelta(days=1), [1, 2]),
        (FRIDAY + timedelta(days=2, hours=22, minutes=5), [1, 2]),
        (FRIDAY + timedelta(days=3), []),
    ],
    ids=["thursday", "a-second-before", "cutoff", "saturday", "sunday-reopening", "monday"],
)
def test_every_position_is_due_from_the_friday_cutoff(now: datetime, due: list[int]) -> None:
    bench = Bench(now)
    assert bench.decide(position(1), position(2)) is True
    assert bench.due() == due


@pytest.mark.parametrize(("now", "due"), [(FRIDAY - SECOND, []), (FRIDAY, [1])], ids=["thursday-night", "friday"])
@pytest.mark.parametrize("unknown", ["offset", "cutoff"])
def test_an_unknown_offset_or_cutoff_closes_from_friday_midnight(now: datetime, due: list[int], unknown: str) -> None:
    bench = Bench(now)
    if unknown == "cutoff":
        bench.settings = RiskSettings(friday_cutoff_utc_minute=None)
    with capture_logs() as logs:
        assert bench.decide(position(), offset=None if unknown == "offset" else 7200) is True
    assert bench.due() == due
    told = [e for e in logs if e["event"] == "mandate_exits.decided"]
    assert [e["position_tickets"] for e in told] == ([due] if due else [])
    assert all("inconnu" in e["why"][0] for e in told)


def test_a_mandate_that_allows_the_weekend_closes_nothing() -> None:
    bench = Bench(CUTOFF, holding=HoldingRules(weekend_positions_allowed=True))
    assert bench.decide(position()) is True
    assert bench.due() == []


# --- durée maximale ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("days", "age", "due"),
    [
        (2, timedelta(days=2) - SECOND, []),
        (2, timedelta(days=2), [1]),
        (None, timedelta(days=300), []),
        (0, timedelta(0), [1]),  # lecture littérale : due dès l'ouverture
    ],
)
def test_a_position_is_due_at_its_exact_deadline(days: int | None, age: timedelta, due: list[int]) -> None:
    bench = Bench(THURSDAY, holding=HoldingRules(max_holding_days=days, weekend_positions_allowed=True))
    assert bench.decide(position(opened_at=THURSDAY - age)) is True
    assert bench.due() == due


def test_only_the_expired_position_is_due() -> None:
    bench = Bench(THURSDAY, holding=HoldingRules(max_holding_days=1))
    assert bench.decide(position(1), position(2, opened_at=THURSDAY - timedelta(days=1))) is True
    assert bench.due() == [2]


# --- une seule inscription --------------------------------------------------------------------------------------------


def test_two_rules_and_many_passes_write_one_event_at_the_first_decision() -> None:
    bench = Bench(CUTOFF, holding=HoldingRules(max_holding_days=1))
    with capture_logs() as logs:
        for _ in range(3):
            assert bench.decide(position()) is True
            bench.clock.advance(2)
    (event,) = bench.store.events()
    assert isinstance(event, ExitOpened)
    assert (event.reason, event.at) == (RULE, CUTOFF)
    told = [e for e in logs if e["event"] == "mandate_exits.decided"]
    assert len(told) == 1 and len(told[0]["why"]) == 2  # les deux motifs, dits une fois


def test_a_position_already_due_for_another_reason_gets_this_one_once() -> None:
    bench = Bench(CUTOFF)
    bench.recovery.exit_decided(A, 1, ManagementReason.MISSING_STOP)
    for _ in range(2):
        assert bench.decide(position()) is True
    assert [type(event) for event in bench.store.events()] == [ExitOpened, ReasonAdded]


def test_a_decided_exit_stays_due_after_the_weekend_and_under_a_new_mandate() -> None:
    bench = Bench(CUTOFF)
    assert bench.decide(position())
    bench.clock.advance(3 * 86_400)
    bench.mandate = mandate(version=2, supersedes_version=1, holding=HoldingRules(weekend_positions_allowed=True))
    assert bench.decide(position()) is True
    assert bench.due() == [1]


# --- mandat -----------------------------------------------------------------------------------------------------------


def test_without_a_mandate_nothing_is_decided_and_the_tickets_are_told() -> None:
    bench = Bench(CUTOFF, signed=False)
    with capture_logs() as logs:
        assert bench.decide(position(1), position(2)) is False
    assert bench.due() == []
    assert logs == [
        {
            "event": "mandate_exits.no_mandate",
            "log_level": "critical",
            "account_ref": A,
            "position_tickets": [1, 2],
        }
    ]


def test_no_position_reads_no_mandate() -> None:
    bench = Bench(CUTOFF, signed=False)
    assert bench.decide() is True
    assert bench.mandates == 0


# --- positions d'un autre programme -----------------------------------------------------------------------------------


def test_a_position_of_another_program_is_never_decided_and_degrades_the_pass() -> None:
    bench = Bench(CUTOFF)
    with capture_logs() as logs:
        assert bench.decide(position(1), position(2, magic=0)) is False
    assert bench.due() == [1]
    foreign = [e for e in logs if e["event"] == "mandate_exits.foreign_position"]
    assert [(e["log_level"], e["position_tickets"]) for e in foreign] == [("critical", [2])]


def test_a_foreign_position_alone_reads_no_mandate_and_still_degrades() -> None:
    bench = Bench(THURSDAY)
    assert bench.decide(position(magic=0)) is False
    assert bench.mandates == 0


# --- écriture en échec ------------------------------------------------------------------------------------------------


def test_an_unwritten_decision_is_a_failure_and_is_taken_again() -> None:
    bench = Bench(CUTOFF)
    bench.store.broken = True
    assert bench.decide(position()) is False
    assert bench.store.events() == ()
    bench.store.broken = False
    assert bench.decide(position()) is True
    assert bench.due() == [1]
    assert [type(event) for event in bench.store.events()] == [ExitOpened]


def test_a_journal_not_read_back_yet_is_a_failure() -> None:
    bench = Bench(CUTOFF)
    bench.recovery = ExitRecovery(bench.store, bench.clock, accounts=frozenset({A}))
    assert bench.decide(position()) is False


def test_a_failing_reader_is_never_taken_for_a_missing_mandate() -> None:
    """Le lecteur rend ``None`` pour un échec connu ; une autre exception reste un défaut, que la boucle voit."""

    def crash() -> Mandate | None:
        raise ZeroDivisionError

    bench = Bench(CUTOFF)
    exits = MandateExits(
        bench.recovery, account_ref=A, magic=MAGIC, mandate=crash, settings=RiskSettings(), clock=bench.clock
    )
    with pytest.raises(ZeroDivisionError):
        exits.decide((position(),), server_offset_seconds=7200)


# --- instant où la sortie est devenue due -----------------------------------------------------------------------------


def test_the_book_keeps_the_first_instant_even_after_a_restart() -> None:
    bench = Bench(CUTOFF)
    bench.decide(position())
    bench.clock.advance(60)
    bench.recovery.exit_decided(A, 1, ManagementReason.RISK_ENGINE)
    again = ExitRecovery(bench.store, bench.clock, accounts=frozenset({A}))
    assert again.rebuild()
    for recovery in (bench.recovery, again):
        assert recovery.book is not None
        assert recovery.book.due_since(A, 1) == CUTOFF


def test_a_ticket_that_is_not_due_has_no_instant() -> None:
    bench = Bench(THURSDAY)
    assert bench.recovery.book is not None
    assert bench.recovery.book.due_since(A, 1) is None
