"""Quand les fermetures abîmées se relisent (``runtime.xm_damaged``) : le démarrage, chaque passage, et leurs échecs."""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

import pytest

from tests.unit.test_control_exit_issuance import held
from tests.unit.test_runtime_xm_failures import CUT, caused
from traderia.control_service.xm_loop import BaseLostError
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerPosition
from traderia.mt5.xm_settling import NOT_READ, OutcomesRead
from traderia.runtime.xm_damaged import DamageWatch
from traderia.runtime.xm_failures import XmFailures
from traderia.storage.db.records import DamagedClose, RecordError

pytestmark = pytest.mark.unit

PASS = 2.0


class Desk:
    """Chaque pièce note son appel ; l'essai dit laquelle échoue."""

    def __init__(self) -> None:
        self.now, self.steps = 1000.0, list[str]()
        self.unread: Exception | None = None
        self.state_unread: Exception | None = None
        self.positions: tuple[BrokerPosition, ...] | None = (held(),)
        self.told: list[frozenset[int]] = []
        self.damaged: frozenset[UUID] = frozenset()
        self.outcomes = OutcomesRead(settled=True)
        self.watch = DamageWatch(
            self,
            read=self.read,
            issuer=self,
            positions=lambda: self.positions,
            tell=self.told.append,
            failures=XmFailures(account_ref="xm-demo-a", lease_taken=lambda: False),
            monotonic=lambda: self.now,
        )

    def run(self) -> OutcomesRead:
        self.steps.append("issues")
        return self.outcomes

    def read(self) -> tuple[DamagedClose, ...]:
        self.steps.append("base")
        if self.unread is not None:
            raise self.unread
        return ()

    def look(self, damaged: Iterable[DamagedClose]) -> None:
        assert tuple(damaged) == ()
        self.steps.append("regard")

    def held_by_damage(self, positions: Iterable[BrokerPosition]) -> frozenset[int]:
        self.steps.append("positions")
        if self.state_unread is not None:
            raise self.state_unread
        return frozenset(one.ticket for one in positions)

    def passes(self, count: int) -> None:
        for _ in range(count):
            assert self.watch.run() is self.outcomes  # l'étape des issues rend toujours ce qu'elle a lu
            self.now += PASS


@pytest.fixture
def desk() -> Desk:
    return Desk()


def test_without_any_reason_the_base_is_read_once_and_the_positions_at_each_pass(desk: Desk) -> None:
    assert desk.watch.doubts()
    desk.passes(3)
    assert desk.steps == ["issues", "base", "regard", "positions", *["issues", "positions"] * 2]
    assert desk.watch.doubts() == () and desk.told == [frozenset({held().ticket})] * 3


def test_a_first_reading_that_fails_is_done_again_and_keeps_the_doubt(desk: Desk) -> None:
    """Après 10, 20 et 40 secondes, puis chaque minute. Les positions attendent aussi : leur fin serait inventée."""
    desk.unread = RecordError("lecture")
    desk.passes(35)
    assert desk.steps.count("base") == 3 and "positions" not in desk.steps
    assert desk.watch.doubts() and desk.told == []
    desk.unread = None
    desk.passes(30)
    assert desk.watch.doubts() == () and desk.steps.count("regard") == 1 and desk.told


@pytest.mark.parametrize("reason", ["ligne-abimee", "commande-pas-relue"])
def test_with_a_reason_the_base_is_read_again_every_minute(desk: Desk, reason: str) -> None:
    desk.passes(60)
    if reason == "ligne-abimee":
        desk.damaged = frozenset({uuid7()})
    else:
        desk.outcomes = OutcomesRead(settled=False, unproven=("CLOSE", NOT_READ))
    desk.passes(1)
    assert desk.steps.count("base") == 2  # tout de suite
    desk.passes(60)
    assert desk.steps.count("base") == 4


def test_a_reading_again_that_fails_opens_no_doubt_and_keeps_judging(desk: Desk) -> None:
    """La ligne abîmée ferme déjà les entrées par elle-même."""
    desk.passes(1)
    desk.damaged, desk.unread = frozenset({uuid7()}), RecordError("lecture")
    desk.passes(35)
    assert desk.watch.doubts() == () and len(desk.told) == 36


def test_a_state_that_cannot_be_read_says_nothing_of_the_positions(desk: Desk) -> None:
    desk.passes(1)
    desk.state_unread = RecordError("lecture")
    desk.passes(3)
    assert len(desk.told) == 1 and desk.watch.doubts() == ()


def test_positions_that_were_not_read_say_nothing(desk: Desk) -> None:
    desk.positions = None
    desk.passes(3)
    assert desk.told == [] and "positions" not in desk.steps


def test_no_position_at_all_is_a_reading_that_ends_the_alert(desk: Desk) -> None:
    desk.positions = ()
    desk.passes(1)
    assert desk.told == [frozenset()]


@pytest.mark.parametrize("step", ["base", "positions"])
def test_a_base_that_is_lost_stops_the_pass(desk: Desk, step: str) -> None:
    lost = caused(RecordError("liaison"), CUT)
    if step == "base":
        desk.unread = lost
    else:
        desk.state_unread = lost
    with pytest.raises(BaseLostError):
        desk.watch.run()


@pytest.mark.parametrize("step", ["base", "positions"])
def test_an_unforeseen_failure_is_never_hidden(desk: Desk, step: str) -> None:
    """La boucle doit verrouiller les entrées."""
    if step == "base":
        desk.unread = KeyError("défaut")
    else:
        desk.state_unread = KeyError("défaut")
    with pytest.raises(KeyError):
        desk.watch.run()
