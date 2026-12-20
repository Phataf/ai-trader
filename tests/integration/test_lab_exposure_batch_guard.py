"""Garde contre la réutilisation d'un lot d'exposition, côté ``PgLabRegistry`` (texte du propriétaire du 2026-12-18 à
07:10). Un lot est « déjà employé » dès qu'une exposition qui le porte existe ; une séance consigne ses expositions en
une seule transaction, sous le verrou consultatif ``lab.data_exposures`` du déclencheur de la migration 0002. Aucune
migration : une écriture SQL directe n'est pas arrêtée (garde en base après D11)."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest

from tests.integration.test_lab_registry_rules import Lab
from tests.pg_support import PgTestDatabase
from traderia.lab.registry import DataExposure, ExposureRefusedError, PgLabRegistry

pytestmark = pytest.mark.integration


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child() as child:
        yield child


@pytest.fixture
def world(db: PgTestDatabase) -> Lab:
    return Lab(PgLabRegistry(db.as_role("tia_lab")))


def members(world: Lab, batch: Any, count: int = 2) -> list[DataExposure]:
    items = []
    for _ in range(count):
        spec = world.experiment()
        items.append(world.exposure(spec, world.run(spec), batch_id=batch))
    return items


def test_a_session_is_recorded_whole_and_its_batch_is_then_closed(world: Lab) -> None:
    batch = uuid4()
    world.registry.record_session_exposures(members(world, batch))
    assert sum(1 for e in world.registry.exposures() if e.batch_id == batch) == 2
    (late,) = members(world, batch, 1)
    with pytest.raises(ExposureRefusedError, match="séance"):
        world.registry.record_exposure(late)
    with pytest.raises(ExposureRefusedError, match="déjà employé"):
        world.registry.record_session_exposures([late])
    assert sum(1 for e in world.registry.exposures() if e.batch_id == batch) == 2


def test_a_refused_member_leaves_nothing_of_the_session(world: Lab) -> None:
    earlier = uuid4()
    world.registry.record_session_exposures(members(world, earlier, 1))
    batch = uuid4()
    with pytest.raises(ExposureRefusedError, match="SAME_DATA"):
        world.registry.record_session_exposures(members(world, batch))
    assert not [e for e in world.registry.exposures() if e.batch_id == batch]


def test_two_concurrent_sessions_on_one_batch_record_only_one(world: Lab, db: PgTestDatabase) -> None:
    batch = uuid4()
    first, second = members(world, batch, 1), members(world, batch, 1)
    gate = threading.Barrier(2)
    outcome: list[str] = []

    def contender(items: list[DataExposure]) -> None:
        registry = PgLabRegistry(db.as_role("tia_lab"))
        gate.wait()
        try:
            registry.record_session_exposures(items)
            outcome.append("accepted")
        except ExposureRefusedError as error:
            outcome.append(str(error))

    threads = [threading.Thread(target=contender, args=(items,)) for items in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(o if o == "accepted" else "refused" for o in outcome) == ["accepted", "refused"]
    assert any("déjà employé" in o for o in outcome)
    assert sum(1 for e in world.registry.exposures() if e.batch_id == batch) == 1
