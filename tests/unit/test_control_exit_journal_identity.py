"""Every positions snapshot and every exit event says which account it belongs to (1.7.3, S5, plan v1.2 U1-U4).

``positions_read(account_ref, snapshot)`` used to receive the account apart from the snapshot, so a snapshot of one
account could be read as another's. The snapshot now carries ``account_ref``, filled by ``read_snapshot``; a snapshot
of another account is refused (critical log, nothing changes, it does not count towards a proof of absence), and a
proof of absence is never built from two readings of different accounts. An exit decided for an account the recovery
does not hold writes nothing.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from traderia.control.absence import AbsenceWatch, GoneProof, PositionsSnapshot, read_snapshot
from traderia.control.exit_book import ExitDone, ExitOpened, MemoryExitDutyStore
from traderia.control_service.exit_recovery import ExitRecovery, RecoveryPhase
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ports import BrokerPosition, FixedClock

pytestmark = pytest.mark.unit

A = "xm-demo-a"
B = "xm-demo-b"


def snap(*present: int, account: str = A, wall: float = 1) -> PositionsSnapshot:
    return PositionsSnapshot(
        account_ref=account,
        reading_id=uuid4(),
        at=NOW + timedelta(seconds=wall),
        monotonic=500 + wall,
        tickets=frozenset(present),
    )


def rebuilt(*tickets: int, accounts: frozenset[str] = frozenset({A})) -> tuple[ExitRecovery, MemoryExitDutyStore]:
    store = MemoryExitDutyStore()
    for ticket in tickets:
        store.append(ExitOpened(account_ref=A, position_ticket=ticket, reason=ManagementReason.MISSING_STOP, at=NOW))
    rec = ExitRecovery(store, FixedClock(NOW + timedelta(seconds=30)), accounts=accounts)
    assert rec.rebuild()
    return rec, store


def endings(store: MemoryExitDutyStore) -> list[ExitDone]:
    return [e for e in store.events() if isinstance(e, ExitDone)]


class NoPositions:
    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        return ()


# --- U1 ---------------------------------------------------------------------------------------------------------------


def test_read_snapshot_writes_the_account_into_the_snapshot() -> None:
    snapshot = read_snapshot(NoPositions(), account_ref=A, clock=FixedClock(NOW), monotonic=lambda: 1.0)
    assert snapshot.account_ref == A
    assert snapshot.tickets == frozenset()


# --- U2 ---------------------------------------------------------------------------------------------------------------


def test_a_snapshot_of_another_account_is_refused_and_does_not_open_the_account() -> None:
    rec, store = rebuilt(7, accounts=frozenset({A, B}))
    with capture_logs() as logs:
        assert rec.positions_read(A, snap(account=B)) is False
    assert rec.phase(A) is RecoveryPhase.EXITS_ONLY
    assert endings(store) == []
    (entry,) = [e for e in logs if e["event"] == "exit_positions_account_mismatch"]
    assert entry["log_level"] == "critical"
    assert entry["account_ref"] == A
    assert entry["snapshot_account_ref"] == B


def test_a_snapshot_of_another_account_does_not_count_towards_a_proof() -> None:
    rec, store = rebuilt(7, accounts=frozenset({A, B}))
    assert rec.positions_read(A, snap(wall=1)) is True
    assert rec.positions_read(A, snap(account=B, wall=12)) is False
    assert endings(store) == [], "a reading of B never proves that A's position is gone"
    assert rec.positions_read(A, snap(wall=12)) is True
    (done,) = endings(store)
    assert done.account_ref == A and done.position_ticket == 7


# --- U3 ---------------------------------------------------------------------------------------------------------------


def test_a_proof_of_absence_is_never_built_from_two_accounts() -> None:
    with pytest.raises(ValueError, match="compte"):
        GoneProof(position_ticket=7, first=snap(wall=1), second=snap(account=B, wall=12))


def test_the_absence_watch_ignores_a_reading_of_another_account() -> None:
    watch = AbsenceWatch()
    assert watch.observe(A, 7, snap(wall=1)) is None
    assert watch.observe(A, 7, snap(account=B, wall=12)) is None
    proof = watch.observe(A, 7, snap(wall=12))
    assert proof is not None
    assert proof.first.account_ref == proof.second.account_ref == A


# --- U4 ---------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("rebuilt_first", [True, False], ids=["after-rebuild", "before-rebuild"])
def test_an_exit_for_an_account_the_recovery_does_not_hold_writes_nothing(rebuilt_first: bool) -> None:
    store = MemoryExitDutyStore()
    rec = ExitRecovery(store, FixedClock(NOW), accounts=frozenset({A}))
    if rebuilt_first:
        assert rec.rebuild()
    with capture_logs() as logs:
        rec.exit_decided(B, 7, ManagementReason.MISSING_STOP)
    assert store.events() == ()
    (entry,) = [e for e in logs if e["event"] == "exit_duty_foreign_account"]
    assert entry["log_level"] == "critical"
    assert entry["account_ref"] == B
