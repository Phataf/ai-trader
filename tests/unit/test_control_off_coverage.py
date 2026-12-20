"""Account off coverage: the session is refused and the owner is alerted (option (a), provisional owner's decision).

Off hedging (netting or exchange) or with an unreadable mode, nothing is sent, entry or exit; only the server stop
limits the loss, without guaranteeing it, and the guardian protects nothing. The check runs at the first reading of the
account and at every re-reading. One alert opens the episode, a repeat goes out every 30 minutes while it lasts, and
an end alert closes it once a hedging session is verified again. The alert carries no account number, server,
balance or equity.
"""

from __future__ import annotations

import dataclasses
from datetime import timedelta

import pytest

from tests.factories import NOW
from traderia.control.off_coverage import (
    OFF_COVERAGE_TEXT,
    REPEAT_MINUTES,
    CoverageEpisodeState,
    CoverageStep,
    OffCoverageAlert,
    OffCoverageKind,
    coverage_step,
)
from traderia.core.contracts.enums import MarginMode

pytestmark = pytest.mark.unit

A, B = "xm-demo-a", "xm-demo-b"
OFF = [MarginMode.RETAIL_NETTING, MarginMode.EXCHANGE, MarginMode.UNKNOWN, None]


def step(
    mode: MarginMode | None, *, at_minutes: float = 0, episode: CoverageEpisodeState | None = None
) -> CoverageStep:
    return coverage_step(
        A, mode, at=NOW + timedelta(minutes=at_minutes), episode=episode, open_positions=2, exits_due=1
    )


def test_the_repeat_is_thirty_minutes() -> None:
    assert REPEAT_MINUTES == 30


def test_hedging_allows_the_session_and_says_nothing() -> None:
    result = step(MarginMode.RETAIL_HEDGING)
    assert result == CoverageStep(session_allowed=True, alert=None, episode=None)


@pytest.mark.parametrize("mode", OFF)
def test_any_other_mode_refuses_the_session_and_opens_an_episode(mode: MarginMode | None) -> None:
    result = step(mode)
    assert not result.session_allowed
    assert result.alert is not None and result.alert.kind is OffCoverageKind.STARTED
    assert result.episode == CoverageEpisodeState(account_ref=A, started_at=NOW, last_alert_at=NOW)


def test_unknown_and_unread_are_both_reported_as_unreadable() -> None:
    for mode in (MarginMode.UNKNOWN, None):
        alert = step(mode).alert
        assert alert is not None and alert.margin_mode is None and "illisible" in alert.text


def test_the_alert_says_what_protects_and_carries_counts_only() -> None:
    alert = step(MarginMode.RETAIL_NETTING).alert
    assert alert is not None
    assert alert.text == f"mode de marge RETAIL_NETTING : {OFF_COVERAGE_TEXT}"
    assert OFF_COVERAGE_TEXT == (
        "session refusée, aucun ordre, ni entrée ni sortie ; seul le stop serveur limite la perte, sans la garantir ; "
        "le gardien n'est ni chargé ni qualifié : il ne protège rien"
    )
    assert (alert.account_ref, alert.at, alert.open_positions, alert.exits_due) == (A, NOW, 2, 1)
    assert {f.name for f in dataclasses.fields(OffCoverageAlert)} == {
        "account_ref",
        "kind",
        "margin_mode",
        "at",
        "open_positions",
        "exits_due",
        "text",
    }


def test_no_repeat_before_thirty_minutes_then_one_repeat() -> None:
    episode = step(MarginMode.EXCHANGE).episode
    quiet = step(MarginMode.EXCHANGE, at_minutes=29.9, episode=episode)
    assert not quiet.session_allowed and quiet.alert is None and quiet.episode == episode
    repeat = step(MarginMode.EXCHANGE, at_minutes=30, episode=episode)
    assert not repeat.session_allowed
    assert repeat.alert is not None and repeat.alert.kind is OffCoverageKind.REPEATED
    assert repeat.episode == CoverageEpisodeState(
        account_ref=A, started_at=NOW, last_alert_at=NOW + timedelta(minutes=30)
    )


def test_a_clock_that_goes_back_sends_no_repeat_and_keeps_the_episode() -> None:
    episode = step(MarginMode.EXCHANGE, at_minutes=10).episode
    back = step(MarginMode.EXCHANGE, at_minutes=-60, episode=episode)
    assert not back.session_allowed and back.alert is None and back.episode == episode


def test_hedging_again_ends_the_episode_with_one_alert() -> None:
    episode = step(MarginMode.RETAIL_NETTING).episode
    end = step(MarginMode.RETAIL_HEDGING, at_minutes=45, episode=episode)
    assert end.session_allowed and end.episode is None
    assert end.alert is not None and end.alert.kind is OffCoverageKind.ENDED
    assert end.alert.margin_mode is MarginMode.RETAIL_HEDGING
    again = step(MarginMode.RETAIL_HEDGING, at_minutes=46, episode=end.episode)
    assert again == CoverageStep(session_allowed=True, alert=None, episode=None)


def test_a_mode_change_during_a_session_closes_it_at_once() -> None:
    covered = step(MarginMode.RETAIL_HEDGING)
    changed = step(MarginMode.RETAIL_NETTING, at_minutes=5, episode=covered.episode)
    assert not changed.session_allowed
    assert changed.alert is not None and changed.alert.kind is OffCoverageKind.STARTED


def test_an_episode_of_another_account_is_refused() -> None:
    episode = coverage_step(B, None, at=NOW, episode=None, open_positions=0, exits_due=0).episode
    with pytest.raises(ValueError, match="compte"):
        step(None, episode=episode)


@pytest.mark.parametrize(("positions", "due"), [(-1, 0), (0, -1)])
def test_negative_counts_are_refused(positions: int, due: int) -> None:
    with pytest.raises(ValueError, match="négatif"):
        coverage_step(A, None, at=NOW, episode=None, open_positions=positions, exits_due=due)
