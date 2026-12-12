"""Variantes sous budget (jalon 2.5, incrément 3) : domaine borné, ordre fixé, préenregistrement avant toute lecture,
24 variantes au plus par famille, aucune n'échappe au compte. Données fictives SIMULATED, aucun avantage affirmé."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import yaml

from tests.lab_backtest_support import backtest_spec, fx_parameters, simulated_dataset
from tests.unit.test_lab_backtest_runner import Lab
from tests.unit.test_lab_library import NOW, MemoryRegistry
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import ExperimentSpec, ParameterBound, StrategySpec, StrategyStatusChange
from traderia.core.ports import FixedClock
from traderia.lab.data import DatasetCatalog
from traderia.lab.library import (
    LibraryRefusedError,
    StrategyLibrary,
    VariantBudgetError,
    VariantGenerator,
    VariantRegistry,
    exploration_order,
    library_factory,
    load_variant_budgets,
    plan_variants,
)
from traderia.lab.library.budget import DEFAULT_PATH, PINNED_SHA256
from traderia.lab.library.variants import bound_values
from traderia.lab.registry import DataExposure, InstrumentRef, spec_digest
from traderia.lab.registry.canonical import unsigned_canonical_json
from traderia.strategies import MEAN_REVERSION, TREND_BREAKOUT, StrategyDefinition

SEED = load_variant_budgets().versions["1"].budget.order_seed


class Registry(MemoryRegistry):
    def __init__(self) -> None:
        super().__init__()
        self.read: list[DataExposure] = []
        self.fail_after: int | None = None

    def register_strategy(self, spec: StrategySpec, birth: StrategyStatusChange) -> None:
        """Relue par sa forme enregistrée, comme depuis la base."""
        super().register_strategy(StrategySpec.model_validate_json(unsigned_canonical_json(spec)), birth)

    def register_experiment(self, spec: ExperimentSpec) -> ExperimentSpec:
        if self.fail_after is not None and len(self.specs) >= self.fail_after:
            raise ConnectionError("coupure simulée")
        self.specs[spec.experiment_id] = ExperimentSpec.model_validate_json(unsigned_canonical_json(spec))
        return spec

    def exposures(self) -> list[DataExposure]:
        return list(self.read)


class World:
    def __init__(self, root: Path, definition: StrategyDefinition = TREND_BREAKOUT) -> None:
        self.registry = Registry()
        clock = FixedClock(NOW)
        self.library = StrategyLibrary(self.registry, clock, {}, load_variant_budgets())
        typed: VariantRegistry = self.registry
        self.generator = VariantGenerator(self.library, typed, clock)
        self.base = definition.specification(version="1.0.0", created_at=NOW)
        self.library.register(self.base, "version de base")
        self.descriptor = simulated_dataset(DatasetCatalog(root), bars=200)
        self.template = self.experiment()

    def experiment(self, **changes: Any) -> ExperimentSpec:
        values = {"strategy_id": self.base.strategy_id, "family": self.base.family, "register": False, **changes}
        return backtest_spec(self.descriptor, [fx_parameters(self.descriptor.price_source)], **values)

    def counts(self) -> tuple[int, int]:
        return len(self.registry.versions), len(self.registry.specs)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


# --- domaine et ordre -------------------------------------------------------------------------------------------------


def test_bound_values_are_exact_and_stay_inside() -> None:
    def bound(**data: Any) -> ParameterBound:
        return ParameterBound(name="x", **data)

    assert bound_values(bound(kind="FLOAT", low=0.1, high=0.7, step=0.1)) == (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7)
    assert bound_values(bound(kind="FLOAT", low=1.0, high=2.0, step=0.3)) == (1.0, 1.3, 1.6, 1.9)
    assert bound_values(bound(kind="INT", low=1, high=3)) == (1, 2, 3)
    assert bound_values(bound(kind="BOOL")) == (False, True)
    with pytest.raises(LibraryRefusedError, match="sans pas"):
        bound_values(bound(kind="FLOAT", low=0.0, high=1.0))


@pytest.mark.parametrize(("definition", "size"), [(TREND_BREAKOUT, 3000), (MEAN_REVERSION, 240)])
def test_the_order_is_a_fixed_permutation_of_the_whole_domain(definition: StrategyDefinition, size: int) -> None:
    base = definition.specification(version="1.0.0", created_at=NOW)
    order = list(exploration_order(base, SEED))
    assert len(order) == size == len({tuple(sorted(p.items())) for p in order})
    assert order == list(exploration_order(base, SEED)) != list(exploration_order(base, SEED + 1))
    for parameters in order:
        assert all(b.admits(parameters[b.name]) for b in base.parameter_space)


def test_an_oversized_domain_is_refused() -> None:
    base = TREND_BREAKOUT.specification(version="1.0.0", created_at=NOW)
    wide = ParameterBound(name="wide", kind="INT", low=0, high=1000)
    spec = base.model_copy(update={"parameter_space": (*base.parameter_space, wide)})
    with pytest.raises(LibraryRefusedError, match="100000 au plus"):
        next(exploration_order(spec, SEED))


def test_the_default_version_is_never_drawn_again() -> None:
    base = MEAN_REVERSION.specification(version="1.0.0", created_at=NOW)
    planned = plan_variants(base, [base], total=240, seed=SEED, created_at=NOW)
    assert len(planned) == 239 and all(p.parameters != base.parameters for p in planned)
    with pytest.raises(LibraryRefusedError, match="épuisé"):
        plan_variants(base, [base], total=241, seed=SEED, created_at=NOW)


# --- préenregistrement ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("definition", [TREND_BREAKOUT, MEAN_REVERSION])
def test_a_family_is_preregistered_whole(tmp_path: Path, definition: StrategyDefinition) -> None:
    world = World(tmp_path, definition)
    registered = world.generator.preregister(world.template, total=24)
    assert world.counts() == (24, 24) and len(registered) == 24
    versions = world.registry.versions
    assert {(s.family, s.parent_version) for s in versions[1:]} == {(world.base.family, "1.0.0")}
    assert [e.strategy_version for e in registered] == [s.version for s in versions]
    assert {e.purpose for e in registered} == {"EXPLORATORY"}
    assert {e.family for e in registered} == {world.base.family}
    assert len({(e.seed, e.split, e.datasets, e.cost_assumptions) for e in registered}) == 1
    for spec in versions:
        assert library_factory(spec)(0).ref.strategy_version == spec.version  # chaque variante s'exécute


def test_the_budget_stops_the_generation_before_any_write(world: World) -> None:
    with pytest.raises(LibraryRefusedError, match="24 au plus"):
        world.generator.preregister(world.template, total=25)
    assert world.counts() == (1, 0)


def test_hand_written_and_retired_versions_consume_the_budget(world: World) -> None:
    world.generator.preregister(world.template, total=24)
    world.library.retire(world.base.strategy_id, "1.5.0", "abandon")
    hand = TREND_BREAKOUT.specification(version="2.0.0", created_at=NOW, parent_version="1.0.0")
    with pytest.raises(LibraryRefusedError, match="budget épuisé"):
        world.library.register(hand, "à la main")
    with pytest.raises(LibraryRefusedError, match="24 au plus"):
        world.generator.preregister(world.template, total=25)
    assert world.counts() == (24, 24)


def test_another_strategy_of_the_family_consumes_the_same_budget(world: World) -> None:
    other = world.base.model_copy(update={"strategy_id": "sibling"})
    world.library.register(other, "autre stratégie, même famille")
    with pytest.raises(LibraryRefusedError, match="2 variantes comptées, 23 demandées"):
        world.generator.preregister(world.template, total=24)


def test_an_experiment_on_an_unregistered_version_consumes_the_budget(world: World) -> None:
    """Une expérience peut citer une version absente de la bibliothèque : elle compte, une seule fois par version."""
    world.generator.preregister(world.template, total=22)
    for _ in range(2):
        world.registry.register_experiment(world.experiment(strategy_version="7.0.0"))
    hand = TREND_BREAKOUT.specification(version="8.0.0", created_at=NOW, parent_version="1.0.0")
    world.library.register(hand, "vingt-quatrième")
    extra = TREND_BREAKOUT.specification(version="9.0.0", created_at=NOW, parent_version="1.0.0")
    with pytest.raises(LibraryRefusedError, match="compte déjà 24 variantes"):
        world.library.register(extra, "vingt-cinquième")
    tried = TREND_BREAKOUT.specification(version="7.0.0", created_at=NOW, parent_version="1.0.0")
    world.library.register(tried, "déjà comptée par son expérience")


def test_an_interrupted_generation_resumes_to_the_same_list(tmp_path: Path) -> None:
    whole, cut = World(tmp_path / "a"), World(tmp_path / "b")
    whole.generator.preregister(whole.template, total=10)
    cut.registry.fail_after = 4
    with pytest.raises(ConnectionError):
        cut.generator.preregister(cut.template, total=10)
    cut.registry.fail_after = None
    cut.generator.preregister(cut.template, total=10)
    assert cut.counts() == (10, 10)
    assert [(s.version, s.parameters) for s in cut.registry.versions] == [
        (s.version, s.parameters) for s in whole.registry.versions
    ]
    assert cut.generator.preregister(cut.template, total=10) == ()  # rien de plus


def test_a_later_batch_extends_the_same_order(tmp_path: Path) -> None:
    whole, steps = World(tmp_path / "a"), World(tmp_path / "b")
    whole.generator.preregister(whole.template, total=12)
    for total in (5, 12):
        steps.generator.preregister(steps.template, total=total)
    assert [s.parameters for s in steps.registry.versions] == [s.parameters for s in whole.registry.versions]


def exposure(experiment_id: UUID) -> DataExposure:
    return DataExposure(
        exposure_id=uuid4(),
        exposed_at=NOW,
        role="EXPLORATION",
        claim="TECHNICAL",
        experiment_id=experiment_id,
        run_id=uuid4(),
        datasets=("sim-backtest-fx@1.0.0",),
        instruments=(InstrumentRef(price_source="sim-lab", symbol="SIMFX"),),
        start=NOW - timedelta(days=2),
        end=NOW - timedelta(days=1),
        data_origins=(DataOrigin.SIMULATED,),
    )


def test_no_variant_is_generated_once_the_family_has_read_data(world: World) -> None:
    first = world.generator.preregister(world.template, total=3)
    world.registry.read.append(exposure(uuid4()))  # une autre famille : sans effet
    world.generator.preregister(world.template, total=4)
    world.registry.read.append(exposure(first[0].experiment_id))
    with pytest.raises(LibraryRefusedError, match="déjà lu des données"):
        world.generator.preregister(world.template, total=5)
    assert world.counts() == (4, 4)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"purpose": "CONFIRMATORY"}, "jamais une confirmation"),
        ({"family": "fresh-family"}, "appartient à la famille"),
        ({"strategy_version": "9.0.0"}, "pas enregistrée"),
    ],
)
def test_a_template_outside_the_rules_is_refused(world: World, changes: dict[str, Any], message: str) -> None:
    with pytest.raises(LibraryRefusedError, match=message):
        world.generator.preregister(world.experiment(**changes), total=3)
    assert world.counts() == (1, 0)


def test_all_explorations_of_a_family_share_their_design(world: World) -> None:
    world.generator.preregister(world.template, total=2)
    with pytest.raises(LibraryRefusedError, match="partagent"):
        world.generator.preregister(world.experiment(seed=12), total=3)
    assert world.counts() == (2, 2)


def test_simulated_variants_never_claim_a_market(world: World) -> None:
    registered = world.generator.preregister(world.template, total=3)
    assert {(e.claim, e.data_origins) for e in registered} == {("TECHNICAL", (DataOrigin.SIMULATED,))}


# --- budget versionné -------------------------------------------------------------------------------------------------


def write(tmp_path: Path, **changes: Any) -> Path:
    data = yaml.safe_load(DEFAULT_PATH.read_text(encoding="utf-8"))
    data["versions"]["1"].update(changes)
    path = tmp_path / "variants.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_the_repository_budget_is_the_owner_decision() -> None:
    bound = load_variant_budgets().at(NOW)
    assert (bound.version, bound.sha256, bound.budget.max_variants_per_family) == ("1", PINNED_SHA256["1"], 24)
    with pytest.raises(VariantBudgetError, match="aucun budget"):
        load_variant_budgets().at(NOW - timedelta(days=30))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"max_variants_per_family": 25}, "illisible"),  # plafond du propriétaire, borne du code
        ({"max_variants_per_family": 12}, "modifiées"),
        ({"order_seed": 1}, "modifiées"),
        ({"unknown": 1}, "illisible"),
    ],
)
def test_the_budget_cannot_be_edited_in_place(tmp_path: Path, changes: dict[str, Any], message: str) -> None:
    with pytest.raises(VariantBudgetError, match=message):
        load_variant_budgets(write(tmp_path, **changes))


def test_a_removed_or_unpinned_version_is_refused(tmp_path: Path) -> None:
    with pytest.raises(VariantBudgetError, match="retirées"):
        load_variant_budgets(write(tmp_path), pinned={**PINNED_SHA256, "0": "a" * 64})
    with pytest.raises(VariantBudgetError, match="non épinglées"):
        load_variant_budgets(write(tmp_path), pinned={})


# --- de bout en bout, hors ligne --------------------------------------------------------------------------------------


@pytest.mark.parametrize("definition", [TREND_BREAKOUT, MEAN_REVERSION])
def test_a_generated_variant_runs_under_its_own_registration(tmp_path: Path, definition: StrategyDefinition) -> None:
    lab = Lab(tmp_path / "lab", bars=3000)
    world = World(tmp_path / "library", definition)
    template = lab.spec(world.base.strategy_id, family=world.base.family, register=False)
    for registered in world.generator.preregister(template, total=3):
        spec = registered.model_copy(update={"spec_sha256": spec_digest(registered)})
        version = next(s for s in world.registry.versions if s.version == spec.strategy_version)
        request = lab.request(spec, library_factory(version), strategy_config=version.parameters)
        report = lab.run(request)
        result = report.result
        assert report.exposure.role == "EXPLORATION"  # le segment scellé reste fermé
        assert (result.status, result.data_origins) == ("COMPLETED", (DataOrigin.SIMULATED,))
        assert result.decision == "INCONCLUSIVE"  # un passage technique ne soutient jamais une hypothèse
