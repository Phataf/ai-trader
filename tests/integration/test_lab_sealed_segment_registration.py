"""Durée du segment final scellé, par le vrai chemin d'enregistrement, sur une base jetable et sans rien neutraliser :
119 jours refusés, 120 acceptés, et ni une date reculée ni une provenance déclarée fausse ne contournent la règle."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from tests.contract.test_lab_contracts import SPLIT, TEST, merged
from tests.integration.test_lab_registry_rules import Lab, ref_of
from tests.pg_support import PgTestDatabase
from traderia.lab.registry import PgLabRegistry, RegistryRefusedError, SealedSegmentTooShortError

pytestmark = pytest.mark.integration

MONDAY = datetime(2026, 3, 2, tzinfo=UTC)
BEFORE_THE_RULE = datetime(2026, 12, 16, tzinfo=UTC)
FAMILY = "sealed-length"


@pytest.fixture
def world(pg_db: PgTestDatabase) -> Iterator[Lab]:
    with pg_db.child() as child:
        yield Lab(PgLabRegistry(child.as_role("tia_lab")))


def confirmation(weekdays: int, **over: Any) -> dict[str, Any]:
    """Confirmation dont le segment scellé compte exactement ``weekdays`` jours du lundi au vendredi."""
    weeks, rest = divmod(weekdays, 5)
    split = merged(
        SPLIT,
        train_end=datetime(2026, 1, 5, tzinfo=UTC),
        validation_end=MONDAY,
        end=MONDAY + timedelta(days=7 * weeks + rest),
    )
    return {
        "family": FAMILY,
        "purpose": "CONFIRMATORY",
        "primary_test": merged(TEST, correction="HOLM"),
        "split": split,
        **over,
    }


def test_the_minimum_holds_on_the_database(world: Lab) -> None:
    with pytest.raises(SealedSegmentTooShortError, match="119"):
        world.experiment(**confirmation(119))
    assert world.registry.family_experiments(FAMILY) == []
    registered = world.experiment(**confirmation(120))
    assert world.registry.family_experiments(FAMILY) == [registered]


def test_a_backdated_registration_does_not_escape_the_minimum(world: Lab) -> None:
    with pytest.raises(SealedSegmentTooShortError, match="119"):
        world.experiment(**confirmation(119, registered_at=BEFORE_THE_RULE))
    with pytest.raises(RegistryRefusedError, match="registered_at_near_recorded_at"):  # même assez long
        world.experiment(**confirmation(120, registered_at=BEFORE_THE_RULE))
    assert world.registry.family_experiments(FAMILY) == []


def test_market_data_declared_simulated_is_not_registered(world: Lab) -> None:
    forged = {**ref_of(world.data), "data_origin": "SIMULATED", "price_source": "sim-forged-feed"}
    with pytest.raises(RegistryRefusedError, match="différent du catalogue"):
        world.experiment("TECHNICAL", **confirmation(119, datasets=(forged,), data_origins=("SIMULATED",)))
    assert world.registry.family_experiments(FAMILY) == []
