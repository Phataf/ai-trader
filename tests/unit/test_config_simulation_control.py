"""Configuration des faits de contrôle simulés : coûts, période d'intégrité, et déclaration de calendrier.

Deux fichiers. ``config/ops/simulation-control.yaml`` est versionné. La déclaration de calendrier est datée à la main,
pour une session : le dépôt n'en donne qu'un exemple, que la règle d'âge du contrôle refuse de toute façon.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from traderia.config.loading import ConfigError
from traderia.config.simulation_control import (
    DEFAULT_SIMULATION_CONTROL_PATH,
    load_declared_calendar,
    load_simulation_control,
)
from traderia.core.contracts.cycles import HoldingRules

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config" / "ops" / "simulation-calendar.example.yaml"

CONTROL = """\
account_ref: sim-fake
integrity_check_period_seconds: 600
calendar_coverage_margin_minutes: 240
costs:
  - symbol: EURUSD
    commission_per_lot: "3.50"
    spread_timeframe: M15
    spread_bars: 480
    spread_min_bars: 96
"""
CALENDAR = """\
declared_at: 2026-12-24T08:00:00Z
covered_from: 2026-12-24T00:00:00Z
covered_until: 2026-12-26T00:00:00Z
events: []
"""


def write(folder: Path, text: str) -> Path:
    path = folder / "file.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_versioned_file_names_a_simulated_account_and_writes_its_cost() -> None:
    config = load_simulation_control(ROOT / DEFAULT_SIMULATION_CONTROL_PATH)
    assert config.account_ref.startswith("sim-")
    assert [c.symbol for c in config.costs] == ["EURUSD"]


def test_the_values_are_read_as_written(tmp_path: Path) -> None:
    config = load_simulation_control(write(tmp_path, CONTROL))
    (cost,) = config.costs
    assert (config.account_ref, config.integrity_check_period_seconds) == ("sim-fake", 600)
    assert (cost.commission_per_lot, cost.spread_bars, cost.spread_min_bars) == (Decimal("3.50"), 480, 96)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('    commission_per_lot: "3.50"\n', ""),
        ('"3.50"', '"-0.01"'),
        ('"3.50"', "3.5"),
        ("sim-fake", "xm-fake"),
        ("spread_min_bars: 96", "spread_min_bars: 481"),
        ("spread_min_bars: 96", "spread_min_bars: 0"),
        ("calendar_coverage_margin_minutes: 240", "calendar_coverage_margin_minutes: 239"),
        ("integrity_check_period_seconds: 600", "integrity_check_period_seconds: 0"),
        ("account_ref: sim-fake\n", "account_ref: sim-fake\nother: 1\n"),
    ],
    ids=[
        "commission-absent",
        "commission-negative",
        "commission-as-a-float",
        "account-not-simulated",
        "more-bars-wanted-than-read",
        "no-minimum-of-bars",
        "margin-under-the-largest-window",
        "no-integrity-period",
        "unknown-key",
    ],
)
def test_a_missing_or_impossible_value_refuses_the_file(tmp_path: Path, old: str, new: str) -> None:
    """Un coût nul s'écrit ; il ne se suppose jamais. Un nombre à virgule n'est pas un montant exact."""
    assert old in CONTROL
    with pytest.raises(ConfigError):
        load_simulation_control(write(tmp_path, CONTROL.replace(old, new)))


def test_a_symbol_is_declared_once(tmp_path: Path) -> None:
    entry = CONTROL.split("costs:\n")[1]
    with pytest.raises(ConfigError, match="costs"):
        load_simulation_control(write(tmp_path, CONTROL + entry))


def test_the_margin_covers_the_largest_news_window_a_mandate_may_ask() -> None:
    """La marge minimale suit la borne du contrat : aucun mandat ne peut regarder au-delà de la période déclarée."""
    bounds = [m.le for m in HoldingRules.model_fields["news_blackout_minutes"].metadata if hasattr(m, "le")]
    assert bounds == [240]


def test_a_zero_commission_is_accepted_when_written(tmp_path: Path) -> None:
    config = load_simulation_control(write(tmp_path, CONTROL.replace('"3.50"', '"0"')))
    assert config.costs[0].commission_per_lot == Decimal(0)


def test_the_declared_calendar_keeps_the_date_of_the_file(tmp_path: Path) -> None:
    declared = load_declared_calendar(write(tmp_path, CALENDAR))
    assert declared.declared_at == datetime(2026, 12, 24, 8, tzinfo=UTC)
    assert declared.events == ()


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("events: []\n", ""),
        ("events: []", "events:"),
        ("events: []", "events: [{name: CPI}]"),
        ("declared_at: 2026-12-24T08:00:00Z\n", ""),
        ("covered_until: 2026-12-26T00:00:00Z", "covered_until: 2026-12-24T00:00:00Z"),
        ("covered_until: 2026-12-26T00:00:00Z", "covered_until: 2026-12-31T00:00:01Z"),
        ("2026-12-24T08:00:00Z", "2026-12-24T08:00:00"),
    ],
    ids=[
        "no-list",
        "empty-key",
        "an-event",
        "no-date",
        "empty-period",
        "more-than-a-week",
        "no-time-zone",
    ],
)
def test_an_incomplete_declaration_is_refused(tmp_path: Path, old: str, new: str) -> None:
    """« Aucun événement » se déclare. Un événement est refusé : ``CalendarEvent`` est figé avec la source
    ``MQL5_CALENDAR``, et l'ADR 0046 écarte toute fausse provenance."""
    assert old in CALENDAR
    with pytest.raises(ConfigError):
        load_declared_calendar(write(tmp_path, CALENDAR.replace(old, new)))


def test_the_example_is_well_formed() -> None:
    assert load_declared_calendar(EXAMPLE).events == ()
