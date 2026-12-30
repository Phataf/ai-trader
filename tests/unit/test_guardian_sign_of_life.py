"""Quel battement remet à zéro le silence compté par le gardien ? La règle, sur son modèle Python."""

from __future__ import annotations

import re

import pytest

from tests.guardian_silence_support import Beat, Silence, sign_of_life
from tests.unit.test_mql5_guardian_source import SELF_TEST, code

pytestmark = pytest.mark.unit

NOON = 1_798_113_600
LAST = Beat(seq=700, written=NOON, state="CONNECTED")


def signs(*beats: Beat) -> list[bool]:
    """Le gardien lit le fichier à chaque passage et retient toujours le dernier battement lu."""
    last: Beat | None = LAST
    found = []
    for beat in beats:
        found.append(sign_of_life(last, beat))
        last = beat
    return found


def test_the_same_file_read_again_proves_nothing() -> None:
    assert signs(LAST, LAST, LAST) == [False, False, False]


def test_a_number_that_starts_again_is_a_new_heartbeat() -> None:
    """Le programme relancé repart de 1 ; il peut même retomber sur le dernier numéro lu, à un autre instant."""
    assert signs(Beat(1, NOON + 180, "CONNECTED")) == [True]
    assert signs(Beat(LAST.seq, NOON + 180, "CONNECTED")) == [True]


def test_an_old_file_copied_back_counts_once_and_never_again() -> None:
    """Il diffère du dernier lu : il rend au plus une fois la durée du mandat, sans la prolonger ensuite."""
    old = Beat(12, NOON - 86_400, "CONNECTED")
    assert signs(old, old, old) == [True, False, False]
    silence, last = Silence(last_ms=0, counted_ms=599_000), LAST
    acted = 0
    for second in range(1, 602):
        silence.run(second * 1000, life=sign_of_life(last, old), closed=False)
        last = old
        acted += silence.acts(600, 1)
    assert acted == 1  # au dernier passage seulement : 600 s après la copie


def test_a_heartbeat_from_the_future_counts_once_like_any_other() -> None:
    future = Beat(701, NOON + 7200, "DEGRADED")
    assert signs(future, future) == [True, False]
    assert signs(future, Beat(702, NOON + 5, "CONNECTED")) == [True, True]  # l'horloge revient à l'heure


@pytest.mark.parametrize("state", ["STARTING", "PAUSED", "STOPPING"])
def test_a_new_heartbeat_of_a_program_that_cannot_act_proves_nothing(state: str) -> None:
    assert signs(Beat(1, NOON + 5, state), Beat(2, NOON + 10, state)) == [False, False]
    assert signs(Beat(1, NOON + 5, state), Beat(2, NOON + 10, "CONNECTED")) == [False, True]


def test_the_first_heartbeat_read_is_a_sign_only_when_the_program_can_act() -> None:
    assert sign_of_life(None, LAST)
    assert not sign_of_life(None, Beat(1, NOON, "STARTING"))


def test_the_self_test_cases_agree_with_the_python_rule() -> None:
    source = code(SELF_TEST)
    cases = {
        name: (valid == "true", Beat(int(seq), int(written), state))
        for name, valid, seq, written, state in re.findall(
            r'BeatRecord (\w+)=CaseBeat\((true|false),(\d+),(\d+),"([^"]+)"\);', source
        )
    }
    checks = re.findall(r'Check\((!?)SignOfLife\((\w+),(\w+)\),"([^"]+)"\);', source)
    assert len(checks) == source.count("SignOfLife(") >= 5
    for negated, last, beat, name in checks:
        known, before = cases[last]
        assert sign_of_life(before if known else None, cases[beat][1]) is (negated == ""), name
