"""Import des registres fichiers du jalon 1.1 vers PostgreSQL : chaîne identique, reprise après interruption, une
seule source de vérité ensuite (jalon 1.2 ; ADR 0033)."""

from __future__ import annotations

import os
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.factories import NOW, mandate
from tests.pg_support import PgTestDatabase
from tests.unit.test_document_registry import KEYS, signed
from traderia.control.registry import RegistryRefusedError, mandate_registry
from traderia.storage.chained_log import ChainedLog, ChainIntegrityError, Checkpoint, MigratedLogError, is_tombstone
from traderia.storage.db.streams import PgChainedStream, import_chained_log

pytestmark = pytest.mark.integration


def target(db: PgTestDatabase) -> PgChainedStream:
    return PgChainedStream(db.as_role("tia_control"), "document_registry", "mandates-" + uuid.uuid4().hex[:8])


def file_registry(path: Path, versions: int) -> None:
    for version in range(1, versions + 1):
        doc = mandate(version=version, supersedes_version=version - 1 if version > 1 else None)
        mandate_registry(path).register(signed(doc), KEYS, now=NOW + timedelta(hours=version))


def test_import_reproduces_the_chain_and_retires_the_file(pg_db: PgTestDatabase, tmp_path: Path) -> None:
    path = tmp_path / "mandates.jsonl"
    file_registry(path, 3)
    file_head = ChainedLog(path).checkpoint()
    stream = target(pg_db)
    result = import_chained_log(path, stream, admin=pg_db.engine, taken_at=NOW + timedelta(days=1))
    assert (result.already_present, result.imported) == (0, 3)
    assert stream.checkpoint() == file_head == result.head  # mêmes empreintes, enregistrement par enregistrement
    with pytest.raises(MigratedLogError):
        mandate_registry(path).entries()  # le fichier n'est plus une source de vérité
    with pytest.raises(MigratedLogError):
        ChainedLog(path, allow_migrated=True).append(lambda _: {"x": 1})
    archived = ChainedLog(path, allow_migrated=True).read()  # relecture d'audit seulement
    assert is_tombstone(archived[-1]) and archived[-2].hash == file_head.hash  # type: ignore[union-attr]
    assert result.proof.tombstone == Checkpoint(archived[-1].seq, archived[-1].hash)
    assert (result.proof.records, result.proof.head) == (3, file_head)
    registry = mandate_registry(stream)
    assert registry.latest("m1-demo").version == 3  # type: ignore[union-attr]
    with pytest.raises(RegistryRefusedError):  # l'anti-rejeu survit à la migration
        registry.register(signed(mandate(version=3, supersedes_version=2)), KEYS, now=NOW + timedelta(days=2))


def test_an_interrupted_import_resumes_without_duplicates(
    pg_db: PgTestDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "mandates.jsonl"
    file_registry(path, 4)
    stream = target(pg_db)
    calls = {"n": 0}
    original = PgChainedStream.append

    def flaky(self: PgChainedStream, build: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 3:
            raise ConnectionError("coupure réseau")
        return original(self, build)

    with monkeypatch.context() as patch:
        patch.setattr(PgChainedStream, "append", flaky)
        with pytest.raises(ConnectionError):
            import_chained_log(path, stream, admin=pg_db.engine, taken_at=NOW)
    assert len(stream.read()) == 2 and not ChainedLog(path).migrated_marker.exists()
    result = import_chained_log(path, stream, admin=pg_db.engine, taken_at=NOW)
    assert (result.already_present, result.imported) == (2, 2)
    assert stream.checkpoint() == result.head
    assert ChainedLog(path, allow_migrated=True).read()[-2].hash == result.head.hash  # type: ignore[union-attr]


def test_import_refuses_a_divergent_target(pg_db: PgTestDatabase, tmp_path: Path) -> None:
    path = tmp_path / "mandates.jsonl"
    file_registry(path, 2)
    stream = target(pg_db)
    stream.append(lambda _: {"autre": "contenu"})
    with pytest.raises(ChainIntegrityError, match="différent"):
        import_chained_log(path, stream, admin=pg_db.engine, taken_at=NOW)
    assert not ChainedLog(path).migrated_marker.exists()


def test_a_tampered_file_is_never_imported(pg_db: PgTestDatabase, tmp_path: Path) -> None:
    path = tmp_path / "mandates.jsonl"
    file_registry(path, 2)
    path.write_text(path.read_text(encoding="utf-8").replace('"version":1', '"version":9'), encoding="utf-8")
    stream = target(pg_db)
    with pytest.raises(ChainIntegrityError):
        import_chained_log(path, stream, admin=pg_db.engine, taken_at=NOW)
    assert stream.read() == []


def test_envelopes_are_reverified_before_any_write_and_the_file_becomes_read_only(
    pg_db: PgTestDatabase, tmp_path: Path
) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: PLC0415

    from traderia.cli.db import _envelope_check  # noqa: PLC0415
    from traderia.core.signing import SignatureError  # noqa: PLC0415

    path = tmp_path / "mandates.jsonl"
    file_registry(path, 2)
    stream = target(pg_db)
    foreign = {"owner-2026": Ed25519PrivateKey.generate().public_key()}
    with pytest.raises(SignatureError):
        import_chained_log(path, stream, admin=pg_db.engine, taken_at=NOW, check=_envelope_check(foreign))
    assert stream.read() == [] and not ChainedLog(path).migrated_marker.exists()
    result = import_chained_log(path, stream, admin=pg_db.engine, taken_at=NOW, check=_envelope_check(KEYS))
    assert result.imported == 2
    assert not os.access(path, os.W_OK)  # conservé en lecture seule
