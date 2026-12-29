"""Les entrées XM qu'aucun fait du courtier ne sauverait : refusées sous leur vraie cause, sans rien lire."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.factories import NOW, intent
from tests.unit.test_xm_entry_refusals import Judge, refused
from traderia.control_service.earlier_intents import EarlierIntents
from traderia.control_service.outcomes import Judged, JudgementLog, NotJudgedCode
from traderia.control_service.xm_entry_refusals import FactlessRefusals
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

A = "xm-demo-a"
N = NotJudgedCode
ENDED = {"expires_at": NOW + timedelta(seconds=5)}


def layered(held: bool = False, seconds: float = 0) -> tuple[FactlessRefusals, Judge, JudgementLog]:
    judge, log, clock = Judge(), JudgementLog(), FixedClock(NOW)
    clock.advance(seconds)
    return FactlessRefusals(judge, log, account_ref=A, clock=clock, held=lambda _intent_id: held), judge, log


@pytest.mark.parametrize(
    ("over", "held", "code"),
    [
        ({"account_ref": "xm-demo-b"}, False, N.ACCOUNT_UNEXPECTED),
        (ENDED, False, N.INTENT_EXPIRED),
        ({}, True, N.EARLIER_INTENT_UNPROVEN),
        ({"account_ref": "xm-demo-b"} | ENDED, True, N.ACCOUNT_UNEXPECTED),
        (ENDED, True, N.INTENT_EXPIRED),
    ],
    ids=["autre-compte", "echue", "retenue", "les-trois", "echue-et-retenue"],
)
def test_each_cause_is_told_by_its_own_name(over: dict[str, Any], held: bool, code: NotJudgedCode) -> None:
    layer, judge, log = layered(held, seconds=5)
    wanted = intent(**over)
    assert layer.why(wanted) is code and not log.not_judged  # demander ne compte rien
    assert refused(layer.judge(wanted)) == (code, None)
    assert judge.asked == [] and dict(log.not_judged) == {(code, None): 1}


def test_an_intent_with_none_of_them_reaches_the_judge() -> None:
    layer, judge, log = layered(seconds=4.9)
    wanted = intent(**ENDED)
    assert layer.why(wanted) is None
    assert isinstance(layer.judge(wanted), Judged) and judge.asked == [wanted] and not log.not_judged


def test_an_earlier_intent_is_asked_about_the_one_that_is_judged() -> None:
    asked: list[UUID] = []

    def held(intent_id: UUID) -> bool:
        asked.append(intent_id)
        return False

    layer = FactlessRefusals(Judge(), JudgementLog(), account_ref=A, clock=FixedClock(NOW), held=held)
    layer.why(wanted := intent())
    assert asked == [wanted.intent_id]


# --- ce que retient une intention d'avant le démarrage ----------------------------------------------------------------


def unsettled(*known: UUID) -> Callable[[], frozenset[UUID]]:
    return lambda: frozenset(known)


def test_only_another_unsettled_intent_holds_this_one() -> None:
    own, other = uuid4(), uuid4()
    for waiting, held in (({own}, False), ({own, other}, True), ({other}, True)):
        assert EarlierIntents(Judge(), waiting=unsettled(*waiting)).holds(own) is held


def test_unreadable_outcomes_do_not_hold_it_here() -> None:
    """Le contrôle après le jugement le dit, sous son nom : « lecture en échec »."""
    earlier = EarlierIntents(Judge(), waiting=lambda: None)
    wanted = intent()
    assert earlier.holds(wanted.intent_id) is False
    assert refused(earlier.judge(wanted))[0] is N.READ_FAILED


def test_once_every_earlier_intent_is_settled_nothing_is_read_again() -> None:
    read: list[int] = []

    def waiting() -> frozenset[UUID]:
        read.append(1)
        return frozenset()

    earlier = EarlierIntents(Judge(), waiting=waiting)
    assert not earlier.holds(uuid4()) and not earlier.holds(uuid4())
    assert isinstance(earlier.judge(intent()), Judged) and len(read) == 1
