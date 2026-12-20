"""Notifications du jalon 1.9 : messages en liste fermée (AC1-19 : état, pause, arrêt seulement). Tests d'abord."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin
from traderia.notify.messages import (
    ORIGIN_LABELS,
    STATE_LABELS,
    TELEGRAM_TEXT_LIMIT,
    Notification,
    NotificationKind,
    ServiceState,
    entries_paused,
    render,
    state_changed,
    trading_stopped,
)

pytestmark = pytest.mark.unit

AT = datetime(2026, 12, 16, 13, 5, 42, tzinfo=UTC)


def test_only_four_kinds_exist() -> None:
    assert {k.value for k in NotificationKind} == {"STATE", "PAUSE", "STOP", "OFF_COVERAGE"}


def test_service_states_are_a_closed_list() -> None:
    assert {s.value for s in ServiceState} == {"STARTING", "OK", "DEGRADED", "STOPPED", "UNKNOWN"}


def test_every_state_and_origin_has_a_french_label() -> None:
    assert set(STATE_LABELS) == set(ServiceState)
    assert set(ORIGIN_LABELS) == set(KillSwitchOrigin)
    assert all(label and label == label.strip() for label in (*STATE_LABELS.values(), *ORIGIN_LABELS.values()))


def test_state_notification_renders_service_label_and_utc_time() -> None:
    n = state_changed("connector-a", ServiceState.DEGRADED, AT)
    text = render(n)
    assert n.kind is NotificationKind.STATE
    assert "connector-a" in text and STATE_LABELS[ServiceState.DEGRADED] in text
    assert "2026-12-16 13:05 UTC" in text
    assert "DEGRADED" not in text  # libellé français, jamais le nom brut


def test_pause_notification_names_origin_and_says_no_new_entry() -> None:
    n = entries_paused(KillSwitchOrigin.OWNER_CLI, AT)
    text = render(n)
    assert n.kind is NotificationKind.PAUSE and n.level is KillSwitchLevel.PAUSE_ENTRIES
    assert ORIGIN_LABELS[KillSwitchOrigin.OWNER_CLI] in text
    assert "Pause des entrées" in text and "2026-12-16 13:05 UTC" in text


def test_stop_notification_says_close_lock_and_signed_rearm() -> None:
    n = trading_stopped(KillSwitchOrigin.WATCHDOG, AT)
    text = render(n)
    assert n.kind is NotificationKind.STOP and n.level is KillSwitchLevel.CLOSE_ALL_AND_LOCK
    assert "Arrêt d'urgence" in text and "document signé" in text
    assert ORIGIN_LABELS[KillSwitchOrigin.WATCHDOG] in text


@pytest.mark.parametrize("state", list(ServiceState))
@pytest.mark.parametrize("origin", list(KillSwitchOrigin))
def test_every_rendering_is_short_plain_text(state: ServiceState, origin: KillSwitchOrigin) -> None:
    for n in (state_changed("api", state, AT), entries_paused(origin, AT), trading_stopped(origin, AT)):
        text = render(n)
        assert 0 < len(text) <= TELEGRAM_TEXT_LIMIT
        assert "{" not in text and "}" not in text
        assert not any(c in text for c in "<>*_`[]")  # aucun balisage : envoyé en texte brut


def test_dedup_keys_follow_the_closed_fields_only() -> None:
    assert state_changed("api", ServiceState.OK, AT).dedup_key == "state:api:OK"
    assert entries_paused(KillSwitchOrigin.TELEGRAM, AT).dedup_key == "pause:TELEGRAM:2026-12-16T13:05:42+00:00"
    assert trading_stopped(KillSwitchOrigin.GUARDIAN, AT).dedup_key == "stop:GUARDIAN:2026-12-16T13:05:42+00:00"
    later = AT + timedelta(minutes=3)
    assert state_changed("api", ServiceState.OK, later).dedup_key == state_changed("api", ServiceState.OK, AT).dedup_key


@pytest.mark.parametrize(
    "bad", ["", "A", "Api", "api server", "x" * 42, "-api", "_api", "api\n", "connector/a", "tia.exec"]
)
def test_service_name_is_a_short_slug(bad: str) -> None:
    with pytest.raises(ValueError, match="service"):
        state_changed(bad, ServiceState.OK, AT)


def test_naive_or_non_utc_time_is_refused() -> None:
    with pytest.raises(ValueError, match="UTC"):
        state_changed("api", ServiceState.OK, datetime(2026, 12, 16, 13, 5))  # noqa: DTZ001 - cas refusé exprès
    with pytest.raises(ValueError, match="UTC"):
        entries_paused(KillSwitchOrigin.OWNER_UI, datetime(2026, 12, 16, 14, 5, tzinfo=timezone(timedelta(hours=1))))


def test_inconsistent_fields_are_refused() -> None:
    with pytest.raises(ValueError, match="STATE"):
        Notification(kind=NotificationKind.STATE, occurred_at=AT, service="api")
    with pytest.raises(ValueError, match="STATE"):
        Notification(
            kind=NotificationKind.STATE,
            occurred_at=AT,
            service="api",
            state=ServiceState.OK,
            origin=KillSwitchOrigin.OWNER_UI,
        )
    with pytest.raises(ValueError, match="PAUSE"):
        Notification(
            kind=NotificationKind.PAUSE,
            occurred_at=AT,
            level=KillSwitchLevel.CLOSE_ALL_AND_LOCK,
            origin=KillSwitchOrigin.OWNER_UI,
        )
    with pytest.raises(ValueError, match="STOP"):
        Notification(kind=NotificationKind.STOP, occurred_at=AT, level=KillSwitchLevel.CLOSE_ALL_AND_LOCK)
    with pytest.raises(ValueError, match="PAUSE"):
        Notification(
            kind=NotificationKind.PAUSE,
            occurred_at=AT,
            level=KillSwitchLevel.PAUSE_ENTRIES,
            origin=KillSwitchOrigin.OWNER_UI,
            service="api",
        )


def test_notifications_are_immutable() -> None:
    n = state_changed("api", ServiceState.OK, AT)
    with pytest.raises(AttributeError):
        n.service = "other"  # type: ignore[misc]
