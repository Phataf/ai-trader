"""Hors du mode de couverture, le gardien n'envoie rien, se tait, et reprend de lui-même : la règle, sur son modèle.

Ces essais fixent le comportement attendu ; ils ne prouvent rien du code MQL5 ni du terminal (H-GUARD-10).
"""

from __future__ import annotations

import json

import pytest

from tests.guardian_hedge_support import (
    BACK,
    EXCHANGE,
    HEDGING,
    NETTING,
    NOT_HEDGING,
    UNREADABLE,
    HedgeGuardian,
    HedgeWorld,
)
from tests.guardian_lease_support import account_key
from tests.guardian_quota_support import QUOTA_WINDOW_MS, Position
from traderia.mt5.guardian_bridge import STATUS_MAX_AGE

pytestmark = pytest.mark.unit

KEY = account_key(1001, "Demo-Server")  # identité de test, jamais un vrai compte
PASS_MS = 1_000
WARM_PASSES = QUOTA_WINDOW_MS // PASS_MS + 10  # la minute bloquée du départ, puis un jeton disponible
OFF_HEDGING = pytest.mark.parametrize("mode", [NETTING, EXCHANGE, None], ids=["netting", "exchange", "read-error"])


def passes(world: HedgeWorld, guardian: HedgeGuardian, count: int) -> None:
    for _ in range(count):
        world.advance(PASS_MS)
        guardian.on_timer()


def ready(world: HedgeWorld) -> HedgeGuardian:
    """Un gardien en couverture, sorti de la minute bloquée de son départ, sans rien à fermer."""
    guardian = world.guardian()
    guardian.acquire()
    passes(world, guardian, WARM_PASSES)
    assert world.terminal.sent == []
    assert len(guardian.statuses) == WARM_PASSES
    return guardian


def journal_intents(world: HedgeWorld, guardian: HedgeGuardian) -> list[int]:
    intents: list[int] = json.loads(world.files.files[guardian.name])["intent_tick_ms"]
    return intents


def everything_to_close(world: HedgeWorld, guardian: HedgeGuardian) -> None:
    world.terminal.positions = {1: Position(), 2: Position()}
    world.terminal.orders = {9}
    guardian.locked = True


@OFF_HEDGING
def test_off_hedging_neither_a_close_nor_a_delete_leaves(mode: int | None) -> None:
    world = HedgeWorld(KEY)
    guardian = ready(world)
    before = journal_intents(world, guardian)
    world.terminal.margin_mode = mode
    everything_to_close(world, guardian)
    passes(world, guardian, 120)
    assert world.terminal.sent == []
    assert journal_intents(world, guardian) == before  # aucune demande comptée
    assert set(world.terminal.positions) == {1, 2}
    assert world.terminal.orders == {9}


def test_the_same_guardian_closes_everything_in_hedging() -> None:
    """Le témoin de l'essai précédent : sans le mode, tout partirait bien."""
    world = HedgeWorld(KEY)
    guardian = ready(world)
    everything_to_close(world, guardian)
    passes(world, guardian, 30)
    assert sorted(ticket for _, _, ticket in world.terminal.sent) == [1, 2, 9]


def test_a_mode_that_changes_between_the_pass_and_the_request_stops_the_request() -> None:
    world = HedgeWorld(KEY)
    guardian = ready(world)
    before = journal_intents(world, guardian)
    world.terminal.positions = {1: Position()}
    guardian.locked = True
    world.terminal.next_readings = [HEDGING, NETTING]  # au passage, puis juste avant la demande
    passes(world, guardian, 1)
    assert world.terminal.next_readings == []  # les deux lectures ont eu lieu
    assert world.terminal.sent == []
    assert journal_intents(world, guardian) == before
    passes(world, guardian, 1)
    assert [ticket for _, _, ticket in world.terminal.sent] == [1]


@OFF_HEDGING
def test_back_in_hedging_the_due_close_leaves_at_once_and_only_once(mode: int | None) -> None:
    world = HedgeWorld(KEY)
    guardian = ready(world)
    world.terminal.margin_mode = mode
    world.terminal.positions = {1: Position()}
    guardian.locked = True
    passes(world, guardian, 30)
    assert world.terminal.sent == []
    world.terminal.margin_mode = HEDGING
    passes(world, guardian, 1)
    assert world.terminal.sent == [(world.real[0], "close", 1)]
    passes(world, guardian, 60)
    assert len(world.terminal.sent) == 1
    assert guardian.events.count("CLOSE_CONFIRMED") == 1


def test_a_lock_set_off_hedging_is_not_forgotten() -> None:
    world = HedgeWorld(KEY)
    guardian = ready(world)
    world.terminal.margin_mode = NETTING
    passes(world, guardian, 5)
    everything_to_close(world, guardian)
    passes(world, guardian, 5)
    assert world.terminal.sent == []
    world.terminal.margin_mode = HEDGING
    passes(world, guardian, 30)
    assert sorted(ticket for _, _, ticket in world.terminal.sent) == [1, 2, 9]
    assert world.terminal.positions == {}
    assert world.terminal.orders == set()


@OFF_HEDGING
def test_off_hedging_the_status_stops_until_the_connector_refuses_the_entries(mode: int | None) -> None:
    world = HedgeWorld(KEY)
    guardian = ready(world)
    world.terminal.margin_mode = mode
    written = len(guardian.statuses)
    passes(world, guardian, int(STATUS_MAX_AGE.total_seconds()) + 1)
    assert len(guardian.statuses) == written
    assert world.host.tick_ms - guardian.statuses[-1] > STATUS_MAX_AGE.total_seconds() * 1000
    world.terminal.margin_mode = HEDGING
    passes(world, guardian, 1)
    assert guardian.statuses[-1] == world.host.tick_ms


def test_a_guardian_loaded_off_hedging_does_nothing_and_says_it() -> None:
    world = HedgeWorld(KEY)
    world.terminal.margin_mode = NETTING
    guardian = world.guardian()
    guardian.acquire()
    everything_to_close(world, guardian)
    passes(world, guardian, WARM_PASSES + 20)
    assert world.terminal.sent == []
    assert guardian.statuses == []
    assert NOT_HEDGING in guardian.events
    assert BACK not in guardian.events


@pytest.mark.parametrize(("mode", "word"), [(NETTING, NOT_HEDGING), (None, UNREADABLE)], ids=["netting", "unreadable"])
def test_the_first_pass_after_the_load_already_warns(mode: int | None, word: str) -> None:
    world = HedgeWorld(KEY)
    world.terminal.margin_mode = mode
    guardian = world.guardian()
    guardian.acquire()
    passes(world, guardian, 1)
    assert told(guardian) == guardian.alerts == [word]


def told(guardian: HedgeGuardian) -> list[str]:
    return [code for code in guardian.events if code in {BACK, NOT_HEDGING, UNREADABLE}]


def test_the_mode_is_told_at_the_start_then_each_minute_off_hedging_then_at_the_return() -> None:
    world = HedgeWorld(KEY)
    guardian = ready(world)
    world.terminal.margin_mode = NETTING
    passes(world, guardian, 120)
    world.terminal.margin_mode = HEDGING
    passes(world, guardian, 5)
    assert told(guardian) == [BACK, NOT_HEDGING, NOT_HEDGING, BACK]
    assert guardian.alerts == [NOT_HEDGING]  # une seule fenêtre : rien n'a changé pendant ces deux minutes


def test_the_same_word_is_not_repeated_within_a_minute_but_each_change_opens_a_window() -> None:
    """La dernière ligne du journal peut donc nommer un état fini : la protection, elle, est bien revenue."""
    world = HedgeWorld(KEY)
    guardian = ready(world)
    for mode in (NETTING, HEDGING, NETTING, None, HEDGING):
        world.terminal.margin_mode = mode
        passes(world, guardian, 5)
    assert told(guardian) == [BACK, NOT_HEDGING, BACK, UNREADABLE]
    assert guardian.alerts == [NOT_HEDGING, NOT_HEDGING, UNREADABLE]
    everything_to_close(world, guardian)
    passes(world, guardian, 30)
    assert sorted(ticket for _, _, ticket in world.terminal.sent) == [1, 2, 9]


@pytest.mark.parametrize(("mode", "loaded"), [(None, True), (NETTING, False), (HEDGING, False)])
def test_a_failed_read_is_said_unreadable_never_off_hedging_and_sends_nothing(mode: int | None, loaded: bool) -> None:
    """Une lecture échouée peut rendre zéro sans erreur : seul le login relu autour d'elle la dénonce."""
    world = HedgeWorld(KEY)
    guardian = ready(world)
    world.terminal.margin_mode, world.terminal.loaded = mode, loaded
    everything_to_close(world, guardian)
    passes(world, guardian, 10)
    assert world.terminal.sent == []
    assert told(guardian) == [BACK, UNREADABLE]
    world.terminal.margin_mode, world.terminal.loaded = HEDGING, True
    passes(world, guardian, 30)
    assert told(guardian) == [BACK, UNREADABLE, BACK]
    assert sorted(ticket for _, _, ticket in world.terminal.sent) == [1, 2, 9]


def test_off_hedging_the_quota_journal_goes_on() -> None:
    """Le battement du détenteur continue : au retour, le quota est celui qu'il était, sans minute bloquée."""
    world = HedgeWorld(KEY)
    guardian = ready(world)
    world.terminal.margin_mode = NETTING
    passes(world, guardian, 30)
    assert json.loads(world.files.files[guardian.name])["alive_tick_ms"] == world.host.tick_ms
