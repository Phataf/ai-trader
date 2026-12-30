"""Le gardien ferme quand le programme s'arrête, sans fermer à tort : la règle, sur son modèle Python."""

from __future__ import annotations

from itertools import product
from typing import get_args

import pytest

from tests.guardian_silence_support import SILENCE_STEP_MAX_MS, Silence, able_state, run_silence, schedule_closed
from traderia.core.contracts.guardian import Heartbeat

pytestmark = pytest.mark.unit

STATES = get_args(Heartbeat.model_fields["connector_state"].annotation)

TEN_MINUTES = 600
FROM_1AM = 3600
TO_MIDNIGHT = 86400


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        pytest.param("599,1000,-,0,1;1,1000,-,0,1", "WAIT,ACT:600000", id="terminal-first-old-beat-of-yesterday"),
        pytest.param("30,1000,-,0,1;1,1000,CONNECTED,0,1", "WAIT,WAIT:0", id="terminal-first-then-the-program"),
        pytest.param("1,3600000,-,0,1;1,1000,CONNECTED,0,1", "WAIT,WAIT:0", id="one-hour-asleep-program-alive"),
        pytest.param("1,3600000,-,0,1;594,1000,-,0,1;1,1000,-,0,1", "WAIT,WAIT,ACT:600000", id="asleep-program-dead"),
        pytest.param("5000,1000,-,0,0", "WAIT:5000000", id="nothing-to-close-never-acts"),
        pytest.param("5000,1000,-,0,0;1,1000,-,0,1", "WAIT,ACT:5001000", id="a-position-appears-later"),
        pytest.param("300,1000,-,0,1;172800,1000,-,1,1", "WAIT,WAIT:300000", id="closed-the-count-keeps-its-value"),
        pytest.param("300,1000,-,0,1;9000,1000,-,1,1;300,1000,-,0,1", "WAIT,WAIT,ACT:600000", id="then-it-reopens"),
        pytest.param("300,1000,-,0,1;1,1000,STARTING,0,1;299,1000,-,0,1", "WAIT,WAIT,ACT:600000", id="starting"),
        pytest.param("300,1000,-,0,1;1,1000,PAUSED,0,1;299,1000,-,0,1", "WAIT,WAIT,ACT:600000", id="paused"),
        pytest.param("300,1000,-,0,1;1,1000,STOPPING,0,1;299,1000,-,0,1", "WAIT,WAIT,ACT:600000", id="stopping"),
        pytest.param("5000,1000,DEGRADED,0,1", "WAIT:0", id="degraded-is-alive"),
        pytest.param("1,1000,STOPPING,0,1;180,1000,STARTING,0,1;1,1000,CONNECTED,0,1", "WAIT,WAIT,WAIT:0", id="stop"),
        pytest.param("120,10000,-,0,1", "ACT:600000", id="a-slow-guardian-counts-slower-but-keeps-its-count"),
    ],
)
def test_the_cases_of_the_text(script: str, expected: str) -> None:
    assert run_silence(TEN_MINUTES, script) == expected


def test_a_repeated_failed_start_never_postpones_the_close() -> None:
    """Un service qui échoue au lancement écrit STARTING à chaque essai : les positions se ferment quand même."""
    one_try = "1,1000,STARTING,0,1;299,1000,-,0,1"
    assert run_silence(TEN_MINUTES, f"{one_try};{one_try}") == "WAIT,WAIT,WAIT,ACT:600000"


def test_every_state_of_the_contract_is_classed() -> None:
    assert {state for state in STATES if able_state(state)} == {"CONNECTED", "DEGRADED"}
    assert not able_state("-") and not able_state("") and not able_state("connected")


EVENTS = (
    # pas en ms, signe utile, marché sûrement fermé
    (1000, False, False),
    (SILENCE_STEP_MAX_MS, False, False),
    (3_600_000, False, False),
    (-5000, False, False),
    (SILENCE_STEP_MAX_MS, False, True),
    (1000, True, False),
    (1000, True, True),
)


def test_every_short_trace_counts_the_open_time_since_the_last_sign_of_life() -> None:
    """Toutes les suites de six passages, contre un compte refait à part : les passages ouverts, chacun plafonné, depuis
    le dernier signe utile."""
    acted = 0
    for trace in product(EVENTS, repeat=6):
        silence = Silence(last_ms=10_000)
        now = 10_000
        since_life: list[int] = []
        for step, life, closed in trace:
            now += step
            silence.run(now, life=life, closed=closed)
            if life:
                since_life = []
            elif not closed:
                since_life.append(max(0, min(step, 5000)))
        assert silence.counted_ms == sum(since_life), trace
        assert not silence.acts(15, 0)
        assert silence.acts(15, 1) is (sum(since_life) >= 15_000), trace
        acted += silence.acts(15, 1)
    assert 0 < acted < len(EVENTS) ** 6


@pytest.mark.parametrize(
    ("second", "opened", "ended", "week", "closed"),
    [
        pytest.param(43200, [], [], 5, True, id="saturday"),
        pytest.param(43200, [], [], 0, False, id="no-session-in-the-week-is-unreadable"),
        pytest.param(FROM_1AM - 1, [FROM_1AM], [TO_MIDNIGHT], 5, True, id="one-second-before-the-session"),
        pytest.param(FROM_1AM, [FROM_1AM], [TO_MIDNIGHT], 5, False, id="first-second"),
        pytest.param(86399, [FROM_1AM], [TO_MIDNIGHT], 5, False, id="ends-at-24-00"),
        pytest.param(86399, [FROM_1AM], [0], 5, False, id="midnight-written-as-zero"),
        pytest.param(86000, [FROM_1AM], [86000], 5, True, id="the-end-is-excluded"),
        pytest.param(85999, [FROM_1AM], [86000], 5, False, id="last-second"),
        pytest.param(43200, [0, 46800], [39600, TO_MIDNIGHT], 10, True, id="between-two-sessions"),
        pytest.param(50000, [0, 46800], [39600, TO_MIDNIGHT], 10, False, id="second-session"),
        pytest.param(43200, [0], [], 5, False, id="incomplete-reading-is-a-doubt"),
        pytest.param(43200, [0], [0], 5, False, id="empty-session-is-a-doubt"),
    ],
)
def test_only_a_sure_closed_market_holds_the_count(
    second: int, opened: list[int], ended: list[int], week: int, closed: bool
) -> None:
    assert schedule_closed(second, opened, ended, week) is closed
