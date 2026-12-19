"""Le juge des entrées lit les sorties dues du compte (173-Q3, décision du propriétaire du 2026-12-18 à 11:40).

« Aucune nouvelle entrée sur un compte lorsqu'une sortie reste due. » La lecture se fait au début de la passe, comme
celle des entrées sans issue ; une lecture absente ou en échec arrête le jugement, jamais « aucune sortie due ». Le juge
ne voit que des intentions d'entrée : aucune sortie ne passe par lui, aucune n'est retenue par cette règle.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from structlog.testing import capture_logs

from tests.control_service_support import B, World
from tests.factories import NOW
from tests.unit.test_control_service_judge import N, decided, names, refused, untouched
from traderia.control.exits import ExitDuty, HeldExit, IssuedExit
from traderia.control.risk.engine import RiskInputCode
from traderia.control_service.outcomes import ReadPiece
from traderia.core.contracts.enums import ManagementReason

pytestmark = pytest.mark.unit


def held(ticket: int, *, account_ref: str = "xm-demo-a", done_at: timedelta | None = None) -> HeldExit:
    duty = ExitDuty(
        account_ref=account_ref,
        position_ticket=ticket,
        reason=ManagementReason.MISSING_STOP,
        commands=(IssuedExit(command_id=uuid4(), expires_at=NOW + timedelta(seconds=30)),),
    )
    return HeldExit(duty=duty, done_at=None if done_at is None else NOW + done_at)


def test_exits_due_are_read_at_the_start_of_the_pass_right_after_the_unsettled_entries() -> None:
    world = World()
    decided(world)
    assert names(world)[:3] == ["broker_facts", "unsettled_entries", "exits_due"]
    assert ("exits_due", NOW) in world.calls  # le début de la passe, pas sa fin


def test_an_exit_due_on_the_account_stops_the_judgement() -> None:
    """Comme une entrée sans issue : aucune décision, et le registre suit seulement les faits lus."""
    world = World(exits=[held(7)])
    refused(world, N.RISK_INPUT_UNKNOWN, RiskInputCode.EXIT_DUE)
    assert names(world)[-1] == "record"


def test_an_exit_due_on_another_account_does_not_stop_this_one() -> None:
    decided(World(exits=[held(7, account_ref=B)]))


def test_a_missing_reading_of_exits_due_judges_nothing() -> None:
    """Une valeur inconnue n'est jamais zéro : sans lecture, aucune entrée."""
    world = World(over={"exits_due": None})
    refused(world, N.READ_FAILED, ReadPiece.EXITS_DUE)
    assert untouched(world)


def test_a_reading_of_exits_due_that_raises_judges_nothing_and_its_text_is_not_logged() -> None:
    world = World(broken={"exits_due"})
    with capture_logs() as logs:
        refused(world, N.READ_FAILED, ReadPiece.EXITS_DUE)
    assert untouched(world)
    failures = [e for e in logs if e["event"] == "control_reading_failed"]
    assert [(e["piece"], e["error_type"]) for e in failures] == [(ReadPiece.EXITS_DUE.value, "RuntimeError")]
    assert "12345678" not in repr(logs)


def test_an_exit_done_during_the_reading_still_blocks_the_judgement() -> None:
    """Sa fin est connue quand on la demande, mais la position pouvait encore être dans les positions lues."""
    world = World(slow={"broker_facts": 2}, exits=[held(7, done_at=timedelta(seconds=1))])
    refused(world, N.RISK_INPUT_UNKNOWN, RiskInputCode.EXIT_DUE)
    world.slow = {}
    world.clock.advance(5)
    decided(world)
