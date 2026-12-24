"""Version ``1.3.0`` du moteur : objectif exécuté un pas au-delà de son prix (``docs/lab/backtest.md``).

La date d'enregistrement de l'expérience choisit la règle, jamais l'appelant : personne ne peut prendre la plus
favorable. Une expérience plus ancienne tourne et se rejoue sans changement. Données SIMULATED."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from tests.lab_backtest_support import CLOCK_START
from tests.unit import test_lab_backtest_runner as backtest
from tests.unit import test_lab_backtest_walkforward as walk_forward
from tests.unit import test_lab_server_day_rules as days
from tests.unit.test_lab_server_day_rules import relabel
from traderia.core.ports import FixedClock
from traderia.lab.backtest import (
    TARGET_RULE_ADOPTED_AT,
    BacktestRequest,
    cost_assumptions_text,
    target_rule_for,
)
from traderia.lab.backtest.engine import BacktestEngine
from traderia.lab.registry import UTC_MIDNIGHT, ServerDayError, result_server_day
from traderia.lab.registry.reproducibility import replay_check

ADOPTED = datetime(2026, 12, 15, tzinfo=UTC)
JUST_BEFORE = ADOPTED - timedelta(microseconds=1)
MUCH_LATER = ADOPTED + timedelta(days=400)


def test_the_registration_date_decides_the_rule() -> None:
    assert TARGET_RULE_ADOPTED_AT == ADOPTED
    assert [target_rule_for(d) for d in (CLOCK_START, JUST_BEFORE)] == ["TOUCH"] * 2
    assert [target_rule_for(d) for d in (ADOPTED, MUCH_LATER)] == ["ONE_TICK_THROUGH"] * 2


def test_a_caller_cannot_choose_the_rule() -> None:
    assert not [f.name for f in dataclasses.fields(BacktestRequest) if "rule" in f.name or "target" in f.name]


@pytest.fixture
def rules(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Règles réellement données au moteur."""
    seen: list[str] = []
    original = BacktestEngine.__init__

    def spy(self: BacktestEngine, *args: Any, **options: Any) -> None:
        seen.append(options["target_rule"])
        original(self, *args, **options)

    monkeypatch.setattr(BacktestEngine, "__init__", spy)
    return seen


@pytest.mark.parametrize(
    ("registered_at", "rule", "version"), [(JUST_BEFORE, "TOUCH", "1.0.0"), (ADOPTED, "ONE_TICK_THROUGH", "1.3.0")]
)
def test_a_backtest_applies_and_writes_its_rule(
    tmp_path: Path, rules: list[str], registered_at: datetime, rule: str, version: str
) -> None:
    lab = backtest.Lab(tmp_path)
    request = lab.request(lab.spec(registered_at=registered_at))
    results = []
    for now in (ADOPTED, MUCH_LATER):  # l'horloge de l'exécution ne décide de rien
        lab.clock = FixedClock(now)
        results.append(lab.run(request).result)
    assert set(rules) == {rule}
    first, second = results
    assert first.metrics["engine_version"] == version
    tick_rules = {"H-XM-LIMIT-TICK", "H-XM-TARGET-TICK"}
    hypotheses = first.metrics["hypotheses"]
    assert isinstance(hypotheses, list) and (tick_rules <= set(hypotheses)) == (version == "1.3.0")
    assert result_server_day(first) == "utc-midnight"
    check = replay_check(first, second, check_id=uuid4(), checked_at=MUCH_LATER)
    assert check.matched, check.differences


def test_a_walk_forward_applies_and_writes_its_rule(tmp_path: Path, rules: list[str]) -> None:
    """Chaque moteur du walk-forward, témoins compris, reçoit la règle de la date d'enregistrement."""
    lab = walk_forward.Lab(tmp_path)
    lab.clock = FixedClock(ADOPTED)
    old = lab.run(lab.request(spec=lab.spec(registered_at=JUST_BEFORE))).result
    assert set(rules) == {"TOUCH"} and "engine_version" not in old.metrics  # seule sa configuration la porte
    rules.clear()
    new = lab.run(lab.request(spec=lab.spec(registered_at=ADOPTED))).result
    assert set(rules) == {"ONE_TICK_THROUGH"} and new.metrics["engine_version"] == "1.3.0"


def test_the_new_version_keeps_the_server_day(tmp_path: Path) -> None:
    """``1.3.0`` vaut pour tout jour du serveur ; ``server_day`` dit lequel."""
    lab = days.Lab(tmp_path)
    lab.clock = FixedClock(ADOPTED)
    day = lab.day()
    for wanted, label in ((day, day.label), (UTC_MIDNIGHT, "utc-midnight")):
        registered = cost_assumptions_text([lab.instrument], wanted)
        spec = lab.spec(cost_assumptions=registered, registered_at=ADOPTED)
        result = lab.run(lab.daily(wanted, spec=spec)).result
        assert (result.metrics["engine_version"], result_server_day(result)) == ("1.3.0", label)
    for broken in ("test-day", {}, {"server_day_id": "utc-midnight", "version": "1.0.0", "sha256": "b" * 64}):
        with pytest.raises(ServerDayError):
            result_server_day(relabel(result, server_day=broken))


def test_an_aborted_run_says_which_rules_it_had(tmp_path: Path) -> None:
    lab = backtest.Lab(tmp_path)
    lab.clock = FixedClock(ADOPTED)
    with pytest.raises(ZeroDivisionError):
        lab.run(lab.request(lab.spec(registered_at=ADOPTED), factory=backtest.Exploding))
    ((result, _),) = lab.recorder.results
    assert (result.status, result.metrics["engine_version"]) == ("ABORTED", "1.3.0")
