"""Fichiers compagnons dans le catalogue (ADR 0053, option B) : l'importateur HISTO-XM inscrit le
fichier des heures brutes dans ``companion_files``, ``catalog.verify`` le contrôle comme un fichier de données, et un
jeu écrit avant le changement (compagnon présent mais non listé) est refusé, jamais toléré. Données fictives."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from tests.unit.test_lab_data import import_sample as import_csv_sample
from tests.unit.test_lab_data import sample_sources
from tests.unit.test_lab_histo_xm_import import (
    MONDAY,
    NOW,
    SERVER_TIMES,
    import_sample,
    server_lines,
    server_times,
    write_histo,
)
from traderia.core.contracts.lab import DatasetDescriptor, dataset_content_digest
from traderia.core.ports import FixedClock
from traderia.lab.data import DatasetCatalog, IntegrityError

DATASET = "histo-test-m15"


def imported(tmp_path: Path) -> tuple[DatasetCatalog, DatasetDescriptor]:
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, _ = import_sample(catalog, write_histo(tmp_path / "histo", server_lines(MONDAY, 40)))
    return catalog, descriptor


def test_the_importer_lists_the_companion_and_it_enters_the_content_digest(tmp_path: Path) -> None:
    catalog, descriptor = imported(tmp_path)
    assert [f.path for f in descriptor.companion_files] == [SERVER_TIMES]
    assert SERVER_TIMES not in {f.path for f in descriptor.files}  # jamais dans ``data/``
    assert descriptor.companion_files[0].rows == 40
    assert descriptor.row_count == sum(f.rows for f in descriptor.files)  # le compagnon n'y entre pas
    assert descriptor.content_sha256 == dataset_content_digest(descriptor.files, companions=descriptor.companion_files)
    assert descriptor.content_sha256 != dataset_content_digest(descriptor.files)
    assert catalog.verify(DATASET, "1.0.0") == []


def test_the_notes_keep_an_explanation_but_no_longer_the_fingerprint(tmp_path: Path) -> None:
    _, descriptor = imported(tmp_path)
    assert SERVER_TIMES in descriptor.notes  # une phrase d'explication nomme le compagnon
    assert descriptor.companion_files[0].sha256 not in descriptor.notes  # l'empreinte vit dans le champ, pas ici


def test_verify_flags_an_altered_missing_or_unexpected_companion(tmp_path: Path) -> None:
    catalog, _ = imported(tmp_path)
    path = server_times(catalog)
    original = path.read_bytes()
    path.write_bytes(original + b"x")
    assert catalog.verify(DATASET, "1.0.0") == [f"empreinte différente : {SERVER_TIMES}"]
    with pytest.raises(IntegrityError):
        catalog.market_store(DATASET, "1.0.0", FixedClock(NOW))
    path.write_bytes(original)
    stray = path.parent / "stray.parquet"
    stray.write_bytes(b"")
    assert catalog.verify(DATASET, "1.0.0") == ["fichier inattendu : server_times/stray.parquet"]
    stray.unlink()
    path.unlink()
    assert catalog.verify(DATASET, "1.0.0") == [f"fichier absent : {SERVER_TIMES}"]


def test_a_dataset_imported_before_the_change_is_refused_never_tolerated(tmp_path: Path) -> None:
    """Descripteur sans compagnon listé, compagnon présent sur le disque : « fichier inattendu », et le magasin refuse.
    ``verify`` ne s'assouplit jamais pour un ancien jeu : il se réimporte sous une nouvelle version."""
    catalog, descriptor = imported(tmp_path)
    older = descriptor.model_copy(
        update={"companion_files": (), "content_sha256": dataset_content_digest(descriptor.files)}
    )
    payload = json.loads(older.model_dump_json())
    payload.pop("companion_files", None)
    (catalog.version_dir(DATASET, "1.0.0") / "dataset.json").write_text(json.dumps(payload), encoding="utf-8")
    assert catalog.verify(DATASET, "1.0.0") == [f"fichier inattendu : {SERVER_TIMES}"]
    with pytest.raises(IntegrityError, match="inattendu"):
        catalog.market_store(DATASET, "1.0.0", FixedClock(NOW))


def test_register_refuses_a_listed_companion_missing_on_the_disk(tmp_path: Path) -> None:
    """``register`` passe par la même vérification que ``verify`` : le compagnon doit être sur le disque avant
    l'enregistrement. Seule une copie de la version sans son compagnon est enregistrée (autre version, même contenu)."""
    catalog, descriptor = imported(tmp_path)
    report = catalog.quality(DATASET, "1.0.0")
    copy = catalog.version_dir(DATASET, "1.0.1")
    shutil.copytree(catalog.version_dir(DATASET, "1.0.0"), copy)
    for name in ("dataset.json", "quality.json", SERVER_TIMES):
        (copy / name).unlink()
    with pytest.raises(IntegrityError, match=f"fichier absent : {SERVER_TIMES}"):
        catalog.register(
            descriptor.model_copy(update={"version": "1.0.1"}),
            report.model_copy(update={"dataset_version": "1.0.1"}),
        )


def test_a_dataset_without_a_companion_is_unchanged(tmp_path: Path) -> None:
    """Les autres chemins d'import n'écrivent pas de ``server_times/`` : rien à lister, rien à contrôler."""
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, _ = import_csv_sample(tmp_path, catalog, sources=sample_sources(tmp_path))
    assert descriptor.companion_files == ()
    assert descriptor.content_sha256 == dataset_content_digest(descriptor.files)
    assert catalog.verify(descriptor.dataset_id, descriptor.version) == []


def test_the_histo_xm_adapter_version_tells_a_dataset_from_one_admitted_by_an_older_rule(tmp_path: Path) -> None:
    """L'adaptateur de ``import_histo_xm`` change de version avec sa règle d'admission : 1.1.0 pour le fichier compagnon
    (ADR 0053), 1.2.0 pour le symbole déclaré par compte et le manifeste de version 2, 1.3.0 pour les contrôles d'import
    C1 à C7, 1.4.0 pour la règle H1 2.0.0, ce qui sépare les imports ; les autres importateurs gardent leur version
    1.0.0."""
    _, descriptor = imported(tmp_path)
    assert descriptor.adapter_version == "1.4.0"
    catalog = DatasetCatalog(tmp_path / "other")
    other, _ = import_csv_sample(tmp_path, catalog, sources=sample_sources(tmp_path))
    assert other.adapter_version == "1.0.0"
