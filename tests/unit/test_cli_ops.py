"""``traderia ops`` du jalon 1.9 : état des services et chien de garde, sans base ni réseau. Tests d'abord.

Le journal seul est le notificateur par défaut ; Telegram n'est construit que sur option explicite.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.unit.test_api_read import NOW, FakeRepository
from traderia.api import read as r
from traderia.api.ops import HeartbeatSettings, derive_health
from traderia.cli import ops as cli_ops
from traderia.core.contracts import ClockCheck
from traderia.core.ports import FixedClock
from traderia.notify.delivery import LogNotifier

pytestmark = pytest.mark.unit

runner = CliRunner()


def rows() -> tuple[r.ServiceRow, ...]:
    return (
        r.ServiceRow("tia_exec", "running", NOW - timedelta(seconds=5), 1),
        r.ServiceRow("tia_ops", "running", NOW - timedelta(seconds=45), 1),
    )


@pytest.fixture
def offline(monkeypatch: pytest.MonkeyPatch) -> FakeRepository:
    repo = FakeRepository(service_rows=rows())
    monkeypatch.setattr(cli_ops, "open_repository", lambda **_kwargs: repo)
    monkeypatch.setattr(cli_ops, "make_clock", lambda: FixedClock(NOW))
    return repo


def test_report_lines_are_french_and_flag_the_clock() -> None:
    lines = cli_ops.format_report(derive_health(rows(), NOW, HeartbeatSettings()))
    text = "\n".join(lines)
    assert "horloge non qualifiée" in text
    assert "tia_exec : en fonctionnement" in text and "tia_ops : dégradé" in text
    assert "tia_lab : inconnu (aucun battement)" in text
    assert "UNKNOWN" not in text and "DEGRADED" not in text


def test_active_clock_is_not_flagged() -> None:
    report = derive_health(rows(), NOW, HeartbeatSettings(clock_check=ClockCheck.ACTIVE))
    assert "horloge non qualifiée" not in "\n".join(cli_ops.format_report(report))


def test_status_prints_every_service(offline: FakeRepository) -> None:
    result = runner.invoke(cli_ops.ops_app, ["status"])
    assert result.exit_code == 0, result.output
    assert result.output.count("tia_") == 8


def test_watch_uses_the_log_notifier_by_default(offline: FakeRepository, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_telegram(**_kwargs: object) -> None:
        raise AssertionError("Telegram construit sans option explicite")

    monkeypatch.setattr(cli_ops, "telegram_notifier", no_telegram)
    built: list[object] = []
    original = cli_ops.build_notifier

    def spy(*, telegram: bool, **kwargs: object) -> object:
        notifier = original(telegram=telegram, **kwargs)  # type: ignore[arg-type]
        built.append(notifier)
        return notifier

    monkeypatch.setattr(cli_ops, "build_notifier", spy)
    result = runner.invoke(cli_ops.ops_app, ["watch", "--ticks", "2", "--interval", "10"])
    assert result.exit_code == 0, result.output
    assert len(built) == 1 and isinstance(built[0], LogNotifier)
    assert "ne redémarre rien" in result.output


def test_telegram_only_on_explicit_option(offline: FakeRepository, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bool] = []

    def fake_telegram(**_kwargs: object) -> LogNotifier:
        calls.append(True)
        return LogNotifier()

    monkeypatch.setattr(cli_ops, "telegram_notifier", fake_telegram)
    result = runner.invoke(cli_ops.ops_app, ["watch", "--ticks", "1", "--telegram"])
    assert result.exit_code == 0, result.output
    assert calls == [True]


@pytest.mark.parametrize("interval", ["0", "-5", "4000"])
def test_watch_refuses_a_bad_interval(offline: FakeRepository, interval: str) -> None:
    result = runner.invoke(cli_ops.ops_app, ["watch", "--ticks", "1", "--interval", interval])
    assert result.exit_code != 0


def test_invalid_heartbeat_file_refuses_to_start(offline: FakeRepository, tmp_path: Path) -> None:
    bad = tmp_path / "heartbeat.yaml"
    bad.write_text("degraded_after_seconds: 30\n", encoding="utf-8")
    result = runner.invoke(cli_ops.ops_app, ["status", "--heartbeat", str(bad)])
    assert result.exit_code == 1
    assert "Refus" in result.output
