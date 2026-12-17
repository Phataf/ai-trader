"""Corrections de la PR n° 94 (arbitrage du propriétaire du 2026-12-17, 15:42). Tests d'abord.

- (a) Un arrêt d'urgence déjà actif au démarrage du chien de garde déclenche une alerte critique ; une pause active au
  démarrage est notifiée, sans le mot « ALERTE » ; ``NONE`` reste silencieux.
- (b) Une même alerte n'est jamais envoyée deux fois : les clés PAUSE et STOP portent l'instant du niveau (un nouvel
  événement n'est jamais avalé par la fenêtre de 900 s) et, avec plusieurs destinataires, une nouvelle tentative ne vise
  que ceux qui n'ont pas reçu le message.
- (c) Un échec d'envoi est journalisé et retenté à chaque relevé, dans les bornes des hypothèses nommées
  H-NOTIFY-MAX-ATTEMPTS et H-NOTIFY-MAX-AGE-SECONDS (non signées) ; une alerte d'arrêt ne se périme jamais tant que
  l'arrêt reste actif. Aucun échec n'est silencieux.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import structlog
from typer.testing import CliRunner

from tests.unit.test_api_read import NOW, FakeRepository
from tests.unit.test_notify_telegram import Recorder as HttpRecorder
from tests.unit.test_notify_telegram import build
from tests.unit.test_notify_watchdog import report
from traderia.api import read as r
from traderia.cli import ops as cli_ops
from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin, ServiceState
from traderia.core.ports import FixedClock
from traderia.notify.delivery import (
    H_NOTIFY_MAX_AGE_SECONDS,
    H_NOTIFY_MAX_ATTEMPTS,
    DeliveryOutcome,
    DeliveryStatus,
    FailureReason,
)
from traderia.notify.messages import (
    Notification,
    NotificationKind,
    entries_paused,
    entries_paused_origin_unread,
    render,
    state_changed,
    trading_stopped,
    trading_stopped_origin_unread,
)
from traderia.notify.watchdog import KillSwitchReading, Watchdog

pytestmark = pytest.mark.unit

SINCE = datetime(2026, 12, 17, 15, 0, tzinfo=UTC)
START = datetime(2026, 12, 17, 15, 5, tzinfo=UTC)
UNREAD = "origine non lue"
CONFIRMED_CLOSE = ("positions fermées", "fermeture confirmée", "positions sont fermées", "ont été fermées")

SENT = DeliveryOutcome(DeliveryStatus.SENT, 1, None)
FAILED = DeliveryOutcome(DeliveryStatus.FAILED, 0, FailureReason.TRANSPORT)


class Outcomes:
    """Notificateur de test : rend les issues préparées dans l'ordre, puis répète la dernière."""

    def __init__(self, outcomes: Sequence[DeliveryOutcome] = (SENT,)) -> None:
        self._outcomes = list(outcomes)
        self.sent: list[Notification] = []

    def send(self, notification: Notification) -> DeliveryOutcome:
        self.sent.append(notification)
        index = min(len(self.sent), len(self._outcomes)) - 1
        return self._outcomes[index]


class Levels:
    def __init__(self, levels: Sequence[KillSwitchLevel | None], since: datetime = SINCE) -> None:
        self._levels: Iterator[KillSwitchLevel | None] = iter(levels)
        self._last: KillSwitchLevel | None = None
        self._since = since

    def __call__(self) -> KillSwitchReading:
        self._last = next(self._levels, self._last)
        return KillSwitchReading(level=self._last, since=None if self._last is None else self._since)


def dog(
    levels: Sequence[KillSwitchLevel | None], notifier: Outcomes | None = None, *, clock: FixedClock | None = None
) -> tuple[Watchdog, Outcomes, FixedClock]:
    clock = clock or FixedClock(START)
    sink = notifier or Outcomes()
    return Watchdog(lambda: report(clock), sink, clock, kill_switch=Levels(levels)), sink, clock


def kill_switch_kinds(sink: Outcomes) -> list[NotificationKind]:
    return [n.kind for n in sink.sent if n.kind is not NotificationKind.STATE]


# --- (a) Arrêt déjà actif au démarrage ----------------------------------------------------------------------------


def test_a_stop_active_at_start_raises_a_critical_alert() -> None:
    watchdog, sink, _ = dog([KillSwitchLevel.CLOSE_ALL_AND_LOCK])
    tick = watchdog.tick()
    assert tick.baseline
    assert len(sink.sent) == 1
    alert = sink.sent[0]
    assert alert.kind is NotificationKind.STOP and alert.at_start and alert.origin_unread
    assert alert.occurred_at == SINCE  # l'instant du niveau, pas celui du relevé
    assert tick.kill_switch is not None
    assert tick.kill_switch.previous is None and tick.kill_switch.current is KillSwitchLevel.CLOSE_ALL_AND_LOCK
    assert tick.kill_switch.outcome == SENT
    text = render(alert)
    assert text.startswith("ALERTE – Trader IA – Arrêt d'urgence actif au démarrage du chien de garde")
    assert UNREAD in text
    assert "fermeture des positions demandée, non confirmée par ce message" in text
    assert "Réarmement par document signé seulement." in text
    assert not any(claim in text.lower() for claim in CONFIRMED_CLOSE)


def test_a_pause_active_at_start_is_notified_without_the_alert_word() -> None:
    watchdog, sink, _ = dog([KillSwitchLevel.PAUSE_ENTRIES])
    watchdog.tick()
    assert kill_switch_kinds(sink) == [NotificationKind.PAUSE]
    notice = sink.sent[0]
    assert notice.at_start and notice.origin_unread
    text = render(notice)
    assert text.startswith("Trader IA – Pause des entrées active au démarrage du chien de garde")
    assert "ALERTE" not in text
    assert UNREAD in text
    assert "Les positions existantes ne sont pas fermées par cette pause." in text


def test_none_at_start_stays_silent() -> None:
    watchdog, sink, _ = dog([KillSwitchLevel.NONE])
    tick = watchdog.tick()
    assert sink.sent == [] and tick.kill_switch is None


def test_an_active_level_is_alerted_once_at_start_then_only_on_change() -> None:
    levels = [KillSwitchLevel.CLOSE_ALL_AND_LOCK] * 3
    watchdog, sink, _ = dog(levels)
    for _ in levels:
        watchdog.tick()
    assert kill_switch_kinds(sink) == [NotificationKind.STOP]


def test_an_unreadable_start_alerts_on_the_first_readable_active_level() -> None:
    watchdog, sink, _ = dog([None, None, KillSwitchLevel.CLOSE_ALL_AND_LOCK])
    for _ in range(3):
        watchdog.tick()
    assert kill_switch_kinds(sink) == [NotificationKind.STOP]
    assert sink.sent[0].at_start


def test_the_start_mark_belongs_to_pause_and_stop_only() -> None:
    with pytest.raises(ValueError, match="STATE"):
        Notification(
            kind=NotificationKind.STATE, occurred_at=START, service="api", state=ServiceState.OK, at_start=True
        )
    assert entries_paused(KillSwitchOrigin.OWNER_CLI, START, at_start=True).at_start
    assert trading_stopped(KillSwitchOrigin.GUARDIAN, START, at_start=True).at_start


def test_a_known_origin_at_start_is_named() -> None:
    text = render(trading_stopped(KillSwitchOrigin.GUARDIAN, START, at_start=True))
    assert text.startswith("ALERTE – Trader IA – Arrêt d'urgence actif au démarrage du chien de garde")
    assert "par le gardien MQL5" in text and UNREAD not in text


# --- (b) Déduplication --------------------------------------------------------------------------------------------


def test_pause_and_stop_keys_carry_the_level_instant() -> None:
    later = SINCE + timedelta(minutes=1)
    assert entries_paused_origin_unread(SINCE).dedup_key == "pause:ORIGIN_UNREAD:2026-12-17T15:00:00+00:00"
    assert trading_stopped(KillSwitchOrigin.GUARDIAN, SINCE).dedup_key == "stop:GUARDIAN:2026-12-17T15:00:00+00:00"
    assert trading_stopped_origin_unread(SINCE).dedup_key != trading_stopped_origin_unread(later).dedup_key
    assert entries_paused_origin_unread(SINCE).dedup_key == entries_paused_origin_unread(SINCE).dedup_key


def test_the_start_mark_does_not_change_the_key() -> None:
    assert (
        trading_stopped_origin_unread(SINCE, at_start=True).dedup_key == trading_stopped_origin_unread(SINCE).dedup_key
    )


def test_state_keys_still_ignore_the_instant() -> None:
    later = START + timedelta(minutes=1)
    assert (
        state_changed("api", ServiceState.OK, START).dedup_key == state_changed("api", ServiceState.OK, later).dedup_key
    )


def test_a_new_stop_within_the_window_is_sent_and_the_same_stop_is_not() -> None:
    rec = HttpRecorder()
    notifier, _, clock = build(rec, chats="111111")
    first = trading_stopped_origin_unread(clock.now())
    assert notifier.send(first).status is DeliveryStatus.SENT
    clock.advance(60)
    assert notifier.send(first).status is DeliveryStatus.DUPLICATE
    assert notifier.send(trading_stopped_origin_unread(clock.now())).status is DeliveryStatus.SENT
    assert len(rec.requests) == 2


def test_a_retry_after_a_partial_failure_only_targets_the_chats_not_yet_served() -> None:
    calls = {"n": 0}

    def second_chat_fails_once(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 2:
            return httpx.Response(502)
        return httpx.Response(200, json={"ok": True})

    rec = HttpRecorder(second_chat_fails_once)
    notifier, _, _ = build(rec, chats="111111,-100222222")
    alert = trading_stopped_origin_unread(SINCE, at_start=True)
    assert notifier.send(alert) == DeliveryOutcome(DeliveryStatus.FAILED, 1, FailureReason.HTTP_STATUS)
    assert notifier.send(alert) == DeliveryOutcome(DeliveryStatus.SENT, 2, None)
    assert [body["chat_id"] for body in rec.bodies()] == [111111, -100222222, -100222222]
    assert notifier.send(alert).status is DeliveryStatus.DUPLICATE
    assert len(rec.requests) == 3


# --- (c) Échec d'envoi : signalé et retenté dans les bornes -------------------------------------------------------


def test_named_bounds_have_their_values() -> None:
    assert H_NOTIFY_MAX_ATTEMPTS == 5
    assert H_NOTIFY_MAX_AGE_SECONDS == 3600.0


def test_a_failed_alert_is_logged_and_retried_on_the_next_tick() -> None:
    watchdog, sink, _ = dog([KillSwitchLevel.NONE, KillSwitchLevel.PAUSE_ENTRIES], Outcomes([FAILED, SENT]))
    with structlog.testing.capture_logs() as logs:
        watchdog.tick()
        first = watchdog.tick()
        second = watchdog.tick()
    assert first.pending == 1 and second.pending == 0
    assert kill_switch_kinds(sink) == [NotificationKind.PAUSE, NotificationKind.PAUSE]
    assert sink.sent[0] == sink.sent[1]
    failed = [e for e in logs if e["event"] == "watchdog.delivery_failed"]
    assert len(failed) == 1
    assert failed[0]["subject"] == "kill_switch" and failed[0]["attempt"] == 1
    assert failed[0]["status"] == "FAILED" and failed[0]["reason"] == "TRANSPORT"
    assert failed[0]["log_level"] == "warning"
    assert any(e["event"] == "watchdog.delivery_recovered" and e["attempt"] == 2 for e in logs)


@pytest.mark.parametrize("status", [DeliveryStatus.RATE_LIMITED, DeliveryStatus.FAILED])
def test_a_rate_limited_or_failed_send_is_pending(status: DeliveryStatus) -> None:
    outcome = DeliveryOutcome(status, 0, None if status is DeliveryStatus.RATE_LIMITED else FailureReason.TIMEOUT)
    watchdog, _, _ = dog([KillSwitchLevel.NONE, KillSwitchLevel.PAUSE_ENTRIES], Outcomes([outcome]))
    watchdog.tick()
    assert watchdog.tick().pending == 1


def test_a_duplicate_counts_as_delivered() -> None:
    duplicate = DeliveryOutcome(DeliveryStatus.DUPLICATE, 0, None)
    watchdog, _, _ = dog([KillSwitchLevel.NONE, KillSwitchLevel.PAUSE_ENTRIES], Outcomes([duplicate]))
    watchdog.tick()
    assert watchdog.tick().pending == 0


def test_a_pause_is_abandoned_after_the_maximum_attempts_and_never_silently() -> None:
    levels = [KillSwitchLevel.NONE, KillSwitchLevel.PAUSE_ENTRIES]
    watchdog, sink, _ = dog(levels, Outcomes([FAILED]))
    with structlog.testing.capture_logs() as logs:
        ticks = [watchdog.tick() for _ in range(H_NOTIFY_MAX_ATTEMPTS + 3)]
    assert len(sink.sent) == H_NOTIFY_MAX_ATTEMPTS
    abandoned = [t for t in ticks if t.abandoned]
    assert len(abandoned) == 1 and abandoned[0].abandoned == ("kill_switch",)
    assert ticks[-1].pending == 0
    events = [e for e in logs if e["event"] == "watchdog.delivery_abandoned"]
    assert len(events) == 1
    assert events[0]["log_level"] == "error" and events[0]["attempts"] == H_NOTIFY_MAX_ATTEMPTS
    assert sum(e["event"] == "watchdog.delivery_failed" for e in logs) == H_NOTIFY_MAX_ATTEMPTS


def test_a_pause_older_than_the_maximum_age_is_abandoned_without_another_send() -> None:
    watchdog, sink, clock = dog([KillSwitchLevel.NONE, KillSwitchLevel.PAUSE_ENTRIES], Outcomes([FAILED]))
    watchdog.tick()
    watchdog.tick()
    clock.advance(H_NOTIFY_MAX_AGE_SECONDS - 1)
    assert watchdog.tick().pending == 1
    assert len(sink.sent) == 2
    clock.advance(1)
    with structlog.testing.capture_logs() as logs:
        tick = watchdog.tick()
    assert tick.abandoned == ("kill_switch",) and tick.pending == 0
    assert len(sink.sent) == 2
    assert any(e["event"] == "watchdog.delivery_abandoned" and e["log_level"] == "error" for e in logs)


def test_a_stop_alert_never_expires_while_the_stop_stays_active() -> None:
    watchdog, sink, clock = dog([KillSwitchLevel.CLOSE_ALL_AND_LOCK], Outcomes([FAILED]))
    with structlog.testing.capture_logs() as logs:
        for _ in range(3 * H_NOTIFY_MAX_ATTEMPTS):
            tick = watchdog.tick()
            assert tick.pending == 1 and tick.abandoned == ()
            clock.advance(H_NOTIFY_MAX_AGE_SECONDS / 2)
    assert len(sink.sent) == 3 * H_NOTIFY_MAX_ATTEMPTS
    failed = [e for e in logs if e["event"] == "watchdog.delivery_failed"]
    assert len(failed) == 3 * H_NOTIFY_MAX_ATTEMPTS
    assert all(e["log_level"] == "error" for e in failed)


def test_once_the_stop_is_rearmed_its_pending_alert_falls_back_under_the_bounds() -> None:
    levels = [KillSwitchLevel.CLOSE_ALL_AND_LOCK] * (H_NOTIFY_MAX_ATTEMPTS + 1) + [KillSwitchLevel.NONE]
    watchdog, sink, _ = dog(levels, Outcomes([FAILED]))
    for _ in range(H_NOTIFY_MAX_ATTEMPTS + 1):
        assert watchdog.tick().abandoned == ()
    sends = len(sink.sent)
    tick = watchdog.tick()
    assert tick.abandoned == ("kill_switch",) and tick.pending == 0
    assert len(sink.sent) == sends


def test_a_newer_level_supersedes_the_pending_alert() -> None:
    levels = [KillSwitchLevel.NONE, KillSwitchLevel.PAUSE_ENTRIES, KillSwitchLevel.CLOSE_ALL_AND_LOCK]
    watchdog, sink, _ = dog(levels, Outcomes([FAILED, FAILED, SENT]))
    with structlog.testing.capture_logs() as logs:
        for _ in levels:
            tick = watchdog.tick()
    assert kill_switch_kinds(sink) == [NotificationKind.PAUSE, NotificationKind.PAUSE, NotificationKind.STOP]
    assert tick.pending == 0
    assert any(
        e["event"] == "watchdog.delivery_superseded" and e["subject"] == "kill_switch" and e["kind"] == "PAUSE"
        for e in logs
    )


def test_a_failed_service_transition_is_retried_too() -> None:
    clock = FixedClock(START)
    states = iter([{"tia_exec": ServiceState.OK}, {"tia_exec": ServiceState.STOPPED}])
    current: dict[str, ServiceState] = {}

    def source() -> object:
        current.update(next(states, current))
        return report(clock, dict(current))

    sink = Outcomes([FAILED, SENT])
    watchdog = Watchdog(source, sink, clock)  # type: ignore[arg-type]
    watchdog.tick()
    assert watchdog.tick().pending == 1
    assert watchdog.tick().pending == 0
    assert [n.dedup_key for n in sink.sent] == ["state:tia_exec:STOPPED", "state:tia_exec:STOPPED"]


def test_watch_reports_pending_and_abandoned_sends_when_it_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    since = NOW - timedelta(minutes=1)
    repo = FakeRepository(kill=r.KillSwitchRow("CLOSE_ALL_AND_LOCK", since, since))
    monkeypatch.setattr(cli_ops, "open_repository", lambda **_kwargs: repo)
    monkeypatch.setattr(cli_ops, "make_clock", lambda: FixedClock(NOW))
    monkeypatch.setattr(cli_ops, "build_notifier", lambda **_kwargs: Outcomes([FAILED]))
    result = CliRunner().invoke(cli_ops.ops_app, ["watch", "--ticks", "2", "--interval", "1"])
    assert result.exit_code == 0, result.output
    assert "Envois en attente : 1 ; abandonnés : 0." in result.output
