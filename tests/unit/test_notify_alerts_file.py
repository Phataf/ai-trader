"""Le fichier qui dit si les alertes marchent (``traderia.notify.alerts_file`` ; ADR 0058, question 7).

- Relu tel qu'il a été écrit ; seulement les six champs annoncés.
- Tout ce qui n'est pas exactement attendu est illisible, sans jamais lever.
- Remplacé pendant une lecture : l'ancien ou le nouveau, jamais un mélange.
"""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from tests.factories import NOW
from traderia.core.contracts.enums import DataOrigin
from traderia.notify.alerts_file import (
    MAX_BYTES,
    AlertsFile,
    AlertsUnread,
    read_alerts_file,
    write_alerts_file,
)

pytestmark = pytest.mark.unit

ALERTS = AlertsFile(
    account_ref="sim-s01",
    data_origin=DataOrigin.SIMULATED,
    checked_at=NOW,
    remote_accepted_at=NOW - timedelta(hours=1),
    remote_failing_since=NOW - timedelta(minutes=3),
)
FIELDS = {"version", "account_ref", "data_origin", "checked_at", "remote_accepted_at", "remote_failing_since"}
REPLACEMENTS = 200


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "alertes.json"


def written(path: Path) -> dict[str, Any]:
    write_alerts_file(path, ALERTS)
    found: dict[str, Any] = json.loads(path.read_bytes())
    return found


@pytest.mark.parametrize("alerts", [ALERTS, replace(ALERTS, remote_accepted_at=None, remote_failing_since=None)])
def test_what_is_written_is_read_back(path: Path, alerts: AlertsFile) -> None:
    write_alerts_file(path, alerts)
    assert read_alerts_file(path) == alerts


def test_the_file_holds_the_six_fields_and_nothing_else(path: Path) -> None:
    assert written(path).keys() == FIELDS
    assert [found.name for found in path.parent.iterdir()] == [path.name]  # aucun fichier de travail ne reste


def test_an_absent_file_is_told_apart(path: Path) -> None:
    assert read_alerts_file(path) is AlertsUnread.MISSING


def test_a_file_cut_at_any_byte_is_never_read(path: Path) -> None:
    write_alerts_file(path, ALERTS)
    whole = path.read_bytes()
    for size in range(len(whole)):
        path.write_bytes(whole[:size])
        assert read_alerts_file(path) is AlertsUnread.UNREADABLE, size


@pytest.mark.parametrize("name", sorted(FIELDS))
def test_a_missing_field_is_refused(path: Path, name: str) -> None:
    fields = written(path)
    del fields[name]
    path.write_text(json.dumps(fields), encoding="ascii")
    assert read_alerts_file(path) is AlertsUnread.UNREADABLE


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("inconnu", 1),
        ("version", 2),
        ("version", 1.0),
        ("version", True),
        ("version", "1"),
        ("version", None),
        ("account_ref", "Sim S01"),
        ("account_ref", ""),
        ("account_ref", 7),
        ("data_origin", "AUTRE"),
        ("data_origin", None),
        ("checked_at", None),
        ("checked_at", 0),
        ("checked_at", ""),
        ("checked_at", "2027-01-04"),
        ("checked_at", "2027-01-04T10:00:00.000000"),
        ("checked_at", "2027-01-04T10:00:00+00:00"),
        ("checked_at", "2027-01-04T10:00:00.000000+01:00"),
        ("remote_accepted_at", "hier"),
        ("remote_accepted_at", False),
        ("remote_failing_since", []),
    ],
)
def test_an_unexpected_value_is_refused(path: Path, name: str, value: object) -> None:
    path.write_text(json.dumps({**written(path), name: value}), encoding="ascii")
    assert read_alerts_file(path) is AlertsUnread.UNREADABLE


def test_a_field_given_twice_is_refused(path: Path) -> None:
    write_alerts_file(path, ALERTS)
    path.write_bytes(path.read_bytes().replace(b"{", b'{"version": 1, ', 1))
    assert read_alerts_file(path) is AlertsUnread.UNREADABLE


@pytest.mark.parametrize(
    "content",
    [b"", b"null", b"[]", b"1", b"\xff\xfe", b"[" * MAX_BYTES, b"9" * MAX_BYTES, b"\x00" * 200],
    ids=["vide", "null", "liste", "nombre", "octets", "imbrique", "long", "zeros"],
)
def test_any_other_content_is_unreadable(path: Path, content: bytes) -> None:
    path.write_bytes(content)
    assert read_alerts_file(path) is AlertsUnread.UNREADABLE


@pytest.mark.parametrize(("size", "read"), [(MAX_BYTES, True), (MAX_BYTES + 1, False)])
def test_the_size_is_limited(path: Path, size: int, read: bool) -> None:
    write_alerts_file(path, ALERTS)
    path.write_bytes(path.read_bytes().ljust(size))
    assert read_alerts_file(path) == (ALERTS if read else AlertsUnread.UNREADABLE)


def test_a_folder_in_its_place_is_unreadable(path: Path) -> None:
    path.mkdir()
    assert read_alerts_file(path) is AlertsUnread.UNREADABLE


@pytest.mark.parametrize(
    "stamp", [NOW.replace(tzinfo=None), NOW.astimezone(timezone(timedelta(hours=2)))], ids=["sans-fuseau", "autre"]
)
@pytest.mark.parametrize("name", ["checked_at", "remote_accepted_at", "remote_failing_since"])
def test_an_hour_outside_utc_is_never_written(name: str, stamp: datetime) -> None:
    changes: dict[str, Any] = {name: stamp}
    with pytest.raises(ValueError, match="UTC"):
        replace(ALERTS, **changes)


def test_a_writing_that_fails_keeps_the_former_file(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_alerts_file(path, ALERTS)

    def fails(_self: Path, _target: Path) -> Path:
        raise OSError("disque plein")

    monkeypatch.setattr(Path, "replace", fails)
    with pytest.raises(OSError, match="disque plein"):
        write_alerts_file(path, replace(ALERTS, checked_at=NOW + timedelta(minutes=1)))
    assert read_alerts_file(path) == ALERTS
    assert [found.name for found in path.parent.iterdir()] == [path.name]


def test_a_file_replaced_while_it_is_read_is_the_old_or_the_new(path: Path) -> None:
    """Les trois heures avancent ensemble : un mélange se verrait."""

    def at(rank: int) -> AlertsFile:
        moment = NOW + timedelta(seconds=rank)
        return replace(ALERTS, checked_at=moment, remote_accepted_at=moment, remote_failing_since=moment)

    write_alerts_file(path, at(0))
    done, failures = threading.Event(), list[Exception]()

    def write() -> None:
        try:
            for rank in range(1, REPLACEMENTS + 1):
                write_alerts_file(path, at(rank))
        except OSError as error:
            failures.append(error)
        finally:
            done.set()

    writer = threading.Thread(target=write)
    writer.start()
    seen: list[AlertsFile] = []
    while not done.wait(0.001):  # le vrai lecteur relit chaque seconde
        found = read_alerts_file(path)
        assert found is not AlertsUnread.MISSING
        if isinstance(found, AlertsFile):  # Windows peut refuser une lecture : elle vaut « illisible », sans danger
            seen.append(found)
    writer.join()
    assert failures == [] and seen
    assert all(one.checked_at == one.remote_accepted_at == one.remote_failing_since for one in seen)
    assert [one.checked_at for one in seen] == sorted(one.checked_at for one in seen)
    assert read_alerts_file(path) == at(REPLACEMENTS)
