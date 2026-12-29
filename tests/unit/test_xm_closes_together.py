"""Plusieurs fermetures dues ensemble, par la boucle XM assemblée : quand part la dernière (ADR 0024, amendement 2).

Le connecteur n'a que neuf envois par minute, un toutes les trois secondes. ``tests/xm_reserve_support.py`` compte
chaque lecture et chaque envoi dans le vrai limiteur, et vérifie les plafonds à chaque fois. Les durées s'écrivent sur
la sortie de l'essai (``pytest -rP``). Prix inventés ; résultat ``SIMULATED``, qui ne mesure rien chez XM.
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

import pytest

from tests.fake_broker_support import FX, GOLD
from tests.simulation_support import SESSION
from tests.unit.test_xm_assembly import Service
from tests.xm_reserve_support import MINUTE, PAUSE, SENDS_PER_MINUTE, Counted, TwoSymbols
from traderia.control import exit_issuance
from traderia.control_service.xm_loop import XmState
from traderia.core.contracts.enums import CommandStatus, KillSwitchLevel, KillSwitchOrigin

pytestmark = pytest.mark.unit

WARM_UP = 90.0
ENOUGH = 60  # passages
NEXT_PASS = 15.0  # secondes : la pause, les lectures du passage, puis celles de la fermeture
BEATEN_FOR = 20.0  # secondes pendant lesquelles un battement du bail laisse partir une sortie


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> TwoSymbols:
    built = TwoSymbols(tmp_path)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: built.signed)
    return built


@pytest.fixture
def quota(world: TwoSymbols, monkeypatch: pytest.MonkeyPatch) -> Counted:
    return Counted(world, monkeypatch)


@pytest.fixture
def service(world: TwoSymbols, quota: Counted) -> Service:
    world.opens()  # une position saine, avec son stop
    built = Service(world)
    quota.passes(built, WARM_UP)
    assert built.state is XmState.OPEN and quota.sends == []
    return built


def all_leave(quota: Counted, service: Service, tickets: list[int]) -> float:
    """Passage après passage, jusqu'à la dernière. Rend la durée du passage le plus long, sans la pause."""
    longest = 0.0
    for _ in range(ENOUGH):
        if set(quota.closed) >= set(tickets):
            return longest
        before = quota.now()
        quota.passes(service, PAUSE)
        longest = max(longest, quota.now() - before - PAUSE)
    pytest.fail(f"fermetures jamais parties : {set(tickets) - set(quota.closed)}")


def said(what: str, seconds: float) -> None:
    sys.stdout.write(f"{what} : {seconds:.1f} s\n")


def close_everything(world: TwoSymbols) -> None:
    world.kill_switch.trigger(
        origin=KillSwitchOrigin.CONNECTOR,
        cause="TEST_CAUSE",
        level=KillSwitchLevel.CLOSE_ALL_AND_LOCK,
        account_refs=(SESSION,),
    )


def healthy_one(world: TwoSymbols) -> int:
    """La position du banc, qui a son stop."""
    [ticket] = [one.ticket for one in world.broker.positions() if one.stop_loss is not None]
    return ticket


def six_with_one_refused(world: TwoSymbols, quota: Counted) -> tuple[int, list[int]]:
    """Six positions perdent leur stop. Rend celle dont la fermeture sera refusée trois fois, puis les cinq autres."""
    *others, refused = [world.bare(FX) for _ in range(6)]
    quota.refused[refused] = 3
    return refused, others


def ends(world: TwoSymbols) -> Counter[CommandStatus]:
    return Counter(world.moves[command_id].status for command_id in world.commands)


@pytest.mark.parametrize(
    ("count", "just_before"),
    [
        pytest.param(6, 0, id="six"),
        pytest.param(6, 3, id="six-apres-trois-ordres"),
        pytest.param(7, 0, id="sept"),
        pytest.param(9, 0, id="neuf"),
    ],
)
def test_the_last_of_several_closes_leaves_in_time(
    world: TwoSymbols, quota: Counted, service: Service, count: int, just_before: int
) -> None:
    quota.ordinary_sends(just_before)
    tickets, since = [world.bare(FX) for _ in range(count)], quota.now()
    longest = all_leave(quota, service, tickets)
    last = max(quota.closed[ticket] for ticket in tickets) - since
    said(f"{count} fermetures, {just_before} ordres juste avant, la dernière", last)
    said("passage le plus long", longest)
    assert last < MINUTE and longest < BEATEN_FOR
    assert ends(world) == {CommandStatus.FILLED: count}  # une seule commande par position : aucune signée pour rien
    assert quota.slept_too_long() == []


@pytest.mark.parametrize(
    ("just_before", "at_most"),
    [pytest.param(0, 70.0, id="sans-ordre-avant"), pytest.param(3, 90.0, id="apres-trois-ordres")],
)
def test_the_same_close_refused_three_times_leaves_at_the_fourth(
    world: TwoSymbols, quota: Counted, service: Service, just_before: int, at_most: float
) -> None:
    """Six positions en tout, dont celle du banc : c'est l'arrêt « tout fermer ». Trois refus prennent trois places de
    plus. Avec trois ordres juste avant, la minute est pleine : cette fermeture dépasse alors soixante secondes, et les
    autres non."""
    healthy = healthy_one(world)
    quota.ordinary_sends(just_before)
    *others, refused = [world.bare(FX) for _ in range(5)]
    quota.refused[refused] = 3
    close_everything(world)
    since = quota.now()
    tickets = [healthy, *others, refused]
    all_leave(quota, service, tickets)
    last = quota.closed[refused] - since
    said(f"une fermeture sur six refusée trois fois, {just_before} ordres juste avant", last)
    assert last < at_most and quota.refused[refused] == 0
    assert max(quota.closed[ticket] for ticket in tickets if ticket != refused) - since < MINUTE
    assert ends(world)[CommandStatus.FILLED] == 6 and len(world.commands) == 9


def test_a_refused_close_leaves_its_place_to_a_position_that_has_none_yet(
    world: TwoSymbols, quota: Counted, service: Service
) -> None:
    """Une septième position a encore son stop, mais sa fermeture peut devenir due à tout moment. Après huit envois, la
    fermeture refusée trois fois lui laisse le neuvième : elle attend la minute suivante, et l'alerte le dit."""
    healthy, since = healthy_one(world), quota.now()
    refused, others = six_with_one_refused(world, quota)
    fewest = SENDS_PER_MINUTE
    for _ in range(ENOUGH):
        if refused in quota.closed:
            break
        quota.passes(service, PAUSE)
        fewest = min(fewest, quota.places_left())
    waited = quota.closed[refused] - since
    said("une fermeture sur six refusée trois fois, à côté d'une septième position", waited)
    assert fewest == 1 and len(quota.sends) == SENDS_PER_MINUTE
    assert quota.closed[refused] - quota.sends[0] >= MINUTE and waited < 80.0
    assert max(quota.closed[ticket] for ticket in others) - since < MINUTE and healthy not in quota.closed
    late = {line["position_ticket"] for _, line in service.lines if line["event"] == "exit_alert.overdue"}
    assert late == {refused} and quota.slept_too_long() == []


def test_the_place_left_by_a_refused_close_lets_the_seventh_position_leave_at_once(
    world: TwoSymbols, quota: Counted, service: Service
) -> None:
    healthy = healthy_one(world)
    refused, others = six_with_one_refused(world, quota)
    for _ in range(ENOUGH):
        if not quota.refused[refused]:
            break
        quota.passes(service, PAUSE)
    assert set(quota.closed) == set(others) and quota.places_left() == 1
    close_everything(world)
    since = quota.now()
    all_leave(quota, service, [healthy])
    waited = quota.closed[healthy] - since
    said("la septième, à la place laissée", waited)
    assert waited < NEXT_PASS and refused not in quota.closed


@pytest.mark.parametrize("stuck", [1, 3])
def test_a_close_refused_twice_leaves_beside_others_that_always_fail(
    world: TwoSymbols, quota: Counted, service: Service, stuck: int
) -> None:
    """Sans stop, et leurs caractéristiques illisibles : rien ne se signe pour elles, donc aucun délai ne les arrête, et
    elles recommencent à chaque passage. L'autre a son stop, et le courtier la refuse deux fois."""
    healthy = healthy_one(world)
    quota.missing.add(("symbol_info", GOLD))
    failing = [world.bare(GOLD) for _ in range(stuck)]
    quota.passes(service, MINUTE)
    quota.refused[healthy] = 2
    close_everything(world)
    since = quota.now()
    all_leave(quota, service, [healthy])
    waited = quota.closed[healthy] - since
    said(f"refusée deux fois, à côté de {stuck} toujours en échec", waited)
    assert waited < MINUTE and quota.refused[healthy] == 0
    assert {ticket for _, ticket in quota.opened} == {healthy, *failing}  # les autres ont bien pris leur tour


def test_a_stop_lost_during_a_long_pass_is_seen_in_time(world: TwoSymbols, quota: Counted, service: Service) -> None:
    """Une septième position perd son stop pendant que les premières fermetures partent."""
    lost: list[tuple[int, float]] = []
    quota.at_first_close = lambda: lost.append((world.bare(FX), quota.now()))
    first = [world.bare(FX) for _ in range(6)]
    all_leave(quota, service, first)
    [(ticket, since)] = lost
    all_leave(quota, service, [ticket])
    waited = quota.closed[ticket] - since
    said("stop perdu pendant le passage", waited)
    assert waited < MINUTE


def test_the_tenth_send_of_a_minute_waits_for_the_next_one(world: TwoSymbols, quota: Counted, service: Service) -> None:
    """Le plafond ne bouge pas : à dix, la dernière dépasse la minute."""
    tickets, since = [world.bare(FX) for _ in range(SENDS_PER_MINUTE + 1)], quota.now()
    all_leave(quota, service, tickets)
    left = sorted(quota.sends)
    said("dix fermetures, la neuvième", left[-2] - since)
    said("dix fermetures, la dernière", left[-1] - since)
    assert len(left) == SENDS_PER_MINUTE + 1 and left[-2] - since < MINUTE
    assert left[-1] - left[0] >= MINUTE and left[-1] - since < 90.0
    assert quota.slept_too_long() == []  # la boucle n'a pas dormi jusque-là


def test_no_entry_is_even_looked_at_while_a_close_waits(world: TwoSymbols, quota: Counted, service: Service) -> None:
    """Une entrée prendrait une des neuf places."""
    tickets = [world.bare(FX) for _ in range(6)]
    while not quota.opened:
        quota.passes(service, PAUSE)
    asked = service.intents.asked
    assert asked > 0 and set(quota.closed) < set(tickets)
    all_leave(quota, service, tickets)
    assert service.intents.asked == asked
