"""Bibliothèque de stratégies sur base (jalon 2.5, incrément 1) : version et naissance ``DRAFT`` écrites dans une
seule transaction, version figée par la clé primaire, candidature sur une confirmation consignée, retrait ; le
journal relu par la lecture vérifiée."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from tests.contract.test_lab_contracts import SPLIT, TEST, merged, spec_data
from tests.integration.test_lab_registry_rules import T0, Lab, ref_of
from tests.pg_support import PgTestDatabase
from tests.unit.test_lab_library import JUSTIFIED, NOW, strategy
from traderia.core.contracts.enums import ValidationStatus
from traderia.core.contracts.lab import ExperimentSpec, StrategyStatusChange
from traderia.core.ports import FixedClock, SystemClock
from traderia.lab.library import LibraryRefusedError, StrategyLibrary, VariantGenerator, load_variant_budgets
from traderia.lab.registry import LabRegistryError, PgLabRegistry
from traderia.strategies import TREND_BREAKOUT

pytestmark = pytest.mark.integration

SEALED_LONG_ENOUGH = merged(  # 27 semaines, soit 135 jours du lundi au vendredi : au-dessus du minimum de 120
    SPLIT,
    train_end=datetime(2026, 1, 5, tzinfo=UTC),
    validation_end=datetime(2026, 3, 2, tzinfo=UTC),
    end=datetime(2026, 9, 7, tzinfo=UTC),
)


@pytest.fixture
def world(pg_db: PgTestDatabase) -> Iterator[Lab]:
    with pg_db.child() as child:
        yield Lab(PgLabRegistry(child.as_role("tia_lab")))


def library_of(world: Lab) -> StrategyLibrary:
    return StrategyLibrary(world.registry, FixedClock(NOW), {}, load_variant_budgets())


def birth(**over: Any) -> StrategyStatusChange:
    data: dict[str, Any] = {
        "change_id": uuid4(),
        "strategy_id": "trend-breakout",
        "version": "1.0.0",
        "from_status": None,
        "to_status": ValidationStatus.DRAFT,
        "decided_at": T0,
        "decided_by": "LAB_AGENT",
        "reason": "naissance",
        **over,
    }
    return StrategyStatusChange.model_validate(data)


def test_library_round_trip_on_the_database(world: Lab) -> None:
    library = library_of(world)
    spec = strategy()
    library.register(spec, "première version")
    assert [s.version for s in world.registry.strategy_versions("trend-breakout")] == ["1.0.0"]
    assert world.registry.family_strategies("trend-breakout") == [spec]
    assert world.registry.family_strategies("other-family") == []
    assert library.status("trend-breakout", "1.0.0").status is ValidationStatus.DRAFT
    with pytest.raises(IntegrityError):  # clé primaire : une version est figée, même hors de la bibliothèque
        world.registry.register_strategy(spec, birth())
    assert len(world.registry.strategy_versions("trend-breakout")) == 1  # rien n'est resté de l'essai refusé

    confirmation = world.experiment(
        strategy_id="trend-breakout",
        strategy_version="1.0.0",
        purpose="CONFIRMATORY",
        primary_test=merged(TEST, correction="HOLM"),
        split=SEALED_LONG_ENOUGH,
    )
    run = world.run(confirmation)
    world.registry.record_exposure(world.exposure(confirmation, run))
    world.result(confirmation, run, decision="SUPPORTED", metrics={"mean-r": 0.1, **JUSTIFIED})
    assert set(world.registry.experiment_specs([confirmation.experiment_id, uuid4()])) == {confirmation.experiment_id}

    change = library.propose_candidate("trend-breakout", "1.0.0", [confirmation.experiment_id], "confirmée")
    assert library.status("trend-breakout", "1.0.0").status is ValidationStatus.LAB_CANDIDATE
    assert change.evidence_experiment_ids == (confirmation.experiment_id,)
    library.retire("trend-breakout", "1.0.0", "abandon")
    status = library.status("trend-breakout", "1.0.0")
    assert status.status is ValidationStatus.RETIRED and not status.critical


def test_strategies_are_found_by_signal_on_the_database(world: Lab) -> None:
    library = library_of(world)
    spec = strategy()  # signal ``opening-range``
    library.register(spec, "première version")
    assert world.registry.signal_strategies(["opening-range", "unknown"]) == [spec]
    assert world.registry.signal_strategies(["unknown"]) == []
    assert world.registry.signal_strategies([]) == []
    assert world.registry.signal_strategies(["breakout-stop-order"]) == []  # une entrée n'est pas un signal
    with pytest.raises(LibraryRefusedError, match="signal opening-range"):
        library.register(strategy(strategy_id="trend-limit", family="trend-limit"), "autre famille")
    assert world.registry.strategy_versions("trend-limit") == []


def test_a_birth_must_match_its_version(world: Lab) -> None:
    spec = strategy()
    with pytest.raises(LabRegistryError, match="cette version"):
        world.registry.register_strategy(spec, birth(version="1.0.1"))
    with pytest.raises(LabRegistryError, match="cette version"):
        world.registry.register_strategy(
            spec,
            birth(from_status=ValidationStatus.DRAFT, to_status="LAB_CANDIDATE", evidence_experiment_ids=(uuid4(),)),
        )
    assert world.registry.strategy_versions("trend-breakout") == []
    with pytest.raises(LibraryRefusedError, match="inconnue"):
        library_of(world).retire("trend-breakout", "1.0.0", "inconnue")


def test_variants_are_preregistered_on_the_database(world: Lab) -> None:
    clock = SystemClock()  # une expérience s'enregistre à l'heure courante (migration 0010)
    library = StrategyLibrary(world.registry, clock, {}, load_variant_budgets())
    base = TREND_BREAKOUT.specification(version="1.0.0", created_at=clock.now())
    library.register(base, "version de base")
    template = ExperimentSpec.model_validate(
        spec_data(
            datasets=(ref_of(world.data),),
            registered_at=clock.now(),
            strategy_id=base.strategy_id,
            strategy_version=base.version,
            family=base.family,
            purpose="EXPLORATORY",
            primary_test=merged(TEST, correction="BENJAMINI_HOCHBERG"),
            futility_rule="none",
        )
    )
    generator = VariantGenerator(library, world.registry, clock)
    with pytest.raises(LibraryRefusedError, match="24 au plus"):
        generator.preregister(template, total=25)
    assert len(world.registry.family_strategies(base.family)) == 1
    registered = generator.preregister(template, total=4)
    assert [e.strategy_version for e in registered] == ["1.0.0", "1.1.0", "1.2.0", "1.3.0"]
    assert [s.version for s in world.registry.family_strategies(base.family)] == [
        e.strategy_version for e in registered
    ]
    stored = world.registry.family_experiments(base.family)
    assert {e.experiment_id for e in stored} == {e.experiment_id for e in registered}
    assert generator.preregister(template, total=4) == ()  # relues de la base, elles sont reconnues
