"""La réserve des lectures d'une fermeture due, dans la boucle XM assemblée (ADR 0024, amendements 1 et 2).

Chaque essai porte sur une ligne des preuves exigées par l'amendement 2. Le banc, ``tests/xm_reserve_support.py``,
compte chaque lecture dans le vrai limiteur, et vérifie à chaque fois les deux plafonds : jamais plus de 199 lectures
par minute, ni plus de 118 ordinaires. Prix inventés ; résultat ``SIMULATED``, qui ne mesure rien chez XM.
"""

from __future__ import annotations

from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from tests.fake_broker_support import FX, GOLD
from tests.unit.test_xm_assembly import Service
from tests.xm_reserve_support import MINUTE, PAUSE, Counted, TwoSymbols
from traderia.control import exit_issuance
from traderia.control_service.exit_alerts import WaitCause
from traderia.control_service.xm_loop import XmState
from traderia.mt5.exit_reads import READS_OF_A_CLOSE
from traderia.runtime.exit_sending import SignedExitSender

pytestmark = pytest.mark.unit

WARM_UP = 90.0  # le seau à jetons part vide, et une position sans stop se confirme en deux lectures
FOR_EVER = 10_000
ORDERS = 1  # rang de la liste des ordres dans les lectures d'une fermeture


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> TwoSymbols:
    built = TwoSymbols(tmp_path)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: built.signed)
    return built


@pytest.fixture
def quota(world: TwoSymbols, monkeypatch: pytest.MonkeyPatch) -> Counted:
    return Counted(world, monkeypatch)


def started(world: TwoSymbols, quota: Counted) -> Service:
    world.opens()  # une position saine, avec son stop
    service = Service(world)
    quota.passes(service, WARM_UP)
    assert service.state is XmState.OPEN and quota.reserved() == []
    return service


# --- ce qu'une fermeture demande --------------------------------------------------------------------------------------


def test_a_close_takes_exactly_the_reads_that_the_room_asks_for(world: TwoSymbols, quota: Counted) -> None:
    """Une lecture de plus dans l'envoi, et la place demandée ne suffirait plus."""
    service = started(world, quota)
    ticket = world.bare(FX)
    quota.passes(service, MINUTE)
    assert set(quota.closed) == {ticket}
    assert [one.name for one in quota.reserved()] == [
        *("positions", "open_orders", "symbol_info"),  # avant de signer
        *("account_info", "terminal_info"),
        *("account_info", "positions", "symbol_info"),
        *("account_info", "terminal_info"),
        "terminal_info",  # juste avant l'appel
    ]
    assert len(quota.reserved()) == READS_OF_A_CLOSE
    assert [one.block for one in quota.reserved()].count("due") == 3


def test_an_account_with_nothing_due_never_takes_the_reserve(world: TwoSymbols, quota: Counted) -> None:
    service = started(world, quota)
    quota.passes(service, 2 * MINUTE)
    assert quota.reserved() == [] and quota.opened == []


# --- des fermetures en échec ne vident pas la réserve des autres ------------------------------------------------------


@pytest.mark.parametrize("failing", ["symbol_info", "refusal"], ids=["caracteristiques-illisibles", "refusees"])
def test_six_exits_that_always_fail_never_hold_the_one_that_can_leave(
    world: TwoSymbols, quota: Counted, failing: str
) -> None:
    """La première cause échoue avant la signature, sans aucun délai entre deux essais ; l'autre, après."""
    service = started(world, quota)
    stuck = [world.bare(GOLD) for _ in range(6)]
    if failing == "refusal":
        quota.refused.update(dict.fromkeys(stuck, FOR_EVER))
    else:
        quota.missing.add((failing, GOLD))
    quota.passes(service, 2 * MINUTE)  # les six échouent déjà
    ready = world.bare(FX)
    quota.refused[ready] = 1  # refusée une fois, puis possible
    since = quota.now()
    quota.passes(service, 2 * MINUTE)
    assert set(quota.closed) == {ready}
    assert quota.closed[ready] - since < MINUTE  # l'alerte des fermetures en retard ne sonnerait pas pour elle
    assert quota.slept_too_long() == []


def test_closes_without_any_price_leave_at_the_price_of_their_position(world: TwoSymbols, quota: Counted) -> None:
    """Sans prix du symbole, une fermeture n'échoue plus : elle part au prix lu avec la position."""
    service = started(world, quota)
    quota.missing.add(("last_tick", GOLD))
    tickets = {world.bare(GOLD) for _ in range(6)}
    since = quota.now()
    quota.passes(service, MINUTE)
    assert set(quota.closed) == tickets and max(quota.closed.values()) - since < MINUTE
    assert quota.slept_too_long() == []


def test_the_reserve_goes_round_and_opens_once_per_exit_and_per_pass(world: TwoSymbols, quota: Counted) -> None:
    service = started(world, quota)
    stuck = {world.bare(GOLD) for _ in range(3)}
    quota.missing.add(("symbol_info", GOLD))
    quota.passes(service, 2 * MINUTE)
    served = [ticket for _, ticket in quota.opened]
    assert set(served) == stuck and len(served) > 2 * len(stuck)
    whole = served[: len(served) - len(served) % len(stuck)]
    assert whole == served[: len(stuck)] * (len(whole) // len(stuck))  # toujours dans le même tour
    for ticket in stuck:
        times = [at for at, one in quota.opened if one == ticket]
        assert all(after - before >= PAUSE for before, after in pairwise(times))


# --- une sortie qui ne peut rien signer -------------------------------------------------------------------------------


def test_an_exit_waiting_for_its_delay_reads_nothing(world: TwoSymbols, quota: Counted) -> None:
    """Après plusieurs refus, le délai dure : entre deux essais, le compte ne se relit que pour la boucle."""
    service = started(world, quota)
    before = len(quota.reads)
    quota.passes(service, MINUTE)
    quiet = len(quota.reads) - before
    ticket = world.bare(FX)
    quota.refused[ticket] = FOR_EVER
    quota.passes(service, 3 * MINUTE)  # délai au plafond d'une minute
    tried = len(quota.opened)
    while len(quota.opened) == tried:
        quota.passes(service, PAUSE)
    before, reserved, tried = len(quota.reads), len(quota.reserved()), len(quota.opened)
    quota.passes(service, MINUTE / 2)
    assert len(quota.opened) == tried and len(quota.reserved()) == reserved
    assert len(quota.reads) - before <= quiet / 2 + READS_OF_A_CLOSE  # rien que la lecture générale
    assert service.made.loop.view.state is not XmState.OPEN  # une sortie est due : aucune entrée


# --- quota plein ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("rank", range(READS_OF_A_CLOSE - 1))
def test_a_full_quota_at_any_step_makes_the_exit_wait_without_a_failure_of_ours(
    world: TwoSymbols, quota: Counted, monkeypatch: pytest.MonkeyPatch, rank: int
) -> None:
    """Toutes les lectures d'une fermeture, sauf la dernière : la liaison relue juste avant l'appel suit « j'envoie »,
    et se borne avec ``prepare_send`` (point 2 du remède, à part)."""
    causes: list[WaitCause | None] = []
    real = SignedExitSender.attempt

    def attempt(sender: SignedExitSender, due: Any) -> tuple[bool, WaitCause | None]:
        answer = real(sender, due)
        causes.append(answer[1])
        return answer

    monkeypatch.setattr(SignedExitSender, "attempt", attempt)
    service = started(world, quota)
    ticket = world.bare(FX)
    quota.full_at = rank
    quota.passes(service, 2 * MINUTE)
    assert quota.full_at is None  # la lecture visée a bien trouvé le quota plein
    assert set(quota.closed) == {ticket}
    before = causes[: causes.index(None)]  # ``None`` : partie
    assert (WaitCause.QUOTA_BUSY in before) is (rank != ORDERS)  # sans la liste des ordres, elle part quand même
    assert set(before) <= {WaitCause.QUOTA_BUSY, WaitCause.NEXT_TRY}
    assert quota.slept_too_long() == []


def test_without_room_for_a_whole_close_nothing_is_read_and_the_turn_is_kept(
    world: TwoSymbols, quota: Counted, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = started(world, quota)
    ticket = world.bare(FX)
    real = quota.limiter.minute_places
    monkeypatch.setattr(quota.limiter, "minute_places", lambda *_args, **_named: READS_OF_A_CLOSE - 1)
    quota.passes(service, MINUTE)
    assert quota.opened == [] and quota.reserved() == [] and quota.closed == {}
    monkeypatch.setattr(quota.limiter, "minute_places", real)
    quota.passes(service, MINUTE)
    assert set(quota.closed) == {ticket}
