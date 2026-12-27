"""Une admission repose sur des preuves recevables, et le reste (ADR 0036, amendement 1). Fonctions pures : aucune base.

Le parcours recevable est toujours vérifié à côté du cas refusé : un refus ne prouve rien si tout est refusé."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.contract.test_lab_contracts import REF, T0, TEST, merged, result_data, spec_data, strategy_data
from tests.unit.test_lab_gate2_record import REGION, VALUES
from traderia.core.contracts import ValidationStatus
from traderia.core.contracts.lab import ExperimentResult, ExperimentSpec, StrategySpec, StrategyStatusChange
from traderia.lab import library
from traderia.lab.registry import candidacy
from traderia.lab.registry.admission import (
    Evidence,
    RecordedResult,
    StatusEntry,
    decision_refusals,
    entry_block,
    invalidated_results,
)

DRAFT, CANDIDATE, ADMITTED = ValidationStatus.DRAFT, ValidationStatus.LAB_CANDIDATE, ValidationStatus.DEMO_ADMITTED
OFFENSIVE, SUSPENDED, RETIRED = (
    ValidationStatus.OFFENSIVE_QUALIFIED,
    ValidationStatus.SUSPENDED,
    ValidationStatus.RETIRED,
)
STRATEGY = StrategySpec.model_validate(strategy_data(version="1.0.0", parent_version=None))
JUSTIFIED: dict[str, Any] = {
    "execution_prudence": "VERIFIED",
    "execution_costs": "PARTIALLY_DECLARED",
    "server_day_measured": True,
    "data_quality_resolved": True,
}
GATE2: dict[str, Any] = {**JUSTIFIED, "gate2": VALUES}
MIXED: dict[str, Any] = {"data_origins": ("EXTERNAL_HISTORICAL", "SIMULATED")}
SCENARIOS = (
    {
        "scenario": "REALISTIC",
        "spread_multiplier": "1",
        "cost_markup": "0",
        "n_observations": 150,
        "metrics": {"net_pnl": "30.00000000"},
    },
    {
        "scenario": "SPREAD_STRESS",
        "spread_multiplier": "1.5",
        "cost_markup": "0",
        "n_observations": 150,
        "metrics": {"net_pnl": "10.50000000"},
    },
)


@dataclass
class World:
    """Registre fictif : une exploration qui tient la porte 2, une confirmation qui conclut, et le journal."""

    now: datetime = T0
    specs: dict[UUID, ExperimentSpec] = field(default_factory=dict)
    results: list[RecordedResult] = field(default_factory=list)
    journal: list[StatusEntry] = field(default_factory=list)
    explored: UUID = field(default_factory=uuid4)
    confirmed: UUID = field(default_factory=uuid4)

    def tick(self) -> datetime:
        self.now += timedelta(minutes=1)
        return self.now

    def experiment(self, purpose: str = "EXPLORATORY", **over: Any) -> UUID:
        correction = "HOLM" if purpose == "CONFIRMATORY" else "BENJAMINI_HOCHBERG"
        data: dict[str, Any] = {"purpose": purpose, "primary_test": merged(TEST, correction=correction)}
        origins = over.get("data_origins", ("EXTERNAL_HISTORICAL",))
        source = "sim-gbm-7" if "SIMULATED" in origins else REF["price_source"]
        data["datasets"] = (merged(REF, data_origin=origins[0], price_source=source),)
        spec = ExperimentSpec.model_validate(spec_data(**{**data, **over}))
        self.specs[spec.experiment_id] = spec
        return spec.experiment_id

    def result(
        self, experiment: UUID, metrics: Mapping[str, Any], *, exposed: Any = REGION, **over: Any
    ) -> ExperimentResult:
        data: dict[str, Any] = {
            "experiment_id": experiment,
            "decision": "INCONCLUSIVE",
            "n_observations": 150,
            "data_origins": ("EXTERNAL_HISTORICAL",),
            "cost_scenarios": SCENARIOS,
            "metrics": dict(metrics),
        }
        item = ExperimentResult.model_validate(result_data(**{**data, **over}))
        self.results.append(RecordedResult(item, self.tick(), tuple(exposed)))
        return item

    def decide(self, base: ExperimentResult, **over: Any) -> ExperimentResult:
        metrics = {**base.metrics, "decides_result_id": str(base.result_id)}
        return self.result(base.experiment_id, metrics, **{"decision": "SUPPORTED", "exposed": (), **over})

    def invalidate(self, item: ExperimentResult) -> ExperimentResult:
        return self.result(
            item.experiment_id, {}, status="INVALIDATED", supersedes_result_id=item.result_id, cost_scenarios=()
        )

    def move(self, target: ValidationStatus, *cited: UUID, by: str = "OWNER", reason: str = "motif") -> None:
        self.journal.append(StatusEntry(self.change(target, *cited, by=by, reason=reason), self.tick()))

    def change(
        self, target: ValidationStatus, *cited: UUID, by: str = "OWNER", reason: str = "motif"
    ) -> StrategyStatusChange:
        return StrategyStatusChange(
            change_id=uuid4(),
            strategy_id=STRATEGY.strategy_id,
            version=STRATEGY.version,
            from_status=self.journal[-1].change.to_status if self.journal else None,
            to_status=target,
            decided_at=self.now,
            decided_by=by,
            reason=reason,
            evidence_experiment_ids=cited,
            certificate_ref="a" * 64 if target is OFFENSIVE else None,
        )

    @property
    def evidence(self) -> Evidence:
        return Evidence(STRATEGY, self.specs, tuple(self.results))

    def refusals(self, *cited: UUID, target: ValidationStatus = ADMITTED, reason: str = "motif") -> list[str]:
        change = self.change(target, *(cited or (self.explored, self.confirmed)), reason=reason)
        return decision_refusals(change, self.journal, self.evidence, recorded_at=self.now)

    def block(self) -> tuple[str, ...]:
        return entry_block(self.journal, self.evidence)

    def admit(self) -> None:
        assert self.refusals() == []
        self.move(ADMITTED, self.explored, self.confirmed)
        assert self.block() == ()


def sound_world() -> World:
    it = World()
    it.explored = it.experiment()
    it.result(it.explored, GATE2)
    it.confirmed = it.experiment("CONFIRMATORY")
    it.decide(it.result(it.confirmed, JUSTIFIED))
    it.move(DRAFT, by="LAB_AGENT")
    it.move(CANDIDATE, it.confirmed, by="LAB_AGENT")
    return it


@pytest.fixture
def world() -> World:
    return sound_world()


def execution(world: World, experiment: UUID) -> ExperimentResult:
    return next(r.result for r in world.results if r.result.experiment_id == experiment)


def named(refusals: list[str] | tuple[str, ...], experiment: UUID, text: str) -> bool:
    return any(str(experiment) in refusal and text in refusal for refusal in refusals)


# --- § 1 : expériences citées -----------------------------------------------------------------------------------------


def test_the_complete_path_is_accepted(world: World) -> None:
    world.admit()


@pytest.mark.parametrize("target", [ADMITTED, OFFENSIVE])
def test_a_decision_that_cites_nothing_is_refused(world: World, target: ValidationStatus) -> None:
    world.admit()
    change = world.change(OFFENSIVE).model_copy(update={"to_status": target, "evidence_experiment_ids": ()})
    assert "aucune expérience citée" in decision_refusals(change, world.journal, world.evidence, recorded_at=world.now)


def test_an_unknown_experiment_is_refused(world: World) -> None:
    unknown = uuid4()
    assert named(world.refusals(world.explored, world.confirmed, unknown), unknown, "inconnue du registre")


BASIS = "DECLARED_NOT_MEASURED"
CASES: dict[str, tuple[dict[str, Any], list[tuple[dict[str, Any], dict[str, Any]]], str]] = {
    # spécification ; résultats (indicateurs, contenu) ; motif attendu
    "simulée, spécification": ({"data_origins": ("SIMULATED",)}, [(JUSTIFIED, {})], "données simulées"),
    "simulée, résultat seul": ({}, [(JUSTIFIED, MIXED)], "données simulées"),
    "coûts déclarés": ({}, [({**JUSTIFIED, "costs_basis": BASIS}, {})], "coûts déclarés"),
    "coûts déclarés, valeur nulle": ({}, [({**JUSTIFIED, "costs_basis": None}, {})], "coûts déclarés"),
    "coûts déclarés, exécution interrompue": (
        {},
        [(JUSTIFIED, {}), ({"costs_basis": BASIS}, {"status": "ABORTED"})],
        "coûts déclarés",
    ),
    "coûts non justifiés": ({}, [({**JUSTIFIED, "execution_prudence": "UNVERIFIED"}, {})], "non justifiés"),
    "sans résultat": ({}, [], "aucun résultat"),
    "résultat interrompu seul": ({}, [({}, {"status": "ABORTED"})], "aucun résultat"),
    "résultat invalidé seul": ({}, [(JUSTIFIED, {})], "aucun résultat"),
    "autre version": ({"strategy_version": "1.0.1"}, [(JUSTIFIED, {})], "autre stratégie"),
    "autre stratégie": ({"strategy_id": "autre"}, [(JUSTIFIED, {})], "autre stratégie"),
}


def broken(world: World, case: str) -> tuple[UUID, str]:
    """Une expérience en plus, dans un seul des cinq cas."""
    spec, results, shown = CASES[case]
    extra = world.experiment(**spec)
    for metrics, over in results:
        item = world.result(extra, metrics, **over)
        if invalid(case):
            world.invalidate(item)
    return extra, shown


@pytest.mark.parametrize("case", list(CASES))
@pytest.mark.parametrize("target", [ADMITTED, OFFENSIVE])
def test_one_refused_citation_is_enough(world: World, case: str, target: ValidationStatus) -> None:
    if target is OFFENSIVE:
        world.admit()
    extra, shown = broken(world, case)
    refusals = world.refusals(
        world.explored, world.confirmed, extra, target=target, reason=f"motif\nrésultats invalidés : {invalid(case)}"
    )
    assert len(refusals) == 1 and named(refusals, extra, shown), refusals


def invalid(case: str) -> int:
    return int(case == "résultat invalidé seul")


ODD = [None, "", "UNKNOWN", 1, True, ["VERIFIED"], {"a": 1}]


@pytest.mark.parametrize("name", sorted(JUSTIFIED))
@pytest.mark.parametrize("value", [..., *ODD])
def test_an_unjustified_cost_or_data_key_is_refused_never_an_error(world: World, name: str, value: Any) -> None:
    metrics = {**JUSTIFIED, name: value}
    if value is ...:
        del metrics[name]
    extra = world.experiment()
    world.result(extra, metrics)
    refusals = world.refusals(world.explored, world.confirmed, extra)
    if value is True and name in ("server_day_measured", "data_quality_resolved"):
        assert refusals == []
    else:
        assert refusals == [f"expérience {extra} : coûts ou données non justifiés"]


@pytest.mark.parametrize(
    ("prudence", "costs", "accepted"),
    [
        ("VERIFIED", "PARTIALLY_DECLARED", True),
        ("NOT_APPLICABLE", "MEASURED", True),
        ("VERIFIED", "MEASURED", False),
        ("NOT_APPLICABLE", "DECLARED", False),
        ("NOT_APPLICABLE", "PARTIALLY_DECLARED", False),
    ],
)
def test_only_the_two_justified_pairs_pass(world: World, prudence: str, costs: str, accepted: bool) -> None:
    extra = world.experiment()
    world.result(extra, {**JUSTIFIED, "execution_prudence": prudence, "execution_costs": costs})
    assert (world.refusals(world.explored, world.confirmed, extra) == []) is accepted


def test_an_interrupted_result_needs_no_justified_cost(world: World) -> None:
    world.result(world.explored, {}, status="ABORTED")
    assert world.refusals() == []


def test_a_futile_result_needs_justified_costs(world: World) -> None:
    extra = world.experiment()
    world.result(extra, JUSTIFIED)
    world.result(extra, {}, status="FUTILE")
    assert named(world.refusals(world.explored, world.confirmed, extra), extra, "non justifiés")


# --- § 2 : porte 2 ----------------------------------------------------------------------------------------------------


def test_an_admission_without_gate_two_is_refused(world: World) -> None:
    assert world.refusals(world.confirmed) == [f"expérience {world.confirmed} : porte 2 non satisfaite"]


def test_a_missed_criterion_is_named_without_an_amount(world: World) -> None:
    extra = world.experiment()
    world.result(extra, {**JUSTIFIED, "gate2": {**VALUES, "trading_days": 519}})
    assert f"expérience {extra} : porte 2 non satisfaite (profondeur)" in world.refusals(world.confirmed, extra)


@pytest.mark.parametrize("status", ["COMPLETED", "FUTILE"])
def test_a_second_run_that_fails_makes_the_gate_unmet(world: World, status: str) -> None:
    world.result(world.explored, JUSTIFIED, status=status)
    assert named(world.refusals(), world.explored, "porte 2 non satisfaite")


def test_a_second_run_that_meets_the_gate_is_accepted(world: World) -> None:
    world.result(world.explored, GATE2)
    assert world.refusals() == []


def test_a_statistical_decision_is_no_second_run(world: World) -> None:
    """La porte 2 n'a aucun test de significativité : ``NOT_SUPPORTED`` ne la rend pas insatisfaite."""
    world.decide(execution(world, world.explored), decision="NOT_SUPPORTED")
    assert world.refusals() == []


def test_a_decision_alone_never_meets_the_gate(world: World) -> None:
    """Elle recopie la mesure, mais n'est pas une exécution."""
    extra = world.experiment()
    base = world.result(extra, {}, status="ABORTED")
    world.result(extra, {**GATE2, "decides_result_id": str(base.result_id)})
    assert named(world.refusals(world.confirmed, extra), extra, "porte 2 non satisfaite")


def test_another_period_read_by_the_run_is_refused(world: World) -> None:
    extra = world.experiment()
    world.result(extra, GATE2, exposed=())
    assert named(world.refusals(world.confirmed, extra), extra, "porte 2 non satisfaite")


# --- § 2 : résultats invalidés avant l'admission ----------------------------------------------------------------------


@pytest.fixture
def discarded(world: World) -> World:
    world.invalidate(world.result(world.explored, JUSTIFIED))
    return world


def test_invalidated_results_are_counted_with_their_reason(discarded: World) -> None:
    (found,) = invalidated_results(discarded.evidence, [discarded.explored, discarded.confirmed])
    assert found.experiment_id == discarded.explored
    assert found.reason == discarded.results[-1].result.analysis


@pytest.mark.parametrize(
    ("reason", "accepted"),
    [
        ("motif", False),
        ("motif\nrésultats invalidés : 0", False),
        ("motif\nrésultats invalidés : 2", False),
        ("motif\nrésultats invalidés : 10", False),
        ("motif, résultats invalidés : 1", False),  # une ligne à part, pas une mention
        ("résultats invalidés : 1\nrésultats invalidés : 2", False),
        ("résultats invalidés : 1", True),
        ("motif\nrésultats invalidés : 1\nsuite", True),
    ],
)
def test_the_signed_reason_states_the_exact_count(discarded: World, reason: str, accepted: bool) -> None:
    refusals = discarded.refusals(reason=reason)
    assert refusals == ([] if accepted else ["le motif signé doit porter la ligne « résultats invalidés : 1 »"])


def test_the_count_covers_the_candidacy_too(world: World) -> None:
    world.invalidate(world.result(world.confirmed, JUSTIFIED))
    other = world.experiment()
    world.result(other, GATE2)
    assert world.refusals(other) == ["le motif signé doit porter la ligne « résultats invalidés : 1 »"]
    assert world.refusals(other, reason="résultats invalidés : 1") == []


def test_without_invalidation_the_line_is_optional_but_never_false(world: World) -> None:
    assert world.refusals(reason="résultats invalidés : 0") == []
    assert world.refusals(reason="résultats invalidés : 3") != []


def test_one_result_invalidated_twice_counts_once(discarded: World) -> None:
    discarded.invalidate(discarded.results[-2].result)
    assert discarded.refusals(reason="résultats invalidés : 1") == []


# --- § 3 : candidature ------------------------------------------------------------------------------------------------


def test_the_candidate_rules_are_the_ones_of_the_library() -> None:
    assert library.candidate_refusals is candidacy.candidate_refusals


@pytest.mark.parametrize("through", [(), (SUSPENDED,)])
def test_a_direct_path_from_draft_is_refused(world: World, through: tuple[ValidationStatus, ...]) -> None:
    world.journal = world.journal[:1]
    for status in through:
        world.move(status)
    assert world.refusals() == ["aucune candidature au journal de cette version"]


@pytest.mark.parametrize("through", [(DRAFT,), (DRAFT, SUSPENDED), (SUSPENDED, DRAFT)])
def test_a_withdrawn_candidacy_no_longer_counts(world: World, through: tuple[ValidationStatus, ...]) -> None:
    for status in through:
        world.move(status)
    assert world.refusals() == ["candidature retirée : une nouvelle candidature est nécessaire"]
    if through[-1] is DRAFT:
        world.move(CANDIDATE, world.confirmed)
        assert world.refusals() == []


def test_the_last_candidacy_is_judged_again(world: World) -> None:
    """Une candidature écrite sans passer par la bibliothèque, ou dont la preuve est tombée."""
    world.move(DRAFT)
    world.move(CANDIDATE, world.explored)
    refusals = world.refusals()
    assert refusals and all(refusal.startswith("candidature : ") for refusal in refusals)
    assert any("confirmation" in refusal for refusal in refusals)


def test_a_candidacy_whose_evidence_fell_is_refused(world: World) -> None:
    world.invalidate(world.results[-1].result)
    refusals = world.refusals(world.explored, reason="résultats invalidés : 1")
    assert refusals and all(refusal.startswith("candidature : ") for refusal in refusals)


def test_a_return_after_a_suspension_follows_the_same_rules(world: World) -> None:
    world.admit()
    world.move(SUSPENDED)
    assert world.refusals() == []
    assert named(world.refusals(world.confirmed), world.confirmed, "porte 2 non satisfaite")
    world.invalidate(world.results[-1].result)
    assert world.refusals(reason="résultats invalidés : 1") != []


@pytest.mark.parametrize("target", [SUSPENDED, RETIRED, DRAFT, CANDIDATE])
def test_every_other_decision_is_left_alone(world: World, target: ValidationStatus) -> None:
    """Suspendre et retirer restent possibles avec des preuves refusées."""
    world.admit()
    world.invalidate(execution(world, world.explored))
    extra, _ = broken(world, "simulée, spécification")
    cited = (extra,) if target is CANDIDATE else ()
    change = world.change(target, *cited)
    assert decision_refusals(change, world.journal, world.evidence, recorded_at=world.now) == []


# --- résultats de décision dont la base manque ------------------------------------------------------------------------


@pytest.mark.parametrize("base", ["introuvable", "elle-même", "autre décision", None, 3, ["x"]])
def test_a_decision_without_a_sound_base_counts_only_to_refuse(world: World, base: Any) -> None:
    extra = world.experiment("CONFIRMATORY")
    sound = world.decide(world.result(extra, GATE2))
    identifier = uuid4()
    target = {
        "introuvable": str(uuid4()),
        "elle-même": str(identifier),
        "autre décision": str(sound.result_id),
    }.get(base if isinstance(base, str) else "", base)
    assert world.refusals(world.confirmed, extra) == []
    fallen = {**JUSTIFIED, "execution_prudence": "UNVERIFIED", "decides_result_id": target}
    world.result(extra, fallen, result_id=identifier, exposed=())
    assert world.refusals(world.confirmed, extra) == [f"expérience {extra} : coûts ou données non justifiés"]

    alone = world.experiment("CONFIRMATORY")
    world.result(alone, {**JUSTIFIED, "decides_result_id": target}, result_id=uuid4(), decision="SUPPORTED", exposed=())
    assert named(world.refusals(world.explored, alone), alone, "aucun résultat")
    world.move(DRAFT)
    world.move(CANDIDATE, alone)
    assert any(refusal.startswith("candidature : ") for refusal in world.refusals())


def test_a_decision_on_another_decision_never_stands(world: World) -> None:
    """La première tombe avec l'exécution qu'elle juge ; la seconde, qui la cite, ne la remplace pas."""
    extra = world.experiment("CONFIRMATORY")
    run = world.result(extra, GATE2)
    first = world.decide(run)
    world.decide(first)
    assert world.refusals(world.confirmed, extra) == []
    world.invalidate(run)
    refusals = world.refusals(world.explored, world.confirmed, extra, reason="résultats invalidés : 1")
    assert named(refusals, extra, "aucun résultat")


def test_a_decision_whose_base_is_invalidated_no_longer_stands(world: World) -> None:
    world.invalidate(execution(world, world.confirmed))
    refusals = world.refusals(world.explored, reason="résultats invalidés : 1")
    assert refusals and all(refusal.startswith("candidature : ") for refusal in refusals)


# --- § 4 : après l'admission ------------------------------------------------------------------------------------------


def test_no_block_without_an_admission_in_force(world: World) -> None:
    broken(world, "simulée, spécification")
    assert world.block() == ()
    world.admit()
    world.invalidate(execution(world, world.explored))
    assert world.block() != ()
    world.move(SUSPENDED)
    assert world.block() == ()
    assert entry_block([], world.evidence) == ()


@pytest.mark.parametrize("proof", ["explored", "confirmed"])
def test_an_invalidated_proof_blocks_the_entries(world: World, proof: str) -> None:
    world.admit()
    fallen = execution(world, getattr(world, proof))
    world.invalidate(fallen)
    assert named(world.block(), fallen.experiment_id, f"résultat {fallen.result_id} invalidé depuis l'admission")


def test_a_result_recorded_at_the_very_instant_of_the_admission_counts_as_later(world: World) -> None:
    """À instant égal, l'ordre des deux écritures est inconnu : le blocage l'emporte."""
    fallen = execution(world, world.explored)
    world.move(ADMITTED, world.explored, world.confirmed, reason="résultats invalidés : 1")
    late = world.invalidate(fallen)
    world.results[-1] = RecordedResult(late, world.journal[-1].recorded_at)
    assert named(world.block(), fallen.experiment_id, f"résultat {fallen.result_id} invalidé depuis l'admission")


def test_an_invalidated_candidacy_proof_blocks_even_if_the_admission_does_not_cite_it(world: World) -> None:
    assert world.refusals(world.explored) == []
    world.move(ADMITTED, world.explored)
    world.invalidate(world.results[-1].result)
    assert named(world.block(), world.confirmed, "invalidé depuis l'admission")


LATER: list[tuple[dict[str, Any], dict[str, Any], str]] = [
    ({**GATE2, "costs_basis": "DECLARED_NOT_MEASURED"}, {}, "coûts déclarés"),
    ({"costs_basis": None}, {"status": "ABORTED"}, "coûts déclarés"),
    (GATE2, {"data_origins": ("EXTERNAL_HISTORICAL", "SIMULATED")}, "données simulées"),
    ({**GATE2, "server_day_measured": False}, {}, "coûts ou données non justifiés"),
    (JUSTIFIED, {}, "porte 2 non satisfaite"),
]


@pytest.mark.parametrize(("metrics", "over", "shown"), LATER)
def test_a_later_result_that_would_be_refused_blocks_for_good(
    world: World, metrics: dict[str, Any], over: dict[str, Any], shown: str
) -> None:
    """Le laboratoire ne rouvre pas les entrées en invalidant le résultat gênant."""
    world.admit()
    late = world.result(world.explored, metrics, **over)
    assert named(world.block(), world.explored, f"résultat {late.result_id} : {shown}")
    world.invalidate(late)
    assert named(world.block(), world.explored, f"résultat {late.result_id} : {shown}")


def test_a_later_sound_result_blocks_nothing(world: World) -> None:
    world.admit()
    world.result(world.explored, GATE2)
    world.result(world.confirmed, JUSTIFIED)  # la porte 2 ne reposait pas sur cette expérience
    world.result(world.experiment(), {"costs_basis": "DECLARED_NOT_MEASURED"})  # une expérience que rien ne cite
    assert world.block() == ()


def test_only_a_new_signed_admission_lifts_the_block(world: World) -> None:
    world.admit()
    late = world.result(world.explored, JUSTIFIED)
    world.invalidate(late)
    assert world.block() != ()
    world.move(SUSPENDED)
    reason = "résultats invalidés : 1"
    assert world.refusals(reason=reason) == []
    world.move(ADMITTED, world.explored, world.confirmed, reason=reason)
    assert world.block() == ()


def test_a_lost_candidacy_needs_a_new_one_first(world: World) -> None:
    world.admit()
    world.invalidate(world.results[-1].result)
    world.move(SUSPENDED)
    assert any(r.startswith("candidature : ") for r in world.refusals(reason="résultats invalidés : 1"))
    fresh = world.experiment("CONFIRMATORY")
    world.decide(world.result(fresh, JUSTIFIED))
    world.move(CANDIDATE, fresh)
    assert world.refusals(world.explored, fresh) == []


def test_an_offensive_qualification_needs_an_admission_that_still_holds(world: World) -> None:
    world.admit()
    assert world.refusals(target=OFFENSIVE) == []
    world.invalidate(world.results[-1].result)
    refusals = world.refusals(world.explored, target=OFFENSIVE)
    assert refusals and all(r.startswith("admission en vigueur bloquée : ") for r in refusals)


def test_the_proofs_of_the_qualification_count_too(world: World) -> None:
    world.admit()
    extra = world.experiment()
    item = world.result(extra, JUSTIFIED)
    assert world.refusals(extra, target=OFFENSIVE) == []
    world.move(OFFENSIVE, extra)
    assert world.block() == ()
    world.invalidate(item)
    assert named(world.block(), extra, "invalidé depuis l'admission")


def test_an_admission_written_around_the_rules_is_blocked(world: World) -> None:
    """Une écriture directe, avec une signature valable mais des preuves refusées."""
    extra, shown = broken(world, "coûts déclarés")
    world.move(ADMITTED, world.explored, extra)
    assert named(world.block(), extra, shown)


def test_the_reasons_hold_no_amount(world: World) -> None:
    world.admit()
    world.result(world.explored, {**GATE2, "gate2": {**VALUES, "net_realistic": "-987654.321"}})
    text = " ".join(world.block())
    assert text and "987654" not in text and "30.0" not in text
