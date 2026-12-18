"""Une sortie décidée va jusqu'au bout malgré les pannes (jalon 1.7.2) : du service de contrôle au courtier factice.

La préparation échoue (quota, liaison), le processus meurt, la commande expire : le contrôle lit le motif dans le
journal durable, relit la position, puis signe une NOUVELLE commande. Aucune commande n'est jamais renvoyée.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from enum import StrEnum
from itertools import product
from uuid import UUID

import pytest

from tests.dispatch_support import Answer, CrashError, World
from tests.factories import HMAC_KEY, HMAC_KEY_ID, NOW, management
from tests.modification_support import no_previous_modification
from traderia.control.exits import CommandReading, ExitDuty, ExitStep, IssuedExit, PositionsReading, next_step
from traderia.control.keys import HmacKeyRing
from traderia.core.contracts.enums import CommandStatus, ManagementAction, ManagementReason
from traderia.core.ports import BrokerDisconnectedError, FixedClock
from traderia.mt5.dispatch import Dispatcher

pytestmark = pytest.mark.fault

RING = HmacKeyRing(HMAC_KEY_ID, {HMAC_KEY_ID: HMAC_KEY})
TICKET = 555


class Trouble(StrEnum):
    NO_QUOTA = "quota indisponible"
    LINK_DOWN = "liaison coupée"
    REFUSED = "refus du courtier"
    CRASH = "processus mort avant SENDING"
    ASLEEP = "passerelle arrêtée"


class Desk:
    """Contrôle, passerelle et courtier factice sur la même horloge ; un ``World`` par commande."""

    def __init__(self, troubles: tuple[Trouble, ...]) -> None:
        self.clock = FixedClock(NOW)
        self.troubles = list(troubles)
        self.worlds: dict[UUID, World] = {}
        self.duty = ExitDuty(
            account_ref="xm-demo-a", position_ticket=TICKET, reason=ManagementReason.RISK_ENGINE, commands=()
        )
        self.open = True
        self.alerts: list[str] = []

    # --- service de contrôle

    def control(self) -> ExitStep:
        now = self.clock.now()
        positions = PositionsReading(at=now, tickets=frozenset({TICKET} if self.open else ()))
        advice = next_step(self.duty, positions=positions, read=self.read, now=now)
        if advice.alert:
            self.alerts.append(advice.why)
        if advice.step is ExitStep.ISSUE:
            self.issue()
        return advice.step

    def read(self, command_id: UUID) -> CommandReading | None:
        world = self.worlds[command_id]
        assert world.current is not None
        reason = world.reasons[-1] if world.reasons else ""
        return CommandReading(status=world.current, at=world.moved_at, reason=reason)

    def issue(self) -> None:
        now = self.clock.now()
        command = RING.sign(
            management(
                reason=ManagementReason.RISK_ENGINE,
                management_intent_id=None,
                risk_decision_id=None,
                compliance_decision_id=None,
                action=ManagementAction.CLOSE,
                new_stop_loss=None,
                created_at=now,
                expires_at=now + timedelta(seconds=30),
            )
        )
        trouble = self.troubles.pop(0) if self.troubles else None
        world = World(command, Answer.REFUSED if trouble is Trouble.REFUSED else Answer.DONE)
        world.clock = self.clock
        world.moved_at = now

        def fail() -> None:
            raise BrokerDisconnectedError(str(trouble))

        if trouble in (Trouble.NO_QUOTA, Trouble.LINK_DOWN):
            world.on_prepare = fail
        self.worlds[command.command_id] = world
        issued = IssuedExit(command_id=command.command_id, expires_at=command.expires_at)
        self.duty = replace(self.duty, commands=(*self.duty.commands, issued))
        if trouble is not Trouble.ASLEEP:
            self.gateway(world, crash_at=1 if trouble is Trouble.CRASH else None)

    # --- passerelle

    def gateway(self, world: World, crash_at: int | None) -> None:
        world.restart(crash_at)
        worker = Dispatcher(
            journal=world,
            verify=world.verify,
            prepare=world.prepare,
            entry_doubts=world.entry_doubts,
            stop_move_unknown=world.stop_move_unknown,
            stop_state=world.stop_state,
            clock=self.clock,
            modifications=no_previous_modification(),
        )
        try:
            worker.dispatch(world.command)
        except CrashError:
            return
        if world.executed:
            self.open = False


@pytest.mark.parametrize("troubles", [(), *((t,) for t in Trouble), *product(Trouble, repeat=3)], ids=str)
def test_the_position_is_closed_in_the_end(troubles: tuple[Trouble, ...]) -> None:
    desk = Desk(troubles)
    step = desk.control()
    for _ in range(300):
        if step is ExitStep.DONE:
            break
        desk.clock.advance(1)
        step = desk.control()
    assert step is ExitStep.DONE and not desk.open
    assert len(desk.worlds) == len(troubles) + 1  # une nouvelle commande par échec, aucune de trop
    assert sum(world.executed for world in desk.worlds.values()) == 1
    assert all(world.sends <= 1 for world in desk.worlds.values())
    assert bool(desk.alerts) == bool(troubles)


@pytest.mark.parametrize("trouble", [Trouble.NO_QUOTA, Trouble.LINK_DOWN])
def test_a_failed_preparation_reaches_the_control_service_and_is_retried_within_seconds(trouble: Trouble) -> None:
    desk = Desk((trouble,))
    waited = 0
    while desk.control() is not ExitStep.DONE:
        desk.clock.advance(1)
        waited += 1
        assert waited <= 5
    first, second = desk.worlds.values()
    assert first.current is CommandStatus.REJECTED and first.sends == 0
    assert second.current is CommandStatus.FILLED and second.sends == 1
    assert any(trouble in alert for alert in desk.alerts)
