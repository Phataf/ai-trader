"""Quatre instants pour chaque fermeture due : constatée, partie, confirmée, réconciliée.

Par la boucle XM assemblée et le vrai limiteur (``tests/xm_reserve_support.py``). Sept cas : une position, six, dix,
six juste après trois envois, des refus, un stop absent, une reprise après panne. Chaque durée se compte depuis la
cause, qui est l'arrêt « tout fermer » ou la perte du stop, et s'écrit sur la sortie de l'essai (``pytest -rP``).

- **constatée** : la sortie est inscrite au carnet ;
- **partie** : la demande que le courtier accepte ; le premier envoi se dit à part, car il peut être refusé ;
- **confirmée** : la réponse est écrite au journal des commandes ;
- **réconciliée** : deux lectures prouvent que la position n'est plus là, et le carnet la termine.

Le courtier factice répond aussitôt, et un programme mort est relancé aussitôt : les vraies durées s'y ajoutent. Prix
inventés ; résultat ``SIMULATED``, qui ne mesure rien chez XM.
"""

from __future__ import annotations

import sys
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from tests.fake_broker_support import FX
from tests.simulation_support import SESSION
from tests.unit.test_xm_assembly import Service
from tests.unit.test_xm_recovery_fake_broker import Cut, Fault, Moment
from tests.xm_reserve_support import MINUTE, PAUSE, SENDS_PER_MINUTE, Counted, TwoSymbols
from traderia.control import exit_issuance
from traderia.control.exit_book import CommandIssued, ExitDone, ExitOpened
from traderia.control_service.xm_loop import XmState
from traderia.core.contracts.enums import CommandStatus, KillSwitchLevel, KillSwitchOrigin
from traderia.core.ports import BrokerRequest, BrokerTradeResult
from traderia.mt5.fake_broker import FakeBroker

pytestmark = pytest.mark.unit

WARM_UP = 90.0
ENOUGH = 80  # passages
SHORT_CUT = 20.0  # secondes sans base


class Timed(Counted):
    """Le même compteur. Il garde aussi l'heure de chaque envoi, position par position."""

    def __init__(self, world: TwoSymbols, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tries: defaultdict[int | None, list[float]] = defaultdict(list)
        super().__init__(world, monkeypatch)

    def sending(self, real: Callable[[FakeBroker, BrokerRequest], BrokerTradeResult]) -> Callable[..., Any]:
        send = super().sending(real)

        def timed(broker: FakeBroker, request: BrokerRequest) -> Any:
            before = len(self.sends)
            try:
                return send(broker, request)
            finally:
                self.tries[request.position_ticket] += self.sends[before:]

        return timed


@dataclass(frozen=True, slots=True)
class Times:
    """Secondes depuis la cause."""

    seen: float
    first: float
    sent: float
    confirmed: float
    settled: float
    tries: int

    def __str__(self) -> str:
        return (
            f"constatée {self.seen:.1f} | premier envoi {self.first:.1f} | partie {self.sent:.1f} | "
            f"confirmée {self.confirmed:.1f} | réconciliée {self.settled:.1f} | envois {self.tries}"
        )


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> TwoSymbols:
    built = TwoSymbols(tmp_path)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: built.signed)
    return built


@pytest.fixture
def quota(world: TwoSymbols, monkeypatch: pytest.MonkeyPatch) -> Timed:
    return Timed(world, monkeypatch)


@pytest.fixture
def service(world: TwoSymbols, quota: Timed) -> Service:
    world.opens()  # une position saine, avec son stop
    built = Service(world)
    quota.passes(built, WARM_UP)
    assert built.state is XmState.OPEN and quota.sends == []
    return built


def times(quota: Timed, ticket: int, since: float) -> Times:
    """Ce que gardent le carnet, le journal des commandes et le courtier, pour cette position."""
    world = quota.world
    events = [one for one in world.book.events() if one.position_ticket == ticket]
    issued = [one.command_id for one in events if isinstance(one, CommandIssued)]
    [seen] = [one.at for one in events if isinstance(one, ExitOpened)]
    [answered] = [world.moves[one].at for one in issued if world.moves[one].status is CommandStatus.FILLED]
    [settled] = [one.at for one in events if isinstance(one, ExitDone)]

    def after(at: datetime) -> float:
        return float((at - quota.start).total_seconds()) - since

    sent = [at - since for at in quota.tries[ticket]]
    return Times(
        seen=after(seen),
        first=sent[0],
        sent=sent[-1],
        confirmed=after(answered),
        settled=after(settled),
        tries=len(sent),
    )


def alerted(services: Iterable[Service], ticket: int) -> bool:
    """L'alerte des soixante secondes a nommé cette position."""
    return any(
        line["event"] == "exit_alert.overdue" and line["position_ticket"] == ticket
        for service in services
        for _, line in service.lines
    )


def measured(name: str, quota: Timed, services: list[Service], tickets: list[int], since: float) -> dict[int, Times]:
    """Laisse le dernier programme finir, écrit les durées, et vérifie leur ordre et l'alerte de chacune."""
    for _ in range(ENOUGH):
        if {one.position_ticket for one in quota.world.book.events() if isinstance(one, ExitDone)} >= set(tickets):
            break
        quota.passes(services[-1], PAUSE)
    else:
        pytest.fail(f"jamais réconciliées : parties {sorted(quota.closed)}, attendues {sorted(tickets)}")
    found = {ticket: times(quota, ticket, since) for ticket in tickets}
    in_order = sorted(found.values(), key=lambda one: one.sent)
    for which, one in {"la première": in_order[0], "la dernière": in_order[-1]}.items():
        sys.stdout.write(f"mesure : {name}, {which} | {one}\n")
    for ticket, one in found.items():
        assert 0 <= one.seen <= one.first <= one.sent <= one.confirmed <= one.settled
        if one.sent - one.seen >= MINUTE:
            assert alerted(services, ticket)
        elif one.settled - one.seen < MINUTE:
            assert not alerted(services, ticket)
    assert not {one.ticket for one in quota.world.broker.positions()} & set(tickets)
    return found


# --- marche normale ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Case:
    name: str
    count: int = 1
    just_before: int = 0  # envois partis juste avant la cause
    refusals: int = 0  # de la première position
    bare: bool = False  # la cause : un stop absent, et non l'arrêt « tout fermer »


CASES = {
    "une": Case("une position"),
    "six": Case("six positions", count=6),
    "dix": Case("dix positions, une de plus que la minute n'en permet", count=SENDS_PER_MINUTE + 1),
    "six-apres-trois-envois": Case("six positions, juste après trois envois", count=6, just_before=3),
    "un-refus": Case("une position, un refus", refusals=1),
    "trois-refus": Case("une position, trois refus", refusals=3),
    "un-stop-absent": Case("un stop absent", bare=True),
    "six-stops-absents": Case("six stops absents", count=6, bare=True),
}


def due(world: TwoSymbols, quota: Timed, service: Service, case: Case) -> list[int]:
    """Les positions du cas, puis sa cause, à l'instant où cette fonction rend la main."""
    if case.bare:
        quota.ordinary_sends(case.just_before)
        return [world.bare(FX) for _ in range(case.count)]
    healthy = [one.ticket for one in world.broker.positions()]
    tickets = healthy + [world.opens() for _ in range(case.count - len(healthy))]
    quota.passes(service, MINUTE)  # connues du programme, avec leur stop
    quota.ordinary_sends(case.just_before)
    world.kill_switch.trigger(
        origin=KillSwitchOrigin.CONNECTOR,
        cause="TEST_CAUSE",
        level=KillSwitchLevel.CLOSE_ALL_AND_LOCK,
        account_refs=(SESSION,),
    )
    return tickets


@pytest.mark.parametrize("case", CASES.values(), ids=CASES)
def test_each_close_is_seen_sent_confirmed_then_settled(
    world: TwoSymbols, quota: Timed, service: Service, case: Case
) -> None:
    """Seule la dixième dépasse la minute : le quota d'envoi n'a que neuf places. Son alerte le dit."""
    tickets = due(world, quota, service, case)
    since = quota.now()
    quota.refused[tickets[0]] = case.refusals
    found = measured(case.name, quota, [service], tickets, since)
    assert {ticket: one.tries for ticket, one in found.items()} == {
        ticket: 1 + (case.refusals if ticket == tickets[0] else 0) for ticket in tickets
    }
    assert (max(one.sent for one in found.values()) >= MINUTE) is (case.count > SENDS_PER_MINUTE)


# --- une reprise après panne ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("moment", "name"),
    [
        pytest.param(Moment.BEFORE_SENDING, "programme mort juste avant l'envoi", id="avant-l-envoi"),
        pytest.param(Moment.ANSWERED, "programme mort juste après l'envoi", id="apres-l-envoi"),
    ],
)
def test_a_close_survives_the_death_of_the_program(
    world: TwoSymbols, quota: Timed, service: Service, moment: Moment, name: str
) -> None:
    """Le suivant attend que le bail du mort soit libre. Jamais deux envois acceptés : le compteur l'interdit."""
    ticket, since = world.bare(FX), quota.now()
    world.faults = {moment: Fault.KILLED}
    with pytest.raises(Cut):
        quota.passes(service, MINUTE)
    found = measured(name, quota, [service, Service(world)], [ticket], since)
    assert found[ticket].tries == 1


def test_a_close_due_while_the_base_is_cut_leaves_once_it_is_back(
    world: TwoSymbols, quota: Timed, service: Service
) -> None:
    """Sans base, rien ne se lit ni ne part : le stop du courtier manque, et la fermeture attend son retour."""
    world.base_lost = True
    ticket, since = world.bare(FX), quota.now()
    quota.passes(service, SHORT_CUT)
    assert quota.sends == []
    world.base_lost = False
    found = measured("stop absent pendant 20 s sans base", quota, [service], [ticket], since)
    assert found[ticket].tries == 1
