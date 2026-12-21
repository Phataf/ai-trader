"""Sauvegarde et restauration PostgreSQL : fidélité, empreinte, interruption, intégrité, budget de perte remis à zéro
détecté par point de contrôle signé et extérieur (jalon 1.2 ; ADR 0033)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import Engine, create_engine, text

from tests.factories import intent
from tests.integration.test_pg_records import chain
from tests.pg_support import PgTestDatabase
from traderia.storage.checkpoints import CheckpointError, DirectoryCheckpointSink, sign_checkpoint
from traderia.storage.db import roles as r
from traderia.storage.db.backup import (
    Backup,
    BackupError,
    backup,
    publish_checkpoints,
    read_manifest,
    restore,
    sha256_file,
    verify_database,
)
from traderia.storage.db.records import ContractStore
from traderia.storage.db.streams import PgChainedStream

pytestmark = pytest.mark.integration


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    """Base isolée : les falsifications volontaires des autres tests n'y sont pas."""
    with pg_db.child() as child:
        yield child


TAKEN = datetime(2026, 12, 7, 18, 0, tzinfo=UTC)


@pytest.fixture
def restored(pg_db: PgTestDatabase) -> Iterator[tuple[str, list[Engine]]]:
    """Nom d'une base de restauration neuve, supprimée après le test."""
    name = "traderia_restore_" + uuid.uuid4().hex[:10]
    engines: list[Engine] = []
    yield name, engines
    for engine in engines:
        engine.dispose()
    pg_db.drop_database(name)


def engine_for(pg_db: PgTestDatabase, name: str, keep: list[Engine]) -> Engine:
    engine = create_engine(pg_db.url_for_database(name), hide_parameters=True)
    keep.append(engine)
    return engine


def take(pg_db: PgTestDatabase, directory: Path, at: datetime = TAKEN) -> Backup:
    return backup(pg_db.engine, pg_db.tools(), pg_db.name, directory, taken_at=at)


def do_restore(pg_db: PgTestDatabase, made: Backup, into: str) -> None:
    server = pg_db.server()
    try:
        restore(pg_db.tools(), made.manifest, admin=server, into=into)
    finally:
        server.dispose()


def fingerprint(engine: Engine) -> dict[str, str]:
    """Empreinte du contenu de chaque table contractuelle et chaînée."""
    out: dict[str, str] = {}
    with engine.connect() as connection:
        tables = connection.execute(
            text(
                "SELECT DISTINCT table_name FROM information_schema.columns WHERE table_schema = 'tia' "
                "AND column_name IN ('payload_sha256', 'hash') ORDER BY table_name"
            )
        ).scalars()
        for table in list(tables):
            # La vue expurgée du registre (droits de tia_ui) expose les colonnes de la chaîne : comparée sur ``hash``.
            column = "payload_sha256" if table not in {"document_registry", "loss_budget_journal", "audit_events",
                                                       "checkpoint_log", r.UI_REGISTRY_VIEW} else "hash"  # fmt: skip
            out[table] = connection.execute(
                text(f"SELECT md5(coalesce(string_agg({column}, ',' ORDER BY {column}), '')) FROM tia.{table}")  # noqa: S608 - catalogue
            ).scalar_one()
    return out


def populate(pg_db: PgTestDatabase) -> None:
    ContractStore(pg_db.as_role("tia_strategy")).put(intent())
    control = ContractStore(pg_db.as_role("tia_control"))
    for entry in chain(3, "m-" + uuid.uuid4().hex[:8]):
        control.put(entry)
    stream = PgChainedStream(pg_db.as_role("tia_control"), "document_registry", "b" + uuid.uuid4().hex[:10])
    stream.append(lambda _: {"doc": "mandat fictif", "version": 1})


def test_a_restored_backup_reproduces_every_contract_and_chain(
    db: PgTestDatabase, tmp_path: Path, restored: tuple[str, list[Engine]]
) -> None:
    populate(db)
    made = take(db, tmp_path / "backups")
    assert made.sha256 == sha256_file(made.dump) == read_manifest(made.manifest)["sha256"]
    assert read_manifest(made.manifest)["schema_revision"] == "0018"
    name, keep = restored
    do_restore(db, made, name)
    engine = engine_for(db, name, keep)
    report = verify_database(engine, expected_heads=made.heads)
    assert report.ok, report.problems
    assert report.contracts_checked > 0 and report.streams_checked > 0 and report.ledgers_checked > 0
    assert fingerprint(engine) == fingerprint(db.engine)
    assert {"document_registry", "loss_budget_journal", "audit_events", "checkpoint_log"} <= fingerprint(engine).keys()


def test_backups_are_never_overwritten_and_history_is_kept(db: PgTestDatabase, tmp_path: Path) -> None:
    directory = tmp_path / "backups"
    first = take(db, directory)
    with pytest.raises(BackupError, match="jamais écrasée"):
        take(db, directory)
    second = take(db, directory, TAKEN + timedelta(hours=1))
    assert first.dump.exists() and second.dump.exists() and first.dump != second.dump
    assert not list(directory.glob("*.partial"))


def test_a_corrupted_backup_is_refused_before_anything_is_created(
    db: PgTestDatabase, tmp_path: Path, restored: tuple[str, list[Engine]]
) -> None:
    made = take(db, tmp_path / "backups")
    data = bytearray(made.dump.read_bytes())
    data[len(data) // 2] ^= 0xFF
    made.dump.write_bytes(bytes(data))
    name, _ = restored
    with pytest.raises(BackupError, match="empreinte"):
        do_restore(db, made, name)
    with db.engine.connect() as connection:
        assert connection.execute(text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": name}).first() is None


def test_an_interrupted_restore_leaves_no_partial_data(
    db: PgTestDatabase, tmp_path: Path, restored: tuple[str, list[Engine]]
) -> None:
    populate(db)
    made = take(db, tmp_path / "backups")
    truncated = made.dump.read_bytes()
    made.dump.write_bytes(truncated[: len(truncated) * 2 // 3])  # copie coupée en cours de route
    body = read_manifest(made.manifest)
    body["sha256"] = sha256_file(made.dump)  # même si l'empreinte avait été recalculée sur la copie coupée
    made.manifest.write_text(json.dumps(body), encoding="utf-8")
    name, keep = restored
    with pytest.raises(BackupError, match="pg_restore"):
        do_restore(db, made, name)
    with engine_for(db, name, keep).connect() as connection:  # une seule transaction : rien de partiel
        assert connection.execute(text("SELECT count(*) FROM pg_namespace WHERE nspname = 'tia'")).scalar_one() == 0
    with pytest.raises(BackupError, match="existe déjà"):
        do_restore(db, made, name)  # jamais par-dessus une base existante


def test_restoring_an_older_backup_that_resets_the_loss_budget_is_detected(
    db: PgTestDatabase, tmp_path: Path, restored: tuple[str, list[Engine]]
) -> None:
    consumption = PgChainedStream(db.as_role("tia_control"), "loss_budget_journal", "c" + uuid.uuid4().hex[:10])
    consumption.append(lambda _: {"kind": "consumption", "loss_budget_consumed": "10"})
    old = take(db, tmp_path / "backups")  # sauvegarde à 10 USD consommés
    consumption.append(lambda _: {"kind": "consumption", "loss_budget_consumed": "60"})
    consumption.append(lambda _: {"kind": "consumption", "loss_budget_consumed": "95"})
    key = Ed25519PrivateKey.generate()
    keys = {"ckpt-test": key.public_key()}
    head = consumption.checkpoint()
    assert head is not None
    sink = DirectoryCheckpointSink(tmp_path / "offsite", controlled=[tmp_path / "backups"])
    sink.publish(sign_checkpoint(head, stream=consumption.checkpoint_id, taken_at=TAKEN, key=key, key_id="ckpt-test"))
    assert verify_database(db.engine, sinks=[sink], public_keys=keys).checkpoints_verified == 1

    name, keep = restored
    do_restore(db, old, name)  # restauration complète et cohérente d'un état antérieur
    engine = engine_for(db, name, keep)
    local_only = verify_database(engine)
    assert local_only.ok  # limite assumée : la base restaurée est cohérente en elle-même
    report = verify_database(engine, sinks=[sink], public_keys=keys)
    assert not report.ok
    assert any(consumption.checkpoint_id in p and "point de contrôle extérieur" in p for p in report.problems)


def test_a_tampered_contract_is_reported(db: PgTestDatabase) -> None:
    store = ContractStore(db.as_role("tia_strategy"))
    the_intent = intent()
    store.put(the_intent)
    with db.engine.begin() as connection:
        connection.execute(text("ALTER TABLE tia.trade_intents DISABLE TRIGGER USER"))
        connection.execute(
            text("UPDATE tia.trade_intents SET payload = replace(payload, 'XAUUSD', 'EURUSD') WHERE intent_id = :i"),
            {"i": the_intent.intent_id},
        )
        connection.execute(text("ALTER TABLE tia.trade_intents ENABLE TRIGGER USER"))
    try:
        report = verify_database(db.engine)
        assert any("trade_intents" in p and "empreinte" in p for p in report.problems)
    finally:
        with db.engine.begin() as connection:  # remise en état pour les autres tests de la session
            connection.execute(text("ALTER TABLE tia.trade_intents DISABLE TRIGGER USER"))
            connection.execute(text("DELETE FROM tia.trade_intents WHERE intent_id = :i"), {"i": the_intent.intent_id})
            connection.execute(text("ALTER TABLE tia.trade_intents ENABLE TRIGGER USER"))


def test_published_checkpoints_cover_ledgers_and_refuse_a_restored_database(
    db: PgTestDatabase, tmp_path: Path, restored: tuple[str, list[Engine]]
) -> None:
    control = ContractStore(db.as_role("tia_control"))
    mandate_id = "m-" + uuid.uuid4().hex[:8]
    entries = chain(4, mandate_id)
    for entry in entries[:2]:
        control.put(entry)
    old = take(db, tmp_path / "backups")
    for entry in entries[2:]:
        control.put(entry)
    key = Ed25519PrivateKey.generate()
    keys = {"ckpt-test": key.public_key()}
    sink = DirectoryCheckpointSink(tmp_path / "offsite", controlled=[tmp_path / "backups"])
    assert publish_checkpoints(db.engine, [sink], key=key, key_id="ckpt-test", taken_at=TAKEN) >= 1
    assert verify_database(db.engine, sinks=[sink], public_keys=keys).ok

    name, keep = restored
    do_restore(db, old, name)
    engine = engine_for(db, name, keep)
    report = verify_database(engine, sinks=[sink], public_keys=keys)
    assert any(f"ledger:xm-demo-a:{mandate_id}" in p for p in report.problems), report.problems
    with pytest.raises(CheckpointError, match="recul"):  # le dépôt refuse d'enregistrer l'état restauré
        publish_checkpoints(engine, [sink], key=key, key_id="ckpt-test", taken_at=TAKEN + timedelta(hours=1))
