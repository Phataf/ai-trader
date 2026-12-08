"""Démarrage de la collecte sur une vraie base (jalon 1.5 ; ADR 0034 § 3) : type de la base PostgreSQL, marqueur de la
racine Parquet et provenance de la source doivent concorder, sur bases filles ``SIMULATION`` et ``OPERATIONAL``.

Aucune connexion à un terminal : la source n'est représentée que par sa provenance déclarée.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.pg_support import PgTestDatabase
from traderia.collect.settings import CollectionSettings
from traderia.collect.startup import CollectorStartupRefusedError, start_collection
from traderia.core.contracts.enums import DataOrigin
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.environment import EnvironmentStartupRefusedError
from traderia.storage.market import initialize_root, read_root_kind

pytestmark = pytest.mark.integration

T0 = datetime(2027, 1, 5, 10, 0, tzinfo=UTC)
SOURCE = {EnvironmentKind.SIMULATION: DataOrigin.SIMULATED, EnvironmentKind.OPERATIONAL: DataOrigin.XM_DEMO}
OTHER = {
    EnvironmentKind.SIMULATION: EnvironmentKind.OPERATIONAL,
    EnvironmentKind.OPERATIONAL: EnvironmentKind.SIMULATION,
}


@pytest.fixture(params=[EnvironmentKind.SIMULATION, EnvironmentKind.OPERATIONAL], ids=lambda k: k.value)
def kind_db(pg_db: PgTestDatabase, request: pytest.FixtureRequest) -> Iterator[tuple[EnvironmentKind, PgTestDatabase]]:
    with pg_db.child(kind=request.param) as database:
        yield request.param, database


def config(base: Path) -> CollectionSettings:
    return CollectionSettings.model_validate(
        {
            "account_ref": "xm-demo-a",
            "operational_root": str(base / "ops"),
            "simulation_root": str(base / "sim"),
            "universe": {"active_phase": "PILOT", "symbols": ["EURUSD"]},
        }
    )


def test_collection_starts_only_when_database_root_and_source_agree(
    kind_db: tuple[EnvironmentKind, PgTestDatabase], tmp_path: Path
) -> None:
    kind, db = kind_db
    clock = FixedClock(T0)
    source = SOURCE[kind]
    settings = config(tmp_path / "first")
    for wrong in (SOURCE[OTHER[kind]], DataOrigin.EXTERNAL_HISTORICAL):  # source d'un autre environnement
        with pytest.raises(EnvironmentStartupRefusedError):
            start_collection(db.engine, settings, source_origin=wrong, clock=clock, receipts=None)
    with pytest.raises(CollectorStartupRefusedError, match="sans marqueur"):  # racine jamais initialisée
        start_collection(db.engine, settings, source_origin=source, clock=clock, receipts=None)
    initialize_root(settings.root_for(kind), OTHER[kind], clock)  # racine de ce type marquée de l'autre
    with pytest.raises(CollectorStartupRefusedError, match=f"{OTHER[kind].value} ; base {kind.value}"):
        start_collection(db.engine, settings, source_origin=source, clock=clock, receipts=None)

    settings = config(tmp_path / "second")
    initialize_root(settings.root_for(kind), kind, clock)
    store, ledger = start_collection(db.engine, settings, source_origin=source, clock=clock, receipts=None)
    assert store.kind is kind and store.root == settings.root_for(kind)
    assert read_root_kind(settings.root_for(OTHER[kind])) is None  # l'autre racine n'est jamais touchée
    assert ledger is not None
