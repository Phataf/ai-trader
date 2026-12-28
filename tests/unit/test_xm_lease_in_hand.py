"""Le bail prouvé assez récemment pour qu'une sortie parte (``runtime.xm_lease``) : quand il se bat de nouveau, et ce
qu'un battement manqué retient."""

from __future__ import annotations

import pytest
from structlog.testing import capture_logs

from tests.control_service_support import A
from tests.unit.test_runtime_xm_failures import CUT, STATEMENT_CUT, caused
from traderia.control_service.xm_loop import BaseLostError, Halt, ServiceHaltError
from traderia.mt5.lease_window import LEASE_SEND_WINDOW_SECONDS as LIMIT
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_lease import LeaseInHand
from traderia.storage.db.budget import LeaseError

pytestmark = pytest.mark.unit

BEGUN = 1000.0
SLOW_BASE = caused(LeaseError("délai"), STATEMENT_CUT)
LOST_BASE = caused(LeaseError("liaison"), CUT)


class Base:
    """Le bail en base, sur une horloge que l'essai avance. ``answers`` : la durée de chaque réponse."""

    def __init__(self) -> None:
        self.now = BEGUN
        self.answers = 0.0
        self.failing: Exception | None = None
        self.generation: int | None = None
        self.taken = False
        self.beats = 0

    def acquire(self) -> int:
        self._answer()
        self.generation = 1
        return self.generation

    def heartbeat(self) -> None:
        self.beats += 1
        self._answer()

    def _answer(self) -> None:
        self.now += self.answers
        if self.failing is not None:
            raise self.failing


@pytest.fixture
def base() -> Base:
    return Base()


@pytest.fixture
def lease(base: Base) -> LeaseInHand:
    """Pris une première fois, comme au démarrage."""
    failures = XmFailures(account_ref=A, lease_taken=lambda: base.taken)
    held = LeaseInHand(base, account_ref=A, failures=failures, monotonic=lambda: base.now)
    assert held.acquire() == 1 and held.generation == 1
    return held


@pytest.mark.parametrize(("age", "beats"), [(0.0, 0), (LIMIT - 0.5, 0), (LIMIT, 1), (LIMIT * 3, 1)])
def test_the_lease_is_beaten_again_only_when_its_proof_is_too_old(
    base: Base, lease: LeaseInHand, age: float, beats: int
) -> None:
    base.now += age
    with capture_logs() as logs:
        assert lease.ready() and lease.ready()
    assert base.beats == beats
    assert [line["event"] for line in logs] == ["xm_lease.beaten_again"] * beats


def test_a_lease_never_proven_here_is_beaten_before_anything_leaves(base: Base) -> None:
    failures = XmFailures(account_ref=A, lease_taken=lambda: False)
    held = LeaseInHand(base, account_ref=A, failures=failures, monotonic=lambda: base.now)
    assert held.proven_at() is None
    assert held.ready() and (base.beats, held.proven_at()) == (1, BEGUN)


def test_the_proof_of_a_lease_just_taken_dates_from_before_the_call(base: Base) -> None:
    failures = XmFailures(account_ref=A, lease_taken=lambda: False)
    held = LeaseInHand(base, account_ref=A, failures=failures, monotonic=lambda: base.now)
    base.answers = 3.0
    assert held.acquire() == 1 and held.proven_at() == BEGUN


def test_the_proof_dates_from_before_the_call(base: Base, lease: LeaseInHand) -> None:
    """Une base lente à répondre ne rajeunit pas la preuve."""
    base.now, base.answers = BEGUN + LIMIT, 3.0
    assert lease.ready() and lease.proven_at() == BEGUN + LIMIT
    lease.heartbeat()
    assert lease.proven_at() == BEGUN + LIMIT + 3.0


def test_a_missed_beat_is_asked_once_until_the_next_pass(base: Base, lease: LeaseInHand) -> None:
    """Chaque sortie attendrait sinon la même ligne occupée, l'une après l'autre."""
    base.now, base.failing = BEGUN + LIMIT, SLOW_BASE
    assert [lease.ready() for _ in range(3)] == [False] * 3
    assert (base.beats, lease.proven_at()) == (1, BEGUN)
    base.failing = None
    assert not lease.ready()  # même si la base va mieux
    base.failing = SLOW_BASE
    with pytest.raises(LeaseError):  # le passage suivant commence par un battement, qui manque aussi
        lease.heartbeat()
    base.failing = None
    assert lease.ready() and base.beats == 3


@pytest.mark.parametrize(("age", "asked"), [(LIMIT - 0.5, 0), (LIMIT, 1)])
def test_a_beat_missed_by_the_pass_itself_bars_no_exit(base: Base, lease: LeaseInHand, age: float, asked: int) -> None:
    """La preuve d'avant compte encore ; trop ancienne, la sortie redemande elle-même."""
    base.now, base.failing = BEGUN + age, SLOW_BASE
    with pytest.raises(LeaseError):
        lease.heartbeat()
    base.failing = None
    assert lease.ready() and base.beats == 1 + asked


def test_a_lost_base_interrupts_the_pass(base: Base, lease: LeaseInHand) -> None:
    base.now, base.failing = BEGUN + LIMIT, LOST_BASE
    with pytest.raises(BaseLostError):
        lease.ready()


def test_a_lease_taken_by_another_stops_the_service(base: Base, lease: LeaseInHand) -> None:
    base.now, base.failing, base.taken = BEGUN + LIMIT, LeaseError("pris"), True
    with pytest.raises(ServiceHaltError) as halted:
        lease.ready()
    assert halted.value.reason is Halt.LEASE_TAKEN and lease.proven_at() == BEGUN
