"""Fichier du calendrier que le système refuse de lire, et devises vraiment suivies (ADR 0046). Données FICTIVES."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests import calendar_samples as cs
from tests.unit.test_collect_calendar_official import Setup, refused
from traderia.collect.calendar import CalendarOutcome, CalendarRefusal

BLOCKED = ("eurusd-official.yaml", "importance-eurusd.yaml", "v.json")


def _block(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Le verrou d'un autre programme sous Windows : la lecture lève ``PermissionError``."""
    real = Path.read_bytes

    def read(path: Path) -> bytes:
        if path.name == name:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", read)


@pytest.mark.parametrize("name", BLOCKED)
def test_a_file_the_system_refuses_is_a_named_refusal_that_ends_by_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    s = Setup(tmp_path)
    s.verify()
    with monkeypatch.context() as locked:
        _block(locked, name)
        outcome = s.load()
    assert outcome.calendar is None
    assert outcome.refusal is CalendarRefusal.FILE_UNREADABLE
    assert outcome.detail == f"lecture refusée par le système : {name}"
    assert s.load().refusal is None


def test_a_folder_the_system_refuses_is_not_an_empty_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = Setup(tmp_path)
    s.verify()

    def refuse(path: Path) -> None:
        raise PermissionError(13, "Permission denied", str(path))

    with monkeypatch.context() as locked:
        locked.setattr(Path, "iterdir", refuse)
        refused(s, CalendarRefusal.FILE_UNREADABLE)
    assert s.load().refusal is None


@pytest.mark.parametrize("which", ["list", "table"])
def test_a_folder_in_place_of_a_file_is_a_named_refusal(tmp_path: Path, which: str) -> None:
    """Une vraie erreur du système, sans double : lire un dossier comme un fichier."""
    s = Setup(tmp_path)
    s.verify()
    path = s.list_path if which == "list" else s.table_path
    path.unlink()
    path.mkdir()
    refused(s, CalendarRefusal.FILE_UNREADABLE)


def test_a_verification_still_being_copied_under_another_name_is_not_read(tmp_path: Path) -> None:
    s = Setup(tmp_path)
    s.verify()
    (s.verifications / "w.json.partiel").write_bytes(b"{")
    assert s.load().refusal is None


def test_a_verification_is_read_whatever_the_case_of_its_suffix(tmp_path: Path) -> None:
    """Un document déposé en ``.JSON`` ne doit pas être ignoré en silence."""
    s = Setup(tmp_path)
    s.verify(name="v.JSON")
    assert s.load().refusal is None


def _followed(root: Path, *declared: str) -> frozenset[str]:
    """Une période sans mois entier : la vraisemblance n'exige alors aucune publication."""
    start, end = datetime(2027, 2, 3, tzinfo=UTC), datetime(2027, 2, 27, tzinfo=UTC)
    s = Setup(root, cs.release_list([], currencies=declared, valid_from=start, valid_until=end))
    s.verify()
    outcome: CalendarOutcome = s.load()
    assert outcome.calendar is not None, outcome.detail
    return outcome.calendar.covered_currencies


def test_the_followed_currencies_are_the_declared_ones_with_a_covered_category(tmp_path: Path) -> None:
    assert _followed(tmp_path, "EUR", "USD") == {"EUR", "USD"}


def test_a_currency_only_declared_is_not_followed(tmp_path: Path) -> None:
    assert _followed(tmp_path, "EUR", "USD", "GBP") == {"EUR", "USD"}


def test_a_currency_the_list_does_not_declare_is_not_followed(tmp_path: Path) -> None:
    assert _followed(tmp_path, "USD") == {"USD"}
