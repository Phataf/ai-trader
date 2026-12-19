"""Refus daté d'une minute de passage des swaps avant 14 h UTC avec le jour par défaut (``docs/lab/backtest.md``, § 7).

À ces heures, le moteur 1.0.0 lit le mauvais jour de la semaine : la nuit triple tombe un jour trop tôt. La règle vise
les expériences préenregistrées depuis son adoption ; une expérience plus ancienne tourne et se rejoue sans changement.
Données SIMULATED ; aucune heure n'est celle de XM."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest

from tests.lab_backtest_support import CLOCK_START, fx_parameters
from tests.unit import test_lab_backtest_runner as backtest
from tests.unit import test_lab_backtest_walkforward as walk_forward
from traderia.core.ports import FixedClock
from traderia.lab.backtest import (
    EARLIEST_DEFAULT_ROLLOVER_MINUTE,
    ROLLOVER_RULE_ADOPTED_AT,
    InstrumentParameters,
    InstrumentParametersError,
    check_rollover_minutes,
    cost_assumptions_text,
    declared,
)
from traderia.lab.data import DatasetCatalog
from traderia.lab.registry import UTC_MIDNIGHT, DayStart, ServerDay
from traderia.lab.registry.reproducibility import replay_check

ADOPTED = datetime(2026, 12, 14, tzinfo=UTC)
JUST_BEFORE = ADOPTED - timedelta(microseconds=1)
MUCH_LATER = ADOPTED + timedelta(days=400)


def at_minute(minute: int, source: str = "sim-test", **changes: Any) -> InstrumentParameters:
    return fx_parameters(source, rollover_utc_minute=declared(minute, "heure fictive de test"), **changes)


class NoReading:
    """Catalogue qui échoue au moindre accès : la demande est refusée avant toute lecture."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"catalogue lu ({name}) avant le refus")


def test_the_rule_is_dated_in_the_code() -> None:
    assert (ROLLOVER_RULE_ADOPTED_AT, EARLIEST_DEFAULT_ROLLOVER_MINUTE) == (ADOPTED, 840)


@pytest.mark.parametrize("minute", [0, 1, 120, 839])
def test_a_minute_before_14_utc_is_refused_on_the_default_day(minute: int) -> None:
    with pytest.raises(InstrumentParametersError, match=rf"SIMFX.* à {minute}\b") as refusal:
        check_rollover_minutes([at_minute(minute)], UTC_MIDNIGHT, ADOPTED)
    assert "14 h UTC" in str(refusal.value)


@pytest.mark.parametrize("minute", [840, 841, 1260, 1320, 1439])
def test_a_minute_from_14_utc_is_accepted_on_the_default_day(minute: int) -> None:
    check_rollover_minutes([at_minute(minute)], UTC_MIDNIGHT, ADOPTED)


def test_the_rule_starts_exactly_at_its_adoption() -> None:
    check_rollover_minutes([at_minute(0)], UTC_MIDNIGHT, JUST_BEFORE)
    for registered_at in (ADOPTED, MUCH_LATER):
        with pytest.raises(InstrumentParametersError):
            check_rollover_minutes([at_minute(0)], UTC_MIDNIGHT, registered_at)


def test_one_early_instrument_is_enough_and_each_one_is_named() -> None:
    late, early, earlier = at_minute(1320, symbol="AAA"), at_minute(60, symbol="BBB"), at_minute(0, symbol="CCC")
    with pytest.raises(InstrumentParametersError) as refusal:
        check_rollover_minutes(iter([late, early, earlier]), UTC_MIDNIGHT, ADOPTED)
    assert "BBB" in str(refusal.value) and "CCC" in str(refusal.value) and "AAA" not in str(refusal.value)


def test_another_server_day_is_not_affected() -> None:
    other = ServerDay(
        server_day_id="test-day",
        version="1.0.0",
        price_source="sim-test",
        starts=(DayStart(since=datetime(2020, 1, 1, tzinfo=UTC), utc_minute=120),),
        basis="DECLARED_ASSUMPTION",
        reference="jour fictif des tests",
    )
    check_rollover_minutes([at_minute(120)], other, ADOPTED)


def test_writing_the_cost_assumptions_never_refuses_a_minute() -> None:
    """Le moteur relit ce texte à chaque rejeu : un refus ici frapperait les anciennes expériences."""
    assert cost_assumptions_text([at_minute(0)]).startswith("lab-instruments ")


@pytest.mark.parametrize(("minute", "accepted"), [(839, False), (840, True)])
def test_the_engine_applies_the_rule_before_any_effect(tmp_path: Path, minute: int, accepted: bool) -> None:
    lab = backtest.Lab(tmp_path)
    lab.instrument = at_minute(minute, lab.descriptor.price_source)
    request = lab.request(lab.spec(registered_at=ADOPTED))
    if accepted:
        lab.clock = FixedClock(ADOPTED)
        assert lab.run(request).result.status == "COMPLETED"
        return
    lab.catalog = cast(DatasetCatalog, NoReading())
    for now in (CLOCK_START, ADOPTED, MUCH_LATER):  # l'horloge de l'exécution ne décide de rien
        lab.clock = FixedClock(now)
        with pytest.raises(InstrumentParametersError, match="14 h UTC"):
            lab.run(request)
    assert (lab.recorder.calls, lab.recorder.runs, lab.recorder.exposures, lab.recorder.results) == ([], [], [], [])


def test_an_experiment_registered_before_the_rule_still_runs_and_replays(tmp_path: Path) -> None:
    lab = backtest.Lab(tmp_path)
    lab.instrument = at_minute(0, lab.descriptor.price_source)
    request = lab.request(lab.spec(registered_at=JUST_BEFORE))
    lab.clock = FixedClock(ADOPTED)
    first = lab.run(request).result
    lab.clock = FixedClock(MUCH_LATER)
    second = lab.run(request).result
    check = replay_check(first, second, check_id=first.result_id, checked_at=MUCH_LATER)
    assert check.matched, check.differences


def test_a_walk_forward_applies_the_rule_before_any_effect(tmp_path: Path) -> None:
    lab = walk_forward.Lab(tmp_path)
    lab.instrument = at_minute(839, lab.descriptor.price_source)
    request = lab.request(lab.spec(registered_at=ADOPTED))
    lab.clock = FixedClock(ADOPTED)
    lab.catalog = cast(DatasetCatalog, NoReading())
    with pytest.raises(InstrumentParametersError, match="14 h UTC"):
        lab.run(request)
    assert (lab.recorder.calls, lab.recorder.runs, lab.recorder.exposures, lab.recorder.results) == ([], [], [], [])
