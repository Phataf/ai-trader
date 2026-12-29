"""Les séances de XM déclarées (``config/demo/market_sessions.yaml``) : lecture stricte. Toutes les valeurs d'essai
sont inventées ; aucune n'est un relevé."""

from __future__ import annotations

import inspect
from datetime import date
from pathlib import Path

import pytest

from traderia.config import ConfigError, market_sessions
from traderia.config.market_sessions import load_declared_sessions
from traderia.core.contracts.enums import Weekday

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
VALID = """version: 1
accounts:
  xm-demo-a:
    "EURUSD#":
      observed_on: "2027-03-01"
      valid_until: "2027-04-30"
      evidence: "essai"
      days:
        sunday: {quote: [], trade: []}
        monday: {quote: ["00:05-23:55"], trade: ["00:10-24:00"]}
        tuesday: {quote: ["00:05-23:55"], trade: ["00:05-23:55"]}
        wednesday: {quote: ["00:05-23:55"], trade: ["00:05-23:55"]}
        thursday: {quote: ["00:05-23:55"], trade: ["00:05-23:55"]}
        friday: {quote: ["00:05-23:55"], trade: ["00:05-23:55"]}
        saturday: {quote: [], trade: []}
"""


@pytest.fixture
def written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "market_sessions.yaml"
    monkeypatch.setattr(market_sessions, "SESSIONS_FILE", path)
    return path


def test_the_file_is_fixed_and_no_parameter_changes_it() -> None:
    assert ROOT / "config" / "demo" / "market_sessions.yaml" == market_sessions.SESSIONS_FILE
    assert not inspect.signature(load_declared_sessions).parameters


@pytest.mark.usefixtures("written")
def test_without_a_file_nothing_is_declared() -> None:
    assert load_declared_sessions() == {}


def test_both_columns_of_each_day_are_kept(written: Path) -> None:
    written.write_text(VALID, encoding="utf-8")
    declared = load_declared_sessions()["xm-demo-a"]["EURUSD#"]
    assert (declared.observed_on, declared.valid_until) == (date(2027, 3, 1), date(2027, 4, 30))
    monday = [(one.start_minute, one.end_minute) for one in declared.sessions if one.day is Weekday.MONDAY]
    assert monday == [(5, 1435), (10, 1440)]
    assert not [one for one in declared.sessions if one.day in (Weekday.SATURDAY, Weekday.SUNDAY)]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("        saturday: {quote: [], trade: []}\n", ""),
        ('monday: {quote: ["00:05-23:55"]', 'monday: {quote: ["23:55-00:05"]'),
        ('monday: {quote: ["00:05-23:55"]', 'monday: {quote: ["00:05-24:01"]'),
        ('valid_until: "2027-04-30"', 'valid_until: "2027-06-02"'),
        ('valid_until: "2027-04-30"', 'valid_until: "2027-02-28"'),
        ('      evidence: "essai"\n', ""),
        ("      days:\n", "      holidays: []\n      days:\n"),
        ("xm-demo-a:", "xm-sim-a:"),
    ],
    ids=[
        "day-missing",
        "session-backwards",
        "after-midnight",
        "valid-too-long",
        "valid-before-read",
        "no-evidence",
        "unknown-field",
        "unknown-account",
    ],
)
def test_a_file_not_entirely_valid_is_refused(written: Path, old: str, new: str) -> None:
    assert old in VALID
    written.write_text(VALID.replace(old, new), encoding="utf-8")
    with pytest.raises(ConfigError, match=r"market_sessions\.yaml"):
        load_declared_sessions()


def test_a_week_without_any_session_is_refused(written: Path) -> None:
    empty = VALID
    for one in ('["00:05-23:55"]', '["00:10-24:00"]'):
        empty = empty.replace(one, "[]")
    written.write_text(empty, encoding="utf-8")
    with pytest.raises(ConfigError, match="non conforme"):
        load_declared_sessions()


def test_a_file_that_is_not_text_is_refused(written: Path) -> None:
    written.write_bytes(b"\xff\xfe")
    with pytest.raises(ConfigError, match="illisible"):
        load_declared_sessions()
