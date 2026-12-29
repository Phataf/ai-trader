"""Les nouveaux essais laissent leur place d'envoi aux fermetures jamais tentées (ADR 0024, amendement 2, règle 10).

Le quota d'envoi du connecteur est de neuf demandes par minute, espacées de trois secondes. Des fermetures refusées sans
cesse le remplissent en moins de trente secondes : la suivante attendait alors la fin de la minute. Aucun plafond ne
bouge ici ; seul change qui attend. Prix inventés ; résultat ``SIMULATED``, qui ne mesure rien chez XM.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import pytest

from tests.fake_broker_support import FX, GOLD
from tests.unit.test_runtime_xm_exits import BARE, OURS, A, Bench
from tests.unit.test_xm_assembly import Service
from tests.xm_reserve_support import MINUTE, Counted, TwoSymbols
from traderia.control import exit_issuance
from traderia.control.exits import IssuedExit
from traderia.core.ids import uuid7

pytestmark = pytest.mark.unit

WARM_UP = 90.0
FOR_EVER = 10_000
PROMPT = 25.0
"""Secondes, avec deux comme avec six fermetures refusées : deux passages pour constater l'absence du stop, puis les
lectures. La plus longue mesurée dans ces essais est de 22,8 secondes ; la marge est donc de 2,2 secondes."""


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> TwoSymbols:
    built = TwoSymbols(tmp_path)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: built.signed)
    return built


def failing(world: TwoSymbols, monkeypatch: pytest.MonkeyPatch, count: int) -> tuple[Service, Counted, list[int]]:
    quota = Counted(world, monkeypatch)
    world.opens()  # une position saine, avec son stop
    service = Service(world)
    quota.passes(service, WARM_UP)
    stuck = [world.bare(GOLD) for _ in range(count)]
    quota.refused.update(dict.fromkeys(stuck, FOR_EVER))
    return service, quota, stuck


@pytest.mark.parametrize("count", [2, 6], ids=["deux-refusees", "six-refusees"])
@pytest.mark.parametrize("after", [15.0, 25.0, 35.0, 45.0, 60.0])
def test_a_close_never_tried_leaves_promptly_whatever_the_others_took(
    world: TwoSymbols, monkeypatch: pytest.MonkeyPatch, count: int, after: float
) -> None:
    service, quota, _stuck = failing(world, monkeypatch, count)
    quota.passes(service, after)
    ready, since = world.bare(FX), quota.now()
    quota.passes(service, MINUTE)
    assert set(quota.closed) == {ready}
    waited = quota.closed[ready] - since
    sys.stdout.write(f"{count} refusées sans fin depuis {after:.0f} s, la nouvelle : {waited:.1f} s\n")
    assert waited < PROMPT


def test_the_refused_closes_are_still_tried_again(world: TwoSymbols, monkeypatch: pytest.MonkeyPatch) -> None:
    """La place laissée à la position saine retarde un nouvel essai, elle ne l'arrête pas : le plafond du délai accordé
    est d'une minute, et chacune repart dans les deux minutes."""
    service, quota, stuck = failing(world, monkeypatch, 6)
    quota.passes(service, 4 * MINUTE)
    before = quota.refused.copy()
    quota.passes(service, 2 * MINUTE)
    assert all(quota.refused[ticket] < before[ticket] for ticket in stuck)


# --- combien de places ------------------------------------------------------------------------------------------------


def signed_once(bench: Bench) -> None:
    book = bench.recovery.book
    assert book is not None
    issued = IssuedExit(command_id=uuid7(), expires_at=bench.clock.now())
    book.issued(A, BARE.ticket, issued, now=bench.clock.now())


def test_only_the_positions_of_the_program_without_a_signed_close_keep_a_place() -> None:
    bench = Bench()
    bench.owe()
    by_hand = replace(OURS, ticket=99, identifier=99, magic=OURS.magic + 1)
    bench.held = (OURS, BARE, by_hand)
    bench.exits.begin()
    assert bench.exits.untried() == 0  # rien n'est encore lu à ce passage
    bench.look()
    assert bench.exits.untried() == 2
    signed_once(bench)
    assert bench.exits.untried() == 1


def test_a_position_renumbered_after_its_first_try_keeps_no_place() -> None:
    bench = Bench()
    bench.owe()
    bench.held = (replace(BARE, identifier=BARE.ticket),)
    bench.look()
    signed_once(bench)
    bench.held = (replace(BARE, ticket=BARE.ticket + 50, identifier=BARE.ticket),)
    bench.look()
    assert bench.exits.untried() == 0
