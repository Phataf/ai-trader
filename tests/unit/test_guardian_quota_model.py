"""Quota du gardien, variante S (k = 0) : la forme exécutable de ``QuotaRule.mqh`` et des passages de ``Guardian.mq5``
qui l'utilisent (T4 v2, note de conception v2 et son addendum 1). Ces tests fixent le comportement attendu ; ils ne
prouvent rien du code MQL5 ni du terminal (H-TESTER-NOWMS, H-GUARD-QUOTA-FILE, H-GUARD-TICK).
"""

from __future__ import annotations

import json
import random
import re

import pytest

from tests.guardian_lease_support import account_key
from tests.guardian_quota_support import (
    CLOCK_TOLERANCE_S,
    JOURNAL_FIELDS,
    QUOTA_EVENTS,
    QUOTA_REASONS,
    QUOTA_WINDOW_MS,
    REJUVENATE_MS,
    TRADES_PER_MINUTE,
    Bucket,
    GuardianQuota,
    Position,
    QuotaStart,
    World,
    most_in_window,
    quota_name,
    quota_start,
    quota_take,
)

pytestmark = pytest.mark.unit

KEY = account_key(1001, "Demo-Server")  # identité de test, jamais un vrai compte
OTHER_KEY = account_key(1002, "Demo-Server")
STEP_MS = 100


def started(world: World, key: str | None = None, tokens_at_start: float = 0.0) -> GuardianQuota:
    guardian = world.guardian(key, tokens_at_start=tokens_at_start)
    guardian.acquire()
    return guardian


def send_for(world: World, guardian: GuardianQuota, duration_ms: int, step_ms: int = STEP_MS) -> list[int]:
    """Essaie d'envoyer à chaque pas ; rend les heures réelles des envois de cette période."""
    before = len(world.terminal.sent)
    for _ in range(duration_ms // step_ms):
        world.advance(step_ms)
        guardian.send_once("close", 1)
    return world.sent_times()[before:]


def reasons(guardian: GuardianQuota) -> list[str]:
    return [e.split(":", 1)[1] for e in guardian.events if e.startswith("QUOTA_STATE_UNKNOWN:")]


def warmed(world: World) -> GuardianQuota:
    """Une instance sortie de son blocage initial, qui a envoyé au maximum pendant une minute."""
    guardian = started(world)
    world.terminal.executes = False
    send_for(world, guardian, QUOTA_WINDOW_MS)
    send_for(world, guardian, QUOTA_WINDOW_MS)
    return guardian


def relaunch(world: World, old: GuardianQuota, after_ms: int = 1_000) -> GuardianQuota:
    old.lose()
    world.advance(after_ms)
    return started(world)


# --- règles pures -----------------------------------------------------------------------------------------------------


def test_the_bucket_gives_one_request_every_six_seconds_and_a_burst_of_one() -> None:
    bucket = Bucket(tokens=0.0, tokens_tick=0)
    assert not quota_take(6_666, bucket)
    assert quota_take(6_667, bucket)
    assert not quota_take(6_668, bucket)


def test_the_window_holds_nine_requests_a_minute() -> None:
    bucket = Bucket(tokens=1.0, tokens_tick=0, window=[0] * TRADES_PER_MINUTE)
    assert not quota_take(QUOTA_WINDOW_MS - 1, bucket)
    assert quota_take(QUOTA_WINDOW_MS, bucket)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"present": False, "readable": False}, "ABSENT"),
        ({"readable": False}, "UNREADABLE"),
        ({"intent_tick_ms": (9_000_000,)}, "UNREADABLE"),  # intention postérieure au battement : journal incohérent
        ({"intent_utc_s": ()}, "UNREADABLE"),  # tableaux appariés de longueurs différentes : jamais tronqué
        ({"intent_utc_s": (1_800_003_590, 1_800_003_591)}, "UNREADABLE"),
        ({"start_utc_s": (1_800_003_000,), "start_tick_ms": ()}, "UNREADABLE"),
        ({"start_utc_s": (), "start_tick_ms": (3_000_000,)}, "UNREADABLE"),
        ({"version_ok": False}, "VERSION"),
        ({"same_account": False}, "OTHER_ACCOUNT"),
        ({"now_tick_ms": 1_000, "now_utc_s": 1_800_003_600}, "HOST_RESTART"),
        ({"now_utc_s": 1_800_003_602 + CLOCK_TOLERANCE_S + 1}, "CLOCK_STEP"),
        ({"now_utc_s": 1_800_003_602 - CLOCK_TOLERANCE_S - 1}, "CLOCK_STEP"),
    ],
)
def test_every_unknown_state_blocks_with_its_closed_reason(change: dict[str, object], reason: str) -> None:
    args: dict[str, object] = {
        "present": True,
        "readable": True,
        "same_account": True,
        "version_ok": True,
        "alive_tick_ms": 3_600_000,
        "alive_utc_s": 1_800_003_600,
        "now_tick_ms": 3_602_000,
        "now_utc_s": 1_800_003_602,
        "intent_tick_ms": (3_590_000,),
        "intent_utc_s": (1_800_003_590,),
        "start_utc_s": (1_800_003_000,),
        "start_tick_ms": (3_000_000,),
    }
    args.update(change)
    decision, window, found = quota_start(**args)  # type: ignore[arg-type]
    assert (decision, found) == (QuotaStart.BLACKOUT, reason)
    assert reason in QUOTA_REASONS
    assert window == [args["now_tick_ms"]] * TRADES_PER_MINUTE


def test_a_known_state_resumes_with_intents_two_seconds_younger() -> None:
    decision, window, reason = quota_start(
        present=True,
        readable=True,
        same_account=True,
        version_ok=True,
        alive_tick_ms=3_600_000,
        alive_utc_s=1_800_003_600,
        now_tick_ms=3_601_000,
        now_utc_s=1_800_003_601,
        intent_tick_ms=(3_530_000, 3_550_000, 3_599_000),
        intent_utc_s=(1_800_003_530, 1_800_003_550, 1_800_003_599),
        start_utc_s=(),
        start_tick_ms=(),
    )
    assert (decision, reason) == (QuotaStart.RESUMED, "")
    assert window == [3_550_000 + REJUVENATE_MS, 3_599_000 + REJUVENATE_MS]  # 3 530 000 + 2 s est déjà sorti


# --- Q1 à Q17 ---------------------------------------------------------------------------------------------------------


def test_q1_first_start_without_journal_blocks_sixty_seconds() -> None:
    world = World(KEY)
    guardian = started(world)
    assert reasons(guardian) == ["ABSENT"]
    assert send_for(world, guardian, QUOTA_WINDOW_MS - STEP_MS) == []
    assert send_for(world, guardian, STEP_MS) == [QUOTA_WINDOW_MS]


def test_q2_a_restart_one_second_later_resumes_and_never_exceeds_nine() -> None:
    world = World(KEY)
    first = warmed(world)
    second = relaunch(world, first)
    assert second.events[0] == f"QUOTA_RESUMED:{TRADES_PER_MINUTE}"
    send_for(world, second, 2 * QUOTA_WINDOW_MS)
    assert most_in_window(world.sent_times()) == TRADES_PER_MINUTE


@pytest.mark.parametrize("damage", ["unreadable", "truncated", "deleted"])
def test_q3_an_unreadable_truncated_or_lost_journal_blocks(damage: str) -> None:
    world = World(KEY)
    first = warmed(world)
    name = quota_name(KEY)
    if damage == "unreadable":
        world.files.unreadable.add(name)
    elif damage == "truncated":
        world.files.truncate(name)
    else:
        del world.files.files[name]
    second = relaunch(world, first)
    assert reasons(second) == [{"unreadable": "UNREADABLE", "truncated": "UNREADABLE", "deleted": "ABSENT"}[damage]]
    assert send_for(world, second, QUOTA_WINDOW_MS - STEP_MS) == []


@pytest.mark.parametrize("field", ["intent_utc_s", "start_tick_ms"])
def test_a_journal_with_paired_arrays_of_unequal_length_blocks(field: str) -> None:
    world = World(KEY)
    first = warmed(world)
    name = quota_name(KEY)
    journal = json.loads(world.files.files[name])
    journal[field] = journal[field][:-1]  # un élément de moins : jamais tronqué en silence
    world.files.files[name] = json.dumps(journal)
    second = relaunch(world, first)
    assert reasons(second) == ["UNREADABLE"]
    assert send_for(world, second, QUOTA_WINDOW_MS - STEP_MS) == []


def test_q4_five_starts_in_two_minutes_stay_within_nine_and_alert_at_the_fourth() -> None:
    world = World(KEY)
    guardian = warmed(world)
    loops = []
    for _ in range(4):
        send_for(world, guardian, 24_000)
        guardian = relaunch(world, guardian, after_ms=500)
        loops.append("GUARDIAN_RESTART_LOOP" in guardian.events)
    assert loops == [False, False, True, True]  # le premier départ de ``warmed`` compte : 4e et 5e départs
    send_for(world, guardian, QUOTA_WINDOW_MS)
    assert most_in_window(world.sent_times()) <= TRADES_PER_MINUTE


@pytest.mark.parametrize("step_s", [-30, 120])
def test_q5_q6_a_wall_clock_step_between_instances_blocks_without_resetting(step_s: int) -> None:
    world = World(KEY)
    first = warmed(world)
    world.host.step_wall(step_s)
    second = relaunch(world, first)
    assert reasons(second) == ["CLOCK_STEP"]
    assert len(second.bucket.window) == TRADES_PER_MINUTE  # quota plein, jamais remis à zéro
    assert send_for(world, second, QUOTA_WINDOW_MS - STEP_MS) == []


def test_q7_a_step_under_the_tolerance_resumes_with_younger_intents() -> None:
    world = World(KEY)
    first = warmed(world)
    kept = list(first.bucket.window)
    world.host.step_wall(1)
    second = relaunch(world, first)
    assert reasons(second) == []
    now = world.host.tick_ms
    assert second.bucket.window == [t + REJUVENATE_MS for t in kept if now - (t + REJUVENATE_MS) < QUOTA_WINDOW_MS]


def test_q8_a_host_restart_blocks() -> None:
    world = World(KEY)
    first = warmed(world)
    first.lose()
    world.restart_host(down_s=5)
    second = started(world)
    assert reasons(second) == ["HOST_RESTART"]
    assert send_for(world, second, QUOTA_WINDOW_MS - STEP_MS) == []


def test_q9_a_journal_of_another_account_blocks_and_is_not_erased() -> None:
    world = World(KEY)
    other = started(world, OTHER_KEY)
    other.lose()
    theirs = world.files.files[quota_name(OTHER_KEY)]
    world.files.files[quota_name(KEY)] = theirs  # même nom, autre empreinte
    world.advance(1_000)
    guardian = started(world)
    assert reasons(guardian) == ["OTHER_ACCOUNT"]
    assert world.files.files[quota_name(OTHER_KEY)] == theirs


def test_q10_a_failed_journal_write_sends_nothing_and_counts_nothing() -> None:
    world = World(KEY)
    guardian = warmed(world)
    world.advance(QUOTA_WINDOW_MS)
    before = (guardian.bucket.tokens, guardian.bucket.tokens_tick, list(guardian.bucket.window))
    sent = len(world.terminal.sent)
    world.files.failing_writes = True
    assert not guardian.send_once("close", 1)
    assert len(world.terminal.sent) == sent
    assert (guardian.bucket.tokens, guardian.bucket.tokens_tick, guardian.bucket.window) == before
    assert "QUOTA_JOURNAL_WRITE_FAILED" in guardian.events


def test_q11_a_written_intent_counts_even_if_the_send_fails() -> None:
    world = World(KEY)
    guardian = started(world)
    world.advance(QUOTA_WINDOW_MS)
    world.terminal.send_fails = True
    assert not guardian.send_once("close", 1)
    assert guardian.bucket.window == [world.host.tick_ms]
    journal = json.loads(world.files.files[quota_name(KEY)])
    assert journal["intent_tick_ms"] == [world.host.tick_ms]


def test_q12_a_second_guardian_without_the_lease_writes_and_sends_nothing() -> None:
    world = World(KEY)
    holder = warmed(world)
    snapshot = dict(world.files.files)
    waiting = world.guardian()  # n'a jamais le bail : ``acquire`` n'est pas appelé
    for _ in range(100):
        world.advance(STEP_MS)
        waiting.on_timer()
        assert not waiting.send_once("close", 1)
    assert holder.owner
    assert world.files.files == snapshot


def test_q12_bis_a_and_b_together_never_exceed_nine() -> None:
    world = World(KEY)
    a = warmed(world)
    a.lose()  # A envoie, puis perd le bail
    b = started(world)  # B le prend aussitôt
    assert reasons(b) == []
    for _ in range(600):
        world.advance(STEP_MS)
        a.send_once("close", 1)  # A n'a plus le bail : refusé
        b.send_once("close", 1)
    assert most_in_window(world.sent_times()) == TRADES_PER_MINUTE


def test_q13_an_instance_that_lost_the_lease_writes_nothing_more() -> None:
    world = World(KEY)
    old = warmed(world)
    old.lose()
    content = world.files.files[quota_name(KEY)]
    for _ in range(100):
        world.advance(STEP_MS)
        old.on_timer()
        old.send_once("close", 1)
    assert world.files.files[quota_name(KEY)] == content


def test_q14_a_chart_change_keeps_the_counter_and_is_not_a_start() -> None:
    world = World(KEY)
    guardian = warmed(world)
    window, starts, events = list(guardian.bucket.window), list(guardian.starts), len(guardian.events)
    guardian.acquire()  # même instance après ``REASON_CHARTCHANGE``
    assert (guardian.bucket.window, guardian.starts, len(guardian.events)) == (window, starts, events)


def test_q15_s_a_lock_during_the_blackout_closes_three_positions_at_60_66_7_and_73_3_seconds() -> None:
    world = World(KEY)
    for ticket in (11, 12, 13):
        world.terminal.positions[ticket] = Position(has_stop=True)
    guardian = started(world)
    guardian.locked = True
    start = world.real[0]
    for _ in range(75_000):
        world.advance(1)
        guardian.on_timer()
    assert [t - start for t in world.sent_times()] == [60_000, 66_667, 73_334]
    assert guardian.events.count("CLOSE_SENT") == 3
    assert guardian.events.count("CLOSE_CONFIRMED") == 3


def test_q16_a_wall_clock_step_while_running_signals_and_keeps_the_quota() -> None:
    world = World(KEY)
    guardian = warmed(world)
    window = list(guardian.bucket.window)
    world.host.step_wall(-30)
    world.advance(STEP_MS)
    guardian.on_timer()
    assert "CLOCK_STEP" in guardian.events
    assert guardian.bucket.window == window  # aucune remise à zéro, aucune requête fictive
    send_for(world, guardian, 2 * QUOTA_WINDOW_MS)  # ni blocage ni remise à zéro
    assert most_in_window(world.sent_times()) == TRADES_PER_MINUTE


def test_q17_s_a_position_without_stop_waits_the_blackout_then_closes_and_is_confirmed() -> None:
    world = World(KEY)
    world.terminal.positions[21] = Position(has_stop=False, unprotected_since_ms=world.host.tick_ms - 6_000)
    guardian = started(world)
    start = world.real[0]
    for _ in range(620):
        world.advance(STEP_MS)
        guardian.on_timer()
    assert [t - start for t in world.sent_times()] == [QUOTA_WINDOW_MS]
    assert guardian.events.count("UNPROTECTED_CLOSE_SENT") == 1
    sent_at = guardian.events.index("UNPROTECTED_CLOSE_SENT")
    assert guardian.events.index("CLOSE_CONFIRMED") > sent_at
    assert 21 not in guardian.positions


# --- constat (E6, E6 bis) ---------------------------------------------------------------------------------------------


def test_a_failed_position_read_confirms_and_forgets_nothing() -> None:
    world = World(KEY)
    world.terminal.positions[31] = Position()
    guardian = started(world)
    guardian.locked = True
    world.advance(QUOTA_WINDOW_MS)
    world.terminal.position_read_fails = True
    guardian.on_timer()  # aucune lecture : rien n'est envoyé ni constaté
    world.terminal.position_read_fails = False
    guardian.on_timer()  # fermeture envoyée et exécutée
    assert "CLOSE_SENT" in guardian.events
    world.advance(STEP_MS)
    world.terminal.position_read_fails = True
    guardian.on_timer()
    assert "CLOSE_CONFIRMED" not in guardian.events
    assert 31 in guardian.positions
    world.terminal.position_read_fails = False
    world.advance(STEP_MS)
    guardian.on_timer()
    assert "CLOSE_CONFIRMED" in guardian.events
    assert 31 not in guardian.positions


def test_a_position_still_present_after_the_send_stays_due_and_is_retried_within_the_quota() -> None:
    world = World(KEY)
    world.terminal.positions[41] = Position()
    world.terminal.executes = False  # fermeture refusée en silence, ou partielle bornée par VOLUME_MAX
    guardian = started(world)
    guardian.locked = True
    for _ in range(1_000):
        world.advance(STEP_MS)
        guardian.on_timer()
    assert "CLOSE_CONFIRMED" not in guardian.events
    assert 41 in guardian.positions
    assert most_in_window(world.sent_times()) <= TRADES_PER_MINUTE
    assert len(world.sent_times()) > 1


def test_a_pending_order_delete_is_confirmed_only_after_a_clean_pass() -> None:
    world = World(KEY)
    world.terminal.orders.add(51)
    guardian = started(world)
    guardian.locked = True
    world.advance(QUOTA_WINDOW_MS)
    guardian.on_timer()
    assert "ORDER_DELETE_SENT" in guardian.events
    world.advance(STEP_MS)
    world.terminal.order_read_fails = True
    guardian.on_timer()
    assert "ORDER_DELETE_CONFIRMED" not in guardian.events
    assert 51 in guardian.orders
    world.terminal.order_read_fails = False
    world.advance(STEP_MS)
    guardian.on_timer()
    assert "ORDER_DELETE_CONFIRMED" in guardian.events


def test_an_order_and_a_position_with_the_same_ticket_are_tracked_apart() -> None:
    world = World(KEY)
    world.terminal.positions[77] = Position()
    world.terminal.orders.add(77)
    guardian = started(world)
    guardian.locked = True
    for _ in range(800):
        world.advance(STEP_MS)
        guardian.on_timer()
    assert sorted(kind for _, kind, _ in world.terminal.sent) == ["close", "delete"]
    assert guardian.events.count("CLOSE_CONFIRMED") == guardian.events.count("ORDER_DELETE_CONFIRMED") == 1


# --- journal ----------------------------------------------------------------------------------------------------------


def test_the_journal_names_and_holds_no_identity() -> None:
    world = World(KEY)
    guardian = warmed(world)
    name = guardian.name
    assert re.fullmatch(r"tia_quota_[0-9a-f]{24}\.json", name)
    content = world.files.files[name]
    assert "1001" not in name + content and "Demo-Server" not in content
    assert set(json.loads(content)) == set(JOURNAL_FIELDS)


def test_only_starts_of_the_last_ten_minutes_are_kept() -> None:
    world = World(KEY)
    guardian = started(world)
    world.advance(11 * 60_000)
    guardian = relaunch(world, guardian)
    assert len(json.loads(world.files.files[quota_name(KEY)])["start_utc_s"]) == 1


def test_every_event_code_follows_the_frozen_pattern() -> None:
    assert all(re.fullmatch(r"[A-Z_]{3,40}", code) for code in QUOTA_EVENTS + QUOTA_REASONS)


# --- Q25-S : traces aléatoires ----------------------------------------------------------------------------------------


def with_connector(times: list[int]) -> list[int]:
    """Part du connecteur : 9 par minute au plus, placées au pire, aux instants mêmes des envois du gardien."""
    connector: list[int] = []
    for t in sorted(times):
        if len([s for s in connector[-TRADES_PER_MINUTE:] if t - s < QUOTA_WINDOW_MS]) < TRADES_PER_MINUTE:
            connector.append(t)
    return times + connector


def run_trace(seed: int, tokens_at_start: float = 0.0) -> World:
    rng = random.Random(seed)  # noqa: S311 - traces reproductibles, pas de la cryptographie
    world = World(KEY)
    world.terminal.executes = False
    guardian = started(world, tokens_at_start=tokens_at_start)
    for _ in range(16):
        roll = rng.random()
        if roll < 0.12:
            guardian.lose()
            world.advance(rng.choice([0, 200, 1_000, 5_000]))
            guardian = started(world, tokens_at_start=tokens_at_start)
        elif roll < 0.16:
            world.host.step_wall(rng.choice([-40, -3, -1, 1, 3, 130]))
        elif roll < 0.18:
            guardian.lose()
            world.restart_host(down_s=rng.choice([0, 5, 90]))
            guardian = started(world, tokens_at_start=tokens_at_start)
        elif roll < 0.22:
            name = quota_name(KEY)
            if name in world.files.files and rng.random() < 0.5:
                del world.files.files[name]
            elif name in world.files.files:
                world.files.truncate(name)
        elif roll < 0.25:
            world.files.failing_writes = not world.files.failing_writes
        guardian.on_timer()  # battement une fois par événement : le journal s'écrit aussi à chaque envoi
        pace = rng.choice([1, 500, 1_000, 6_667])  # le plus souvent, assez vite pour saturer le quota
        for _ in range(rng.randint(1, 24)):
            world.advance(pace)
            guardian.send_once("close", 1)
        world.advance(rng.choice([0, 0, 1_000, 20_000]))
    return world


@pytest.mark.parametrize(
    ("tokens_at_start", "traces"),
    [(0.0, 10_000), (1.0, 2_000)],
    ids=["gardien", "journal-seul"],  # un seau plein au départ ne laisse que le journal et le blocage
)
def test_q25_s_random_traces_never_exceed_nine_per_minute(tokens_at_start: float, traces: int) -> None:
    worst = 0
    for seed in range(traces):
        world = run_trace(seed, tokens_at_start)
        times = world.sent_times()
        count = most_in_window(times)
        assert count <= TRADES_PER_MINUTE, f"trace {seed}: {count} envois en 60 s"
        if times:
            assert most_in_window(with_connector(times)) <= 2 * TRADES_PER_MINUTE
        worst = max(worst, count)
    assert worst == TRADES_PER_MINUTE  # les traces atteignent bien la limite
