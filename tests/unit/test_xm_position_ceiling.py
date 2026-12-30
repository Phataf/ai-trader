"""Le service XM entier sous un mandat signé qui permet plus de six positions : il démarre, n'ouvre rien, le dit, et
ferme comme d'habitude. De même quand ce mandat arrive en route.

Banc de ``test_xm_assembly`` : courtier factice, base en mémoire. Tous les prix sont inventés. Résultat ``SIMULATED``,
qui ne mesure rien.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from itertools import pairwise
from typing import Any

import pytest

from tests.simulation_support import session_mandate
from tests.unit.test_xm_assembly import ENOUGH, PASS, Sent, Service, SessionWorld, sent, world
from traderia.control.registry import LastSigned
from traderia.control.risk.rules import RiskSettings
from traderia.control_service.xm_loop import XmState
from traderia.core.contracts import HoldingRules, Mandate, RiskLimits
from traderia.runtime.xm_assembly import ControlSide, XmRules
from traderia.runtime.xm_checks import EntryCheck
from traderia.storage.chained_log import LockTimeoutError

pytestmark = pytest.mark.unit
__all__ = ["sent", "world"]  # les montages du banc

ABOVE, WITHIN = "position_ceiling.mandate_above", "position_ceiling.mandate_within"
REASON = "MANDATE:mandat à 10 positions, 6 au plus par compte"


def allowing(positions: int, **over: Any) -> Mandate:
    return session_mandate(limits=RiskLimits(risk_per_trade=Decimal("0.02"), max_positions=positions), **over)


class Registry:
    """Le registre des mandats, relu à chaque passage : l'essai en change le contenu en route."""

    def __init__(self, world: SessionWorld) -> None:
        self._world, self.unread = world, False

    def last_signed_entries(self, now: datetime) -> list[LastSigned[Mandate]]:
        if self.unread:
            raise LockTimeoutError("verrou")
        return [LastSigned(self._world.mandate, expired=False)]


class LiveService(Service):
    def _control(self) -> ControlSide:
        self.registry = Registry(self.world)
        return replace(super()._control(), mandates=self.registry)

    def told(self, event: str) -> list[float]:
        return [at for at, line in self.lines if line["event"] == event]

    def refusals(self) -> tuple[str, ...]:
        return self.made.loop._steps.entry_doubts()

    def asks_for_intents(self) -> bool:
        """La file des intentions se lit seulement quand une entrée est permise."""
        asked = self.intents.asked
        self.passes(ENOUGH)
        return self.intents.asked > asked


def test_the_service_starts_opens_nothing_says_why_and_still_closes(world: SessionWorld, sent: Sent) -> None:
    world.mandate = allowing(10)
    service = LiveService(world)
    assert not service.asks_for_intents() and service.intents.asked == 0
    assert service.state is XmState.EXITS_ONLY and service.made.loop.view.exits_examined
    assert REASON in service.refusals()
    [line] = [line for _, line in service.lines if line["event"] == ABOVE]
    assert (line["mandate_id"], line["mandate_positions"]) == (world.mandate.mandate_id, 10)
    ticket = world.opens(stop_loss=None)
    service.passes(ENOUGH)
    assert sent.closes() == {ticket: 1} and world.broker.positions() == ()


def test_the_closes_that_this_mandate_itself_sets_still_leave(world: SessionWorld, sent: Sent) -> None:
    """La position a son stop : seule la durée de détention du mandat demande sa fermeture. Trop grand pour ouvrir, il
    compte toujours pour fermer."""
    world.mandate = allowing(10, holding=HoldingRules(max_holding_days=0))
    ticket = world.opens()
    service = LiveService(world)
    service.passes(ENOUGH)
    assert sent.closes() == {ticket: 1} and world.broker.positions() == ()
    assert len(service.told(ABOVE)) == 1 and service.intents.asked == 0


class LowerService(LiveService):
    @staticmethod
    def _rules(guardian_qualified: bool) -> XmRules:
        return replace(LiveService._rules(guardian_qualified), risk=RiskSettings(max_account_positions=3))


def test_a_lower_setting_applies_to_the_mandate_too(world: SessionWorld) -> None:
    """Le même nombre pour le mandat et pour le moteur de risque : les réglages du service, pas une constante."""
    world.mandate = allowing(5)
    service = LowerService(world)
    assert not service.asks_for_intents()
    [line] = [line for _, line in service.lines if line["event"] == ABOVE]
    assert (line["mandate_positions"], line["ceiling"]) == (5, 3)


def test_a_mandate_that_arrives_while_it_runs_closes_the_entries_at_once(world: SessionWorld, sent: Sent) -> None:
    world.mandate = allowing(6)
    service = LiveService(world)
    assert service.asks_for_intents() and service.state is XmState.OPEN and service.told(ABOVE) == []
    world.mandate = allowing(10)
    assert not service.asks_for_intents() and len(service.told(ABOVE)) == 1 and REASON in service.refusals()
    ticket = world.opens(stop_loss=None)
    service.passes(ENOUGH)
    assert sent.closes() == {ticket: 1} and world.broker.positions() == ()


def test_a_mandate_within_the_ceiling_ends_it_without_a_restart(world: SessionWorld) -> None:
    world.mandate = allowing(10)
    service = LiveService(world)
    service.passes(ENOUGH)
    world.mandate = allowing(6)
    assert service.asks_for_intents() and service.state is XmState.OPEN
    assert len(service.told(WITHIN)) == 1
    world.mandate = allowing(10)
    assert not service.asks_for_intents() and len(service.told(ABOVE)) == 2


def test_the_alert_of_the_service_before_ends_after_a_restart(world: SessionWorld) -> None:
    """Le bon mandat est signé pendant l'arrêt. Le nouveau service n'a rien dit : il écrit la fin, une fois."""
    world.mandate = allowing(10)
    before = LiveService(world)
    before.passes(ENOUGH)
    assert len(before.told(ABOVE)) == 1 and before.told(WITHIN) == []
    world.mandate = allowing(6)
    world.clock.advance(60)  # le bail du premier service est libre
    service = LiveService(world)
    assert service.asks_for_intents() and service.asks_for_intents()
    assert len(service.told(WITHIN)) == 1 and service.told(ABOVE) == []


def test_a_mandate_that_cannot_be_read_ends_nothing(world: SessionWorld) -> None:
    world.mandate = allowing(10)
    service = LiveService(world)
    service.passes(ENOUGH)
    service.registry.unread = True
    assert not service.asks_for_intents()
    service.registry.unread = False
    assert not service.asks_for_intents() and REASON in service.refusals()
    assert service.told(WITHIN) == []


def test_it_is_written_again_every_five_minutes_while_it_lasts(world: SessionWorld) -> None:
    world.mandate = allowing(10)
    service = LiveService(world)
    service.passes(650 // PASS)
    waits = [later - before for before, later in pairwise(service.told(ABOVE))]
    assert waits == [300, 300]


def test_the_other_reasons_about_the_mandate_still_count(world: SessionWorld) -> None:
    world.mandate = allowing(6)
    service = LiveService(world)
    service.passes(ENOUGH)
    service.refusing[EntryCheck.MANDATE] = ("expiré",)
    assert not service.asks_for_intents() and "MANDATE:expiré" in service.refusals()
