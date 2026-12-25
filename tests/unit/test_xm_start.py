"""Le démarrage prend dans l'ordre, et rend tout au premier refus (ADR 0058, § 7)."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from structlog.testing import capture_logs

from traderia.control_service.xm_start import StartStep, Taking, give_back, take_in_order

pytestmark = pytest.mark.unit

REF = "sim-s01"
SECRET = "texte-qui-ne-se-dit-pas"


class RefusedError(RuntimeError):
    """Le refus d'une étape."""


class StuckError(RuntimeError):
    """Ce qui a été pris ne se rend pas."""


class Steps:
    def __init__(self, *, refuses: StartStep | None = None, stuck: StartStep | None = None) -> None:
        self.refuses, self.stuck = refuses, stuck
        self.done: list[str] = []

    def taking(self, step: StartStep) -> Taking:
        def take() -> None:
            if step is self.refuses:
                raise RefusedError(SECRET)
            self.done.append(f"+{step.value}")

        return Taking(step, take, self.giving(step))

    def giving(self, step: StartStep) -> Callable[[], None]:
        def give() -> None:
            self.done.append(f"-{step.value}")
            if step is self.stuck:
                raise StuckError(SECRET)

        return give


ORDER = (StartStep.READ_LOCK, StartStep.TERMINAL, StartStep.LEASE, StartStep.CONNECTION)


def test_everything_is_taken_in_the_given_order_and_nothing_is_said() -> None:
    steps = Steps()
    with capture_logs() as logs:
        taken = take_in_order([steps.taking(one) for one in ORDER], account_ref=REF)
    assert steps.done == [f"+{one.value}" for one in ORDER] and logs == []
    give_back(taken)
    assert steps.done[len(ORDER) :] == [f"-{one.value}" for one in reversed(ORDER)]


@pytest.mark.parametrize("refuses", ORDER)
def test_a_refusal_gives_back_what_was_taken_and_takes_nothing_more(refuses: StartStep) -> None:
    steps = Steps(refuses=refuses)
    before = ORDER[: ORDER.index(refuses)]
    with capture_logs() as logs, pytest.raises(RefusedError):
        take_in_order([steps.taking(one) for one in ORDER], account_ref=REF)
    assert steps.done == [f"+{one.value}" for one in before] + [f"-{one.value}" for one in reversed(before)]
    assert logs == [
        {
            "event": "xm_service.start_refused",
            "log_level": "critical",
            "account_ref": REF,
            "reasons": [refuses.value],
            "error_type": "RefusedError",
        }
    ]
    assert SECRET not in str(logs)


def test_a_step_with_nothing_to_give_back_is_passed_over() -> None:
    steps = Steps(refuses=StartStep.CONNECTION)
    takings = [steps.taking(StartStep.LEASE), Taking(StartStep.SCOPE, tuple), steps.taking(StartStep.CONNECTION)]
    with pytest.raises(RefusedError):
        take_in_order(takings, account_ref=REF)
    assert steps.done == ["+LEASE", "-LEASE"]


@pytest.mark.parametrize("stuck", ORDER[:-1])
def test_one_that_cannot_be_given_back_never_keeps_the_others(stuck: StartStep) -> None:
    """Le bail resterait pris, et le propriétaire ne pourrait plus relancer."""
    steps = Steps(refuses=StartStep.CONNECTION, stuck=stuck)
    with pytest.raises(StuckError) as error:
        take_in_order([steps.taking(one) for one in ORDER], account_ref=REF)
    assert steps.done[3:] == ["-LEASE", "-TERMINAL", "-READ_LOCK"]
    causes, current = [], error.value.__context__
    while current is not None:
        causes.append(type(current))
        current = current.__context__
    assert RefusedError in causes  # le refus reste lisible sous l'échec


def test_a_brutal_stop_gives_everything_back() -> None:
    steps = Steps()

    def cut() -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        take_in_order([steps.taking(StartStep.LEASE), Taking(StartStep.CONNECTION, cut)], account_ref=REF)
    assert steps.done == ["+LEASE", "-LEASE"]
