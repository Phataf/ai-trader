"""Règle du verrou du gardien au protocole 2 (ADR 0051) : la forme exécutable, et l'exigence du propriétaire du
2026-12-21 (la reconnaissance d'un verrou d'urgence n'est jamais attribuée à un autre verrou).

Ces tests fixent le comportement attendu ; ils ne prouvent rien du code MQL5 ni du terminal."""

from __future__ import annotations

import itertools
import random

import pytest

from tests.guardian_lock_support import (
    LEVEL_CLOSE,
    LEVEL_NONE,
    LEVEL_PAUSE,
    NO_LOCK,
    ORIGIN_MAX,
    REWRITE_AFTER_SECONDS,
    BeatRecord,
    LockMemory,
    LockRecord,
    LockStep,
    names_lock,
    own_lock_origin,
    run_script,
)
from traderia.core.contracts.enums import KillSwitchOrigin

pytestmark = pytest.mark.unit

OWN = LockRecord(LEVEL_CLOSE, "2026-12-21T12:00:00Z", own_lock_origin(3, 5_000_000), "marge")
OTHER = LockRecord(LEVEL_CLOSE, "2026-12-21T11:00:00.123456Z", "OWNER_CLI", "commande")


def named(lock: LockRecord) -> tuple[str, str]:
    return (lock.origin, lock.since)


def holding(lock: LockRecord = OWN, at: int = 100) -> LockMemory:
    memory = LockMemory()
    memory.hold(lock, at)
    return memory


# --- la reconnaissance désigne ce verrou, et lui seul ---------------------------------------------------------------


def test_an_erased_unseen_lock_is_never_taken_for_acknowledged_by_another_stop() -> None:
    """Le trou de l'ADR 0051 : le verrou du gardien est effacé avant d'être vu, un autre arrêt de même niveau est
    actif, puis levé. Au protocole 1, le verrou du gardien suivait cette levée."""
    memory = holding()
    for seq, at in enumerate(range(105, 400, 5)):
        level = LEVEL_CLOSE if at < 200 else LEVEL_NONE  # l'autre arrêt est levé à 200
        seen = named(OTHER) if level == LEVEL_CLOSE else None
        assert memory.step(True, NO_LOCK, BeatRecord(seq, at, level, seen), at) is LockStep.REWRITE
        memory.rewritten()
    assert memory.held == OWN
    assert not memory.acknowledged


def test_the_lock_is_followed_once_the_beat_names_it() -> None:
    memory = holding()
    assert memory.step(True, OWN, BeatRecord(1, 105, LEVEL_CLOSE, named(OWN)), 105) is LockStep.KEPT
    assert memory.acknowledged
    assert memory.step(True, NO_LOCK, BeatRecord(2, 110, LEVEL_NONE), 109) is LockStep.KEPT
    assert memory.step(True, NO_LOCK, BeatRecord(3, 115, LEVEL_NONE), 115) is LockStep.DROPPED
    assert memory.held == NO_LOCK


@pytest.mark.parametrize(
    "seen",
    [
        pytest.param(None, id="null"),
        pytest.param(named(OTHER), id="other lock"),
        pytest.param((OWN.origin, OTHER.since), id="other instant"),
        pytest.param((OTHER.origin, OWN.since), id="other origin"),
        pytest.param(("GUARDIAN", OWN.since), id="converted origin"),
        pytest.param((OWN.origin, "2026-12-21T12:00:00.000000Z"), id="same instant, other text"),
        pytest.param((OWN.origin.lower(), OWN.since), id="other case"),
        pytest.param(("", ""), id="empty"),
    ],
)
def test_nothing_but_the_exact_pair_acknowledges(seen: tuple[str, str] | None) -> None:
    memory = holding()
    memory.step(True, OWN, BeatRecord(1, 105, LEVEL_CLOSE, seen), 105)
    assert not memory.acknowledged


@pytest.mark.parametrize(
    ("written", "level"),
    [
        pytest.param(100, LEVEL_CLOSE, id="same second as the lock"),
        pytest.param(99, LEVEL_CLOSE, id="before the lock"),
        pytest.param(105, LEVEL_PAUSE, id="weaker level"),
        pytest.param(105, LEVEL_NONE, id="no level"),
    ],
)
def test_the_right_pair_is_not_enough_without_the_older_conditions(written: int, level: int) -> None:
    memory = holding()
    memory.step(True, OWN, BeatRecord(1, written, level, named(OWN)), 105)
    assert not memory.acknowledged


def test_two_stops_of_the_same_second_and_origin_stay_apart() -> None:
    """Pourquoi l'instant se compare texte pour texte : coupés à la seconde, ces deux arrêts seraient le même."""
    first = LockRecord(LEVEL_CLOSE, "2026-12-21T12:00:00.100000Z", "OWNER_CLI", "commande 1")
    second = LockRecord(LEVEL_CLOSE, "2026-12-21T12:00:00.900000Z", "OWNER_CLI", "commande 2")
    memory = holding(second)
    memory.step(True, second, BeatRecord(1, 105, LEVEL_CLOSE, named(first)), 105)
    assert not memory.acknowledged
    memory.step(True, second, BeatRecord(2, 110, LEVEL_CLOSE, named(second)), 110)
    assert memory.acknowledged


def test_no_lock_is_never_named() -> None:
    assert not names_lock(BeatRecord(1, 105, LEVEL_NONE, ("", "")), NO_LOCK)


def test_a_new_lock_needs_its_own_acknowledgement() -> None:
    memory = holding()
    memory.step(True, OWN, BeatRecord(1, 105, LEVEL_CLOSE, named(OWN)), 105)
    assert memory.step(True, OTHER, BeatRecord(1, 105, LEVEL_CLOSE, named(OWN)), 106) is LockStep.TAKEN
    assert not memory.acknowledged
    assert memory.step(True, NO_LOCK, BeatRecord(2, 110, LEVEL_CLOSE, named(OWN)), 110) is LockStep.REWRITE


# --- l'origine du gardien ne revient jamais -------------------------------------------------------------------------


def test_the_origin_of_an_own_lock_fits_the_contract_and_is_unknown_to_the_connector() -> None:
    longest = own_lock_origin(2**20 - 1, 10 * 365 * 86_400 * 1000)  # dix ans sans redémarrer
    assert len(longest) <= ORIGIN_MAX
    assert longest.startswith("GUARDIAN-")
    assert longest not in {origin.value for origin in KillSwitchOrigin}  # adopté comme GUARDIAN, texte brut gardé


def test_two_own_locks_of_the_same_second_never_share_their_origin() -> None:
    """Redémarrage du gardien puis recul de l'horloge murale : l'instant revient, la marque non."""
    marks = [own_lock_origin(token, now) for token, now in itertools.product(range(1, 6), range(1_000, 200_000, 1_000))]
    assert len(set(marks)) == len(marks)
    earlier = LockRecord(LEVEL_CLOSE, OWN.since, own_lock_origin(3, 4_000_000), OWN.reason)
    memory = holding()
    memory.step(True, OWN, BeatRecord(1, 105, LEVEL_CLOSE, named(earlier)), 105)
    assert not memory.acknowledged


# --- propriétés, sur des traces aléatoires -------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(40))
def test_the_memory_only_goes_down_after_a_beat_that_named_its_lock(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - traces de test, aucune sécurité
    locks = [NO_LOCK, OTHER, OWN, LockRecord(LEVEL_PAUSE, "p", "RISK_ENGINE", "r"), LockRecord(LEVEL_PAUSE, "q", "X")]
    memory = LockMemory()
    named_since_taken = False
    seq = 0
    for now in range(100, 1_100):
        before = memory.held
        found = rng.choice(locks)
        beat: BeatRecord | None = None
        if rng.random() < 0.8:
            seq += rng.random() < 0.5
            target = rng.choice(locks)
            seen = named(target) if target.level and rng.random() < 0.7 else None
            beat = BeatRecord(seq, now - rng.randrange(3), rng.randrange(3), seen)
        named_since_taken |= beat is not None and names_lock(beat, before)
        outcome = memory.step(rng.random() < 0.9, found, beat, now)
        if outcome is LockStep.REWRITE:
            memory.rewritten()
        if memory.held.level < before.level:
            assert outcome is LockStep.DROPPED
            assert named_since_taken
        if memory.held != before:
            named_since_taken = False


def test_a_silent_connector_gets_the_lock_back_after_the_delay() -> None:
    memory = holding()
    memory.step(True, OWN, BeatRecord(1, 105, LEVEL_CLOSE, named(OWN)), 105)
    assert memory.step(True, NO_LOCK, None, 106) is LockStep.KEPT
    assert memory.step(True, NO_LOCK, None, 105 + REWRITE_AFTER_SECONDS) is LockStep.KEPT
    assert memory.step(True, NO_LOCK, None, 106 + REWRITE_AFTER_SECONDS) is LockStep.REWRITE


def test_the_script_form_plays_the_same_rule() -> None:
    assert run_script("H,2,G/a,100;S,1,0,-,1,105,2,X/p,105") == "REWRITE:2:G/a"
    assert run_script("H,2,G/a,100;S,1,2,G/a,1,105,2,G/a,105;S,1,0,-,2,110,0,-,109;S,1,0,-,3,115,0,-,115") == (
        "KEPT,KEPT,DROPPED:0:-"
    )
