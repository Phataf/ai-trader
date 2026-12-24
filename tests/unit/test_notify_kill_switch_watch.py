"""Tâche 4.11, E6 : le chien de garde notifie les transitions de l'arrêt d'urgence, origine non lue. Tests d'abord.

Le niveau est lu dans ``tia.kill_switch_states`` sous ``tia_ui`` (niveau et instant seulement, jamais le motif) : aucun
droit nouveau. L'origine n'y est pas lisible ; le message le dit (« origine non lue », arbitrage de la coordination du
2026-12-17) au lieu de l'inventer. Une pause ne ferme rien ; un arrêt demande une fermeture que seul le courtier, par la
réconciliation, confirmera.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta, timezone

import pytest
import structlog
from typer.testing import CliRunner

from tests.unit.test_api_read import NOW, FakeRepository
from tests.unit.test_notify_watchdog import Recorder, Script, report
from traderia.api import read as r
from traderia.api.ops import HeartbeatSettings, OpsHealth
from traderia.cli import ops as cli_ops
from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin, ServiceState
from traderia.core.ports import FixedClock
from traderia.notify.messages import (
    ORIGIN_LABELS,
    Notification,
    NotificationKind,
    entries_paused_origin_unread,
    render,
    trading_stopped_origin_unread,
)
from traderia.notify.watchdog import KillSwitchReading, Watchdog

pytestmark = pytest.mark.unit

AT = datetime(2026, 12, 17, 7, 5, tzinfo=UTC)
UNREAD = "origine non lue"
CONFIRMED_CLOSE = ("positions fermées", "fermeture confirmée", "positions sont fermées", "ont été fermées")


# --- Messages -----------------------------------------------------------------------------------------------------


def test_pause_with_unread_origin_says_so_and_closes_nothing() -> None:
    n = entries_paused_origin_unread(AT)
    text = render(n)
    assert n.kind is NotificationKind.PAUSE and n.level is KillSwitchLevel.PAUSE_ENTRIES and n.origin is None
    assert UNREAD in text
    assert "Aucune nouvelle position ne sera ouverte." in text
    assert "Les positions existantes ne sont pas fermées par cette pause." in text
    assert "2026-12-17 07:05 UTC" in text
    assert not any(label in text for label in ORIGIN_LABELS.values())


def test_stop_with_unread_origin_never_claims_a_confirmed_close() -> None:
    n = trading_stopped_origin_unread(AT)
    text = render(n)
    assert n.kind is NotificationKind.STOP and n.level is KillSwitchLevel.CLOSE_ALL_AND_LOCK and n.origin is None
    assert UNREAD in text
    assert "fermeture des positions demandée, non confirmée par ce message" in text
    assert "Réarmement par document signé seulement." in text
    assert not any(claim in text.lower() for claim in CONFIRMED_CLOSE)
    assert not any(label in text for label in ORIGIN_LABELS.values())


def test_unread_origin_has_its_own_dedup_key() -> None:
    assert entries_paused_origin_unread(AT).dedup_key == "pause:ORIGIN_UNREAD:2026-12-17T07:05:00+00:00"
    assert trading_stopped_origin_unread(AT).dedup_key == "stop:ORIGIN_UNREAD:2026-12-17T07:05:00+00:00"


def test_origin_is_either_known_or_declared_unread_never_both_nor_neither() -> None:
    with pytest.raises(ValueError, match="PAUSE"):
        Notification(
            kind=NotificationKind.PAUSE,
            occurred_at=AT,
            level=KillSwitchLevel.PAUSE_ENTRIES,
            origin=KillSwitchOrigin.OWNER_CLI,
            origin_unread=True,
        )
    with pytest.raises(ValueError, match="STOP"):
        Notification(kind=NotificationKind.STOP, occurred_at=AT, level=KillSwitchLevel.CLOSE_ALL_AND_LOCK)
    with pytest.raises(ValueError, match="STATE"):
        Notification(
            kind=NotificationKind.STATE, occurred_at=AT, service="api", state=ServiceState.OK, origin_unread=True
        )


# --- Chien de garde -----------------------------------------------------------------------------------------------


class Levels:
    """Suite de lectures préparées de l'arrêt d'urgence ; ``None`` = lecture impossible ou valeur inconnue."""

    def __init__(self, levels: Sequence[KillSwitchLevel | None], since: datetime | None = AT) -> None:
        self._levels: Iterator[KillSwitchLevel | None] = iter(levels)
        self._since = since

    def __call__(self) -> KillSwitchReading:
        level = next(self._levels)
        return KillSwitchReading(level=level, since=None if level is None else self._since)


def dog(levels: Sequence[KillSwitchLevel | None], *, since: datetime | None = AT) -> tuple[Watchdog, Recorder]:
    clock = FixedClock(datetime(2026, 12, 17, 7, 10, tzinfo=UTC))
    sent = Recorder()
    reports = Script([report(clock) for _ in levels])
    return Watchdog(reports, sent, clock, kill_switch=Levels(levels, since)), sent


def run(watchdog: Watchdog, ticks: int) -> list[object]:
    return [watchdog.tick().kill_switch for _ in range(ticks)]


def test_first_reading_raises_an_alert_when_a_stop_is_active() -> None:
    watchdog, sent = dog([KillSwitchLevel.CLOSE_ALL_AND_LOCK])
    tick = watchdog.tick()
    assert tick.baseline and tick.kill_switch is not None
    assert [(n.kind, n.at_start) for n in sent.sent] == [(NotificationKind.STOP, True)]


def test_pause_then_stop_are_each_notified_once_with_origin_unread() -> None:
    levels = [
        KillSwitchLevel.NONE,
        KillSwitchLevel.PAUSE_ENTRIES,
        KillSwitchLevel.PAUSE_ENTRIES,
        KillSwitchLevel.CLOSE_ALL_AND_LOCK,
        KillSwitchLevel.CLOSE_ALL_AND_LOCK,
    ]
    watchdog, sent = dog(levels)
    changes = run(watchdog, len(levels))
    assert [n.kind for n in sent.sent] == [NotificationKind.PAUSE, NotificationKind.STOP]
    assert all(n.origin is None and n.origin_unread for n in sent.sent)
    assert all(n.occurred_at == AT for n in sent.sent)  # l'instant du changement de niveau, pas celui du relevé
    assert [c is not None for c in changes] == [False, True, False, True, False]


def test_direct_stop_from_none_is_a_stop_message() -> None:
    watchdog, sent = dog([KillSwitchLevel.NONE, KillSwitchLevel.CLOSE_ALL_AND_LOCK])
    run(watchdog, 2)
    assert [n.kind for n in sent.sent] == [NotificationKind.STOP]


def test_rearm_to_none_is_logged_not_notified() -> None:
    watchdog, sent = dog([KillSwitchLevel.CLOSE_ALL_AND_LOCK, KillSwitchLevel.NONE])
    with structlog.testing.capture_logs() as logs:
        changes = run(watchdog, 2)
    assert [(n.kind, n.at_start) for n in sent.sent] == [(NotificationKind.STOP, True)]  # démarrage ; réarmement muet
    change = changes[1]
    assert change is not None
    assert getattr(change, "outcome", "absent") is None
    assert any(
        e["event"] == "watchdog.kill_switch" and e["previous"] == "CLOSE_ALL_AND_LOCK" and e["current"] == "NONE"
        for e in logs
    )


def test_unreadable_level_keeps_the_last_known_one_and_is_logged() -> None:
    levels = [KillSwitchLevel.NONE, None, KillSwitchLevel.PAUSE_ENTRIES, None, KillSwitchLevel.PAUSE_ENTRIES]
    watchdog, sent = dog(levels)
    with structlog.testing.capture_logs() as logs:
        run(watchdog, len(levels))
    assert [n.kind for n in sent.sent] == [NotificationKind.PAUSE]  # une seule pause, malgré les lectures manquées
    assert sum(e["event"] == "watchdog.kill_switch_unread" for e in logs) == 2


def test_unreadable_first_reading_makes_the_next_readable_one_the_start_reading() -> None:
    watchdog, sent = dog([None, KillSwitchLevel.PAUSE_ENTRIES, KillSwitchLevel.CLOSE_ALL_AND_LOCK])
    run(watchdog, 3)
    assert [(n.kind, n.at_start) for n in sent.sent] == [(NotificationKind.PAUSE, True), (NotificationKind.STOP, False)]


def test_change_instant_is_taken_in_utc_or_falls_back_to_the_report_time() -> None:
    paris = datetime(2026, 12, 17, 8, 5, tzinfo=timezone(timedelta(hours=1)))
    watchdog, sent = dog([KillSwitchLevel.NONE, KillSwitchLevel.PAUSE_ENTRIES], since=paris)
    run(watchdog, 2)
    assert sent.sent[0].occurred_at == AT and sent.sent[0].occurred_at.utcoffset() == timedelta(0)
    watchdog, sent = dog([KillSwitchLevel.NONE, KillSwitchLevel.PAUSE_ENTRIES], since=None)
    run(watchdog, 2)
    assert sent.sent[0].occurred_at == datetime(2026, 12, 17, 7, 10, tzinfo=UTC)


def test_without_a_kill_switch_source_nothing_changes() -> None:
    clock = FixedClock(AT)
    sent = Recorder()
    watchdog = Watchdog(Script([report(clock), report(clock)]), sent, clock)
    assert [watchdog.tick().kill_switch for _ in range(2)] == [None, None]
    assert sent.sent == []


# --- Lecture par la ligne de commande -----------------------------------------------------------------------------


def test_reading_maps_known_levels_only() -> None:
    since = NOW - timedelta(minutes=3)
    control = r.ServiceRow("tia_control", "running", NOW, 1)
    for level in KillSwitchLevel:
        repo = FakeRepository(kill=r.KillSwitchRow(level.value, since, since), service_rows=[control])
        health = OpsHealth(repo, FixedClock(NOW), HeartbeatSettings()).health
        assert cli_ops.read_kill_switch(repo, health) == KillSwitchReading(level=level, since=since)
    for raw in ("WEIRD", "pause_entries", ""):
        repo = FakeRepository(kill=r.KillSwitchRow(raw, since, since))
        assert cli_ops.read_kill_switch(repo) == KillSwitchReading(level=None, since=None)


def test_reading_failure_or_absence_is_not_a_level() -> None:
    assert cli_ops.read_kill_switch(FakeRepository(kill=None)) == KillSwitchReading(level=None, since=None)
    failing = FakeRepository(kill=r.ReadError("OperationalError", "08006"))
    with structlog.testing.capture_logs() as logs:
        assert cli_ops.read_kill_switch(failing) == KillSwitchReading(level=None, since=None)
    assert any(e["event"] == "api_read_unavailable" and e["section"] == "kill_switch" for e in logs)


def test_watch_wires_the_kill_switch_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    since = NOW - timedelta(minutes=1)
    repo = FakeRepository(kill=r.KillSwitchRow("PAUSE_ENTRIES", since, since))
    monkeypatch.setattr(cli_ops, "open_repository", lambda **_kwargs: repo)
    monkeypatch.setattr(cli_ops, "make_clock", lambda: FixedClock(NOW))
    built: list[Watchdog] = []
    real = Watchdog

    def spy(*args: object, **kwargs: object) -> Watchdog:
        watchdog = real(*args, **kwargs)  # type: ignore[arg-type]
        built.append(watchdog)
        return watchdog

    monkeypatch.setattr(cli_ops, "Watchdog", spy)
    result = CliRunner().invoke(cli_ops.ops_app, ["watch", "--ticks", "1", "--interval", "1"])
    assert result.exit_code == 0, result.output
    assert len(built) == 1
    assert built[0].kill_switch_source is not None
    assert built[0].kill_switch_source() == KillSwitchReading(level=KillSwitchLevel.PAUSE_ENTRIES, since=since)
