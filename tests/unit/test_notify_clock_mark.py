"""Notifications du jalon 1.9 : marque « (horloge non qualifiée) » sur un état fondé sur un âge (D3). Tests d'abord.

La marque est un texte fixe ; rien ne vient du relevé. Elle ne vaut que pour un message d'état.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin
from traderia.notify.messages import (
    CLOCK_UNQUALIFIED_MARK,
    TELEGRAM_TEXT_LIMIT,
    Notification,
    NotificationKind,
    ServiceState,
    render,
    state_changed,
)

pytestmark = pytest.mark.unit

AT = datetime(2026, 12, 16, 13, 20, tzinfo=UTC)


def test_mark_is_a_fixed_french_text() -> None:
    assert CLOCK_UNQUALIFIED_MARK == "(horloge non qualifiée)"


def test_state_message_carries_the_mark_only_when_asked() -> None:
    plain = render(state_changed("tia_exec", ServiceState.STOPPED, AT))
    marked = render(state_changed("tia_exec", ServiceState.STOPPED, AT, clock_unqualified=True))
    assert CLOCK_UNQUALIFIED_MARK not in plain
    assert CLOCK_UNQUALIFIED_MARK in marked
    assert marked.startswith(plain.removesuffix("."))
    assert len(marked) <= TELEGRAM_TEXT_LIMIT


def test_mark_does_not_change_the_dedup_key() -> None:
    a = state_changed("tia_exec", ServiceState.DEGRADED, AT)
    b = state_changed("tia_exec", ServiceState.DEGRADED, AT, clock_unqualified=True)
    assert a.dedup_key == b.dedup_key


def test_mark_is_refused_on_pause_and_stop() -> None:
    for kind, level in (
        (NotificationKind.PAUSE, KillSwitchLevel.PAUSE_ENTRIES),
        (NotificationKind.STOP, KillSwitchLevel.CLOSE_ALL_AND_LOCK),
    ):
        with pytest.raises(ValueError, match=kind.value):
            Notification(
                kind=kind, occurred_at=AT, level=level, origin=KillSwitchOrigin.WATCHDOG, clock_unqualified=True
            )


def test_default_is_unmarked() -> None:
    assert state_changed("tia_ops", ServiceState.OK, AT).clock_unqualified is False
