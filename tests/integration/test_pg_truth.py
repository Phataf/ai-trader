"""PostgreSQL, source de vérité après la migration des registres du 1.1 (ADR 0033, décision du 2026-12-06).

La protection ne repose pas sur le seul marqueur local : enregistrement final de migration dans le fichier, preuve
en ajout seul dans PostgreSQL, point de contrôle signé dans un dépôt indépendant, et aucun repli vers un fichier.
Chaque scénario demandé par le propriétaire a son test : marqueur supprimé, ancien registre restauré, migration
interrompue, PostgreSQL indisponible, retour vers l'ancien registre, aucune remise à zéro silencieuse du budget de
perte ni de l'anti-rejeu."""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import create_engine, text

from tests.factories import NOW, mandate
from tests.pg_support import PgTestDatabase
from tests.unit.test_document_registry import KEYS, signed
from tests.unit.test_global_budget_tracker import BUDGET, budget, loss
from traderia.control.global_budget import GlobalBudgetTracker
from traderia.control.registry import RegistryRefusedError, global_budget_registry, mandate_registry
from traderia.core.signing import seal
from traderia.storage.chained_log import ChainedLog, ChainIntegrityError, MigratedLogError
from traderia.storage.checkpoints import DirectoryCheckpointSink
from traderia.storage.db.backup import publish_checkpoints, verify_database
from traderia.storage.db.streams import PgChainedStream, import_chained_log
from traderia.storage.db.truth import (
    CATEGORIES,
    LegacyRegistryError,
    MigrationIncompleteError,
    SourceOfTruthIntegrityError,
    SourceOfTruthUnavailableError,
    open_source_of_truth,
)

pytestmark = pytest.mark.integration

CKPT = Ed25519PrivateKey.generate()
CKPT_KEYS = {"ckpt-test": CKPT.public_key()}
OWNER = Ed25519PrivateKey.generate()  # signataire des budgets globaux de ces tests
OWNER_KEYS = {"owner-2026": OWNER.public_key()}


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    """Base migrée isolée : les flux des catégories ont des noms fixes."""
    with pg_db.child() as child:
        yield child


def mandates_file(path: Path, versions: int) -> None:
    for version in range(1, versions + 1):
        doc = mandate(version=version, supersedes_version=version - 1 if version > 1 else None)
        mandate_registry(path).register(signed(doc), KEYS, now=NOW + timedelta(hours=version))


def migrate_mandates(db: PgTestDatabase, path: Path) -> PgChainedStream:
    cat = CATEGORIES["mandates"]
    stream = PgChainedStream(db.engine, cat.table, cat.stream)
    import_chained_log(path, stream, admin=db.engine, taken_at=NOW + timedelta(days=1))
    return stream


def writable(path: Path) -> None:
    for item in (path, path.with_name(path.name + ".head")):
        if item.exists():
            item.chmod(stat.S_IREAD | stat.S_IWRITE)


def test_postgresql_is_the_source_of_truth_after_migration(db: PgTestDatabase, tmp_path: Path) -> None:
    path = tmp_path / "mandates.jsonl"
    mandates_file(path, 2)
    migrate_mandates(db, path)
    registry = mandate_registry(open_source_of_truth(db.engine, "mandates", legacy=path))
    assert registry.latest("m1-demo").version == 2  # type: ignore[union-attr]
    with pytest.raises(RegistryRefusedError):  # l'anti-rejeu est intact après la migration
        registry.register(signed(mandate(version=2, supersedes_version=1)), KEYS, now=NOW + timedelta(days=2))


def test_a_deleted_marker_does_not_revive_the_file(db: PgTestDatabase, tmp_path: Path) -> None:
    path = tmp_path / "mandates.jsonl"
    mandates_file(path, 2)
    migrate_mandates(db, path)
    ChainedLog(path).migrated_marker.unlink()
    with pytest.raises(MigratedLogError, match="enregistrement final"):
        mandate_registry(path).entries()
    with pytest.raises(MigratedLogError):
        mandate_registry(path).register(signed(mandate(version=3, supersedes_version=2)), KEYS, now=NOW)
    open_source_of_truth(db.engine, "mandates", legacy=path)  # la preuve PostgreSQL suffit


def test_stripping_the_final_record_is_detected(db: PgTestDatabase, tmp_path: Path) -> None:
    path = tmp_path / "mandates.jsonl"
    mandates_file(path, 2)
    migrate_mandates(db, path)
    ChainedLog(path).migrated_marker.unlink()
    writable(path)
    lines = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join(lines[:-1]))  # enregistrement final retiré : le fichier « redevient » un registre
    with pytest.raises(ChainIntegrityError, match="ancre"):
        mandate_registry(path).entries()  # l'ancre de tête voit la troncature
    path.with_name(path.name + ".head").unlink()  # même en effaçant l'ancre (au-delà d'une ligne : refus local)
    with pytest.raises(LegacyRegistryError, match="diffère"):
        open_source_of_truth(db.engine, "mandates", legacy=path)


def test_a_restored_old_registry_is_never_used(db: PgTestDatabase, tmp_path: Path) -> None:
    path = tmp_path / "mandates.jsonl"
    mandates_file(path, 2)
    copy = tmp_path / "copie-avant-migration"
    copy.mkdir()
    for item in tmp_path.glob("mandates.jsonl*"):
        shutil.copy2(item, copy / item.name)
    stream = migrate_mandates(db, path)
    # Restauration de l'ancien registre à sa place (sauvegarde d'avant la migration)
    writable(path)
    ChainedLog(path).migrated_marker.unlink()
    for item in copy.iterdir():
        shutil.copy2(item, tmp_path / item.name)
    assert mandate_registry(path).latest("m1-demo") is not None  # lisible en fichier : c'est le danger
    with pytest.raises(LegacyRegistryError, match="ancien registre"):
        open_source_of_truth(db.engine, "mandates", legacy=path)
    with pytest.raises(ChainIntegrityError, match="déjà migré"):  # jamais réimporté par-dessus
        import_chained_log(path, stream, admin=db.engine, taken_at=NOW + timedelta(days=3))
    assert len(stream.read()) == 2


def test_an_interrupted_migration_blocks_both_sources(
    db: PgTestDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "mandates.jsonl"
    mandates_file(path, 3)
    cat = CATEGORIES["mandates"]
    stream = PgChainedStream(db.engine, cat.table, cat.stream)
    original = PgChainedStream.append
    calls = {"n": 0}

    def flaky(self: PgChainedStream, build: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:
            raise ConnectionError("coupure")
        return original(self, build)

    with monkeypatch.context() as patch:
        patch.setattr(PgChainedStream, "append", flaky)
        with pytest.raises(ConnectionError):
            import_chained_log(path, stream, admin=db.engine, taken_at=NOW)
    with pytest.raises(MigrationIncompleteError):  # PostgreSQL partiel : jamais ouvert
        open_source_of_truth(db.engine, "mandates", legacy=path)
    # Interruption après l'enregistrement final, avant la preuve : le fichier est refusé, PostgreSQL aussi.
    with monkeypatch.context() as patch:
        patch.setattr("traderia.storage.db.streams._record_proof", _fail_proof)
        with pytest.raises(ConnectionError):
            import_chained_log(path, stream, admin=db.engine, taken_at=NOW)
    with pytest.raises(MigratedLogError):
        mandate_registry(path).entries()
    with pytest.raises(LegacyRegistryError, match="aucune preuve"):
        open_source_of_truth(db.engine, "mandates", legacy=path)
    result = import_chained_log(path, stream, admin=db.engine, taken_at=NOW)  # reprise, sans doublon
    assert (result.already_present, result.imported, result.proof.records) == (3, 0, 3)
    open_source_of_truth(db.engine, "mandates", legacy=path)


def _fail_proof(*_: object) -> None:
    raise ConnectionError("coupure avant la preuve")


def test_postgresql_unavailable_never_falls_back_to_the_file(db: PgTestDatabase, tmp_path: Path) -> None:
    path = tmp_path / "mandates.jsonl"
    mandates_file(path, 1)
    migrate_mandates(db, path)
    down = create_engine("postgresql+psycopg://nobody@127.0.0.1:1/none", connect_args={"connect_timeout": 2})
    with pytest.raises(SourceOfTruthUnavailableError, match="aucun repli"):
        open_source_of_truth(down, "mandates", legacy=path)
    with pytest.raises(MigratedLogError):
        mandate_registry(path).entries()


def test_a_database_restored_from_before_the_migration_is_detected(
    pg_db: PgTestDatabase, db: PgTestDatabase, tmp_path: Path
) -> None:
    path = tmp_path / "mandates.jsonl"
    mandates_file(path, 2)
    migrate_mandates(db, path)
    offsite = DirectoryCheckpointSink(tmp_path / "offsite", controlled=[tmp_path / "state"], offsite=True)
    publish_checkpoints(db.engine, [offsite], key=CKPT, key_id="ckpt-test", taken_at=NOW + timedelta(days=1))
    assert verify_database(db.engine, sinks=[offsite], public_keys=CKPT_KEYS).ok
    with pg_db.child() as before:  # base « restaurée » d'avant la migration : vide
        with pytest.raises(LegacyRegistryError, match="aucune preuve"):  # fichier présent : refus local
            open_source_of_truth(before.engine, "mandates", legacy=path)
        report = verify_database(before.engine, sinks=[offsite], public_keys=CKPT_KEYS)  # fichier disparu
        assert not report.ok and not report.allows_new_risk
        assert any("absente de PostgreSQL" in p for p in report.problems)
        assert any("pg:document_registry:control.mandates" in p for p in report.problems)


def test_a_stream_missing_its_migrated_records_is_refused(db: PgTestDatabase) -> None:
    with db.engine.begin() as connection:  # preuve sans les enregistrements (base réécrite ou mal restaurée)
        connection.execute(
            text(
                "INSERT INTO tia.chain_migrations (target_table, stream, source_name, source_sha256, records, "
                "head_seq, head_hash, tombstone_seq, tombstone_hash, migrated_at) VALUES ('document_registry', "
                "'control.mandates', 'm.jsonl', :h, 1, 0, :h, 1, :h, now())"
            ),
            {"h": "a" * 64},
        )
    with pytest.raises(SourceOfTruthIntegrityError, match="ne contient plus"):
        open_source_of_truth(db.engine, "mandates")


def test_the_migration_proof_is_append_only_and_unique(db: PgTestDatabase, tmp_path: Path) -> None:
    path = tmp_path / "mandates.jsonl"
    mandates_file(path, 1)
    migrate_mandates(db, path)
    with db.as_role("tia_control").begin() as connection, pytest.raises(Exception, match=r"permission|refus"):
        connection.execute(text("INSERT INTO tia.chain_migrations SELECT * FROM tia.chain_migrations"))
    with db.engine.begin() as connection, pytest.raises(Exception, match="ajout seul"):
        connection.execute(text("DELETE FROM tia.chain_migrations"))
    other = tmp_path / "autre" / "mandates.jsonl"
    other.parent.mkdir()
    mandates_file(other, 1)
    cat = CATEGORIES["mandates"]
    with pytest.raises(ChainIntegrityError, match="déjà migré"):
        import_chained_log(other, PgChainedStream(db.engine, cat.table, cat.stream), admin=db.engine, taken_at=NOW)


def test_the_loss_budget_is_never_silently_reset(db: PgTestDatabase, tmp_path: Path) -> None:
    budgets, consumption = tmp_path / "budgets.jsonl", tmp_path / "consumption.jsonl"
    global_budget_registry(budgets).register(seal(budget(1, 100), OWNER, "owner-2026", NOW), OWNER_KEYS, now=NOW)
    later = NOW + timedelta(days=1)
    file_tracker = GlobalBudgetTracker(consumption, global_budget_registry(budgets))
    file_tracker.record(BUDGET, loss("m-a", "100"), now=later)
    assert file_tracker.state(BUDGET, later).entries_locked  # verrou d'épuisement dans le fichier du 1.1
    for name, path in (("global-budgets", budgets), ("loss-budget", consumption)):
        cat = CATEGORIES[name]
        import_chained_log(path, PgChainedStream(db.engine, cat.table, cat.stream), admin=db.engine, taken_at=later)
    tracker = GlobalBudgetTracker(
        open_source_of_truth(db.engine, "loss-budget", legacy=consumption),
        global_budget_registry(open_source_of_truth(db.engine, "global-budgets", legacy=budgets)),
    )
    state = tracker.state(BUDGET, later + timedelta(hours=1))
    assert state.consumed == Decimal("100") and state.entries_locked  # le verrou a survécu à la migration
    with pytest.raises(MigratedLogError):  # l'ancien suivi ne peut plus « repartir » de zéro
        GlobalBudgetTracker(consumption, global_budget_registry(budgets)).state(BUDGET, later)
    assert not os.access(consumption, os.W_OK)
