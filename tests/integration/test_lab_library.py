"""Bibliothèque de stratégies sur base (jalon 2.5, incrément 1) : version et naissance ``DRAFT`` écrites dans une
seule transaction, version figée par la clé primaire, candidature sur une confirmation consignée, retrait ; le
journal relu par la lecture vérifiée."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from tests.contract.test_lab_contracts import TEST, merged
from tests.integration.test_lab_registry_rules import T0, Lab
from tests.pg_support import PgTestDatabase
from tests.unit.test_lab_library import JUSTIFIED, strategy
from traderia.core.contracts.enums import ValidationStatus
from traderia.core.contracts.lab import StrategyStatusChange
from traderia.core.ports import FixedClock
from traderia.lab.library import LibraryRefusedError, StrategyLibrary
from traderia.lab.registry import LabRegistryError, PgLabRegistry

pytestmark = pytest.mark.integration


@pytest.fixture
def world(pg_db: PgTestDatabase) -> Iterator[Lab]:
    with pg_db.child() as child:
        yield Lab(PgLabRegistry(child.as_role("tia_lab")))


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
    library = StrategyLibrary(world.registry, FixedClock(T0), {})
    spec = strategy(created_at=T0)
    library.register(spec, "première version")
    assert [s.version for s in world.registry.strategy_versions("trend-breakout")] == ["1.0.0"]
    assert library.status("trend-breakout", "1.0.0").status is ValidationStatus.DRAFT
    with pytest.raises(IntegrityError):  # clé primaire : une version est figée, même hors de la bibliothèque
        world.registry.register_strategy(spec, birth())
    assert len(world.registry.strategy_versions("trend-breakout")) == 1  # rien n'est resté de l'essai refusé

    confirmation = world.experiment(
        strategy_id="trend-breakout",
        strategy_version="1.0.0",
        purpose="CONFIRMATORY",
        primary_test=merged(TEST, correction="HOLM"),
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


def test_a_birth_must_match_its_version(world: Lab) -> None:
    spec = strategy(created_at=T0)
    with pytest.raises(LabRegistryError, match="cette version"):
        world.registry.register_strategy(spec, birth(version="1.0.1"))
    with pytest.raises(LabRegistryError, match="cette version"):
        world.registry.register_strategy(
            spec,
            birth(from_status=ValidationStatus.DRAFT, to_status="LAB_CANDIDATE", evidence_experiment_ids=(uuid4(),)),
        )
    assert world.registry.strategy_versions("trend-breakout") == []
    with pytest.raises(LibraryRefusedError, match="inconnue"):
        StrategyLibrary(world.registry, FixedClock(T0), {}).retire("trend-breakout", "1.0.0", "inconnue")
