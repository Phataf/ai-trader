"""Les entrées suivent les mêmes réglages du risque que les fermetures du mandat.

L'heure limite du vendredi se règle. Avancée, elle doit fermer les positions **et** refuser les entrées : sinon, le
service fermerait une position, puis en ouvrirait une autre la minute d'après. Le juge recevait toujours les réglages
par défaut ; il reçoit maintenant ceux des fermetures.

Les moteurs, le juge et la boucle simulée sont les vrais ; la base et le marché sont en mémoire. Résultat ``SIMULATED``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.control_service_support import (
    GOLD,
    PLENTY,
    SILVER,
    A,
    B,
    World,
    accounts_of,
    entry_intent,
    keeper_of,
    measures,
)
from tests.simulated_service_support import PASS, Bench
from tests.simulation_support import SESSION
from tests.unit.test_compliance_rules import POLICY, FakeBudget
from traderia.control.compliance.instruments import DeclaredInstruments
from traderia.control.risk import rules
from traderia.control.risk.assemble import IntegrityReading
from traderia.control.risk.rules import RiskSettings
from traderia.control_service.judge import EntryJudge, JudgeSettings
from traderia.control_service.outcomes import Judged
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.runtime import simulated_service

pytestmark = pytest.mark.unit

FRIDAY = datetime(2026, 12, 11, tzinfo=UTC)
TWO = FRIDAY + timedelta(hours=14)
SIX = FRIDAY + timedelta(hours=18)  # l'heure par défaut
SECOND = timedelta(seconds=1)
EARLY = RiskSettings(friday_cutoff_utc_minute=14 * 60)
FILLED = CommandStatus.FILLED
SIMULATION = EnvironmentKind.SIMULATION


# --- le juge ----------------------------------------------------------------------------------------------------------


def judge_with(world: World, risk: RiskSettings | None) -> EntryJudge:
    return EntryJudge(
        accounts=accounts_of((A, B)),
        broker=world,
        control=world,
        statuses=world,
        horizons=world,
        owner_keys={},
        register=keeper_of(world),
        budget=FakeBudget(PLENTY),
        clock=world.clock,
        settings=JudgeSettings(environment=SIMULATION, policy=POLICY, risk=risk),
        instruments=DeclaredInstruments({ref: {GOLD: "metal:XAU/USD", SILVER: "metal:XAG/USD"} for ref in (A, B)}),
    )


def refused_rules(at: datetime, risk: RiskSettings | None, **over: Any) -> set[str]:
    """Les règles du risque qui refusent la même intention, jugée à cette heure avec ces réglages."""
    fresh = {name: measures(name, measured_at=at - timedelta(hours=1)) for name in (GOLD, SILVER)}
    world = World(clock=FixedClock(at), over={"measures": fresh, **over})
    result = judge_with(world, risk).judge(entry_intent(world))
    assert isinstance(result, Judged), result
    return {check.rule_id for check in result.risk.checks if not check.passed}


@pytest.mark.parametrize(
    ("at", "risk", "refuses"),
    [
        (TWO - SECOND, EARLY, False),
        (TWO, EARLY, True),
        (TWO, None, False),
        (SIX - SECOND, None, False),
        (SIX, None, True),
    ],
    ids=["reglee-avant", "reglee-a-l-heure", "par-defaut-a-14h", "par-defaut-avant", "par-defaut-a-l-heure"],
)
def test_the_judge_follows_the_hour_it_is_given(at: datetime, risk: RiskSettings | None, refuses: bool) -> None:
    assert (rules.RULE_WEEKEND in refused_rules(at, risk)) is refuses


@pytest.mark.parametrize(("risk", "refuses"), [(None, False), (RiskSettings(integrity_max_age_hours=1), True)])
def test_the_other_settings_reach_the_judge_too(risk: RiskSettings | None, refuses: bool) -> None:
    """Pas seulement le vendredi : ici, l'âge permis au contrôle d'intégrité, vieux de deux heures."""
    old = IntegrityReading(allows_new_risk=True, checked_at=TWO - timedelta(hours=2))
    assert (rules.RULE_INTEGRITY in refused_rules(TWO, risk, integrity=old)) is refuses


def test_the_judge_says_which_settings_it_uses() -> None:
    world = World()
    assert judge_with(world, EARLY).risk_settings is EARLY
    assert judge_with(world, None).risk_settings == RiskSettings()


def test_outside_the_simulation_settings_left_out_refuse_the_construction() -> None:
    others = [one for one in EnvironmentKind if one is not SIMULATION]
    assert others
    for environment in others:
        with pytest.raises(ValueError, match="réglages du risque non donnés"):
            JudgeSettings(environment=environment, policy=POLICY)
        assert JudgeSettings(environment=environment, policy=POLICY, risk=EARLY).risk_settings is EARLY


# --- la boucle entière ------------------------------------------------------------------------------------------------


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bench:
    return Bench(monkeypatch, tmp_path)


def on_friday(bench: Bench, at: datetime) -> None:
    """Le poste, son mandat et un calendrier du jour, à cette heure du vendredi."""
    bench.clock.advance((at - bench.clock.now()).total_seconds())
    day = timedelta(days=1)
    bench.settings.calendar_path.write_text(
        f"declared_at: {(at - timedelta(hours=1)).isoformat()}\n"
        f"covered_from: {(at - day).isoformat()}\ncovered_until: {(at + day).isoformat()}\nevents: []\n",
        encoding="utf-8",
    )
    bench.sign(SESSION)


def test_from_the_set_hour_the_loop_closes_the_position_and_takes_no_other(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(simulated_service, "_RISK", EARLY)
    on_friday(bench, TWO - timedelta(seconds=40))
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.publish(SESSION)
    bench.run(running, 2)
    assert bench.statuses(SESSION) == [("order", FILLED)]
    while bench.clock.now() + timedelta(seconds=PASS) < TWO:
        bench.run(running, 1)
    assert len(running.account.broker.positions()) == 1  # deux secondes trop tôt, rien ne se ferme

    bench.run(running, 10)
    assert running.account.broker.positions() == ()
    assert bench.statuses(SESSION) == [("order", FILLED), ("management", FILLED)]

    bench.publish(SESSION)
    with capture_logs() as logs:
        bench.run(running, 5)
    assert [line["risk_status"] for line in logs if line["event"] == "entry_judged"] == ["REJECTED"]
    assert bench.statuses(SESSION) == [("order", FILLED), ("management", FILLED)]
    assert running.account.broker.send_count == 2 and running.account.broker.positions() == ()
    running.close()


@pytest.mark.parametrize("early", [True, False], ids=["heure-reglee", "heure-par-defaut"])
def test_the_same_intent_enters_only_before_the_hour_of_the_closes(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, early: bool
) -> None:
    """Le témoin de l'essai précédent : à la même minute, l'heure par défaut laisse entrer et ne ferme rien."""
    if early:
        monkeypatch.setattr(simulated_service, "_RISK", EARLY)
    on_friday(bench, TWO + timedelta(minutes=1))
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.publish(SESSION)
    bench.run(running, 5)
    assert bench.statuses(SESSION) == ([] if early else [("order", FILLED)])
    assert len(running.account.broker.positions()) == (0 if early else 1)
    running.close()
