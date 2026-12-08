"""Intégrité de l'autorisation d'IA, phase 1 : chargement fermé, aucune dépense possible par simple édition du YAML."""

from __future__ import annotations

import hashlib
import socket
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from traderia.cli import app as cli
from traderia.core.ports import FixedClock
from traderia.models_gateway.caps import (
    UNSIGNED_POSITIVE,
    AuthorizationRefusedError,
    file_sha256,
    load_authorization,
    verify_authorization,
)

SHIPPED = Path("config/models/authorization.yaml")
CLOCK = FixedClock(datetime(2026, 12, 8, 12, tzinfo=UTC))
ZERO = 'paid_daily_usd_authorized: "0"\ndecided_on: 2026-12-07\ndecided_by: OWNER\n'
runner = CliRunner()


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "authorization.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_shipped_authorization_is_zero_and_refuses_paid_ai() -> None:
    report = verify_authorization(SHIPPED, clock=CLOCK)
    assert report.authorized_usd == 0
    assert report.sha256 == file_sha256(SHIPPED)
    assert "IA payante : refusée" in report.lines()[-1]


@pytest.mark.parametrize("amount", ["0.01", "1", "1000000"])
def test_editing_the_yaml_alone_never_authorizes_a_paid_call(tmp_path: Path, amount: str) -> None:
    path = _write(tmp_path, ZERO.replace('"0"', f'"{amount}"'))
    for load in (lambda: load_authorization(path), lambda: verify_authorization(path, clock=CLOCK)):
        with pytest.raises(AuthorizationRefusedError, match="sans signature"):
            load()
    assert "phase 2" in UNSIGNED_POSITIVE


def test_a_missing_authorization_is_refused(tmp_path: Path) -> None:
    with pytest.raises(AuthorizationRefusedError, match="absente"):
        verify_authorization(tmp_path / "authorization.yaml", clock=CLOCK)


@pytest.mark.parametrize(
    "text",
    [
        "paid_daily_usd_authorized: [",  # YAML invalide
        ZERO + "unexpected: 1\n",  # champ inconnu
        ZERO.replace("OWNER", "OPERATOR"),  # décideur autre que le propriétaire
        ZERO.replace('"0"', '"-1"'),  # montant négatif
        ZERO + "schema_version: 2\n",  # version inconnue
        "- 0\n",  # pas une correspondance
    ],
)
def test_an_unreadable_or_inconsistent_authorization_is_refused(tmp_path: Path, text: str) -> None:
    with pytest.raises(AuthorizationRefusedError, match="IA payante refusée"):
        verify_authorization(_write(tmp_path, text), clock=CLOCK)


def test_a_decision_dated_in_the_future_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, ZERO.replace("2026-12-07", "2026-12-09"))
    with pytest.raises(AuthorizationRefusedError, match="postérieure"):
        verify_authorization(path, clock=CLOCK)


def test_the_decision_day_is_the_utc_day_of_the_injected_clock(tmp_path: Path) -> None:
    path = _write(tmp_path, ZERO)  # décidée le 2026-12-07
    midnight = datetime(2026, 12, 7, tzinfo=UTC)
    with pytest.raises(AuthorizationRefusedError, match="postérieure"):
        verify_authorization(path, clock=FixedClock(midnight - timedelta(microseconds=1)))
    assert verify_authorization(path, clock=FixedClock(midnight)).decided_on == midnight.date()
    # 2026-12-07 01:00 à UTC+2 est encore le 2026-12-06 en UTC : refusée
    eastern = datetime(2026, 12, 7, 1, tzinfo=timezone(timedelta(hours=2)))
    with pytest.raises(AuthorizationRefusedError, match="postérieure"):
        load_authorization(path, clock=FixedClock(eastern))


def test_the_digest_and_the_parsed_values_come_from_one_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _write(tmp_path, ZERO)
    shipped_bytes = path.read_bytes()
    reads: list[Path] = []
    original = Path.read_bytes

    def read_then_swap(self: Path) -> bytes:
        data = original(self)
        reads.append(self)
        self.write_text(ZERO.replace('"0"', '"5"'), encoding="utf-8")  # le fichier change juste après la lecture
        return data

    monkeypatch.setattr(Path, "read_bytes", read_then_swap)
    report = verify_authorization(path, clock=CLOCK)
    monkeypatch.undo()
    assert reads == [path]  # une seule ouverture
    assert report.authorized_usd == 0
    assert report.sha256 == hashlib.sha256(shipped_bytes).hexdigest() != file_sha256(path)


def test_a_change_since_the_last_deployment_is_reported(tmp_path: Path) -> None:
    path = _write(tmp_path, ZERO + 'note: "relu"\n')
    first = verify_authorization(path, clock=CLOCK)
    assert not first.changed_since_last_deployment and "premier déploiement" in first.lines()[1]
    same = verify_authorization(path, clock=CLOCK, previous_sha256=first.sha256)
    assert not same.changed_since_last_deployment and "identique" in same.lines()[1]
    changed = verify_authorization(path, clock=CLOCK, previous_sha256="0" * 64)
    assert changed.changed_since_last_deployment and "modifiée" in changed.lines()[1]


def test_the_report_carries_amounts_dates_and_digests_only(tmp_path: Path) -> None:
    path = _write(tmp_path, ZERO + 'note: "do-not-echo-this-note"\n')
    text = "\n".join(verify_authorization(path, clock=CLOCK).lines())
    assert "do-not-echo-this-note" not in text and str(tmp_path) not in text


def test_cli_checks_the_authorization_offline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("aucun accès réseau")

    monkeypatch.setattr(httpx.Client, "__init__", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    ok = runner.invoke(cli.app, ["models", "authorization", "--authorization", str(SHIPPED)])
    assert ok.exit_code == 0, ok.output
    assert "IA payante : refusée" in ok.output
    positive = _write(tmp_path, ZERO.replace('"0"', '"5"'))
    refused = runner.invoke(cli.app, ["models", "authorization", "--authorization", str(positive)])
    assert refused.exit_code == 1 and "sans signature" in refused.output
