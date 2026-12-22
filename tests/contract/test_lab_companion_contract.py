"""Fichiers compagnons d'un jeu de données (ADR 0053, option B) : champ ``companion_files`` du
``DatasetDescriptor`` (contrat 1 -> 2), compris dans l'empreinte du contenu, sous la seule racine ``server_times/``.

Ces tests figent trois garanties : sans compagnon, l'empreinte et la relecture d'un ancien descripteur ne changent pas
d'un octet ; avec un compagnon, l'empreinte le nomme sous un préfixe qu'aucun chemin de ``files`` ne peut porter ; un
chemin de compagnon ne sort jamais de ``server_times/``."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from pydantic import ValidationError

from tests.contract.test_lab_contracts import FILES, dataset
from traderia.core.contracts.lab import DatasetDescriptor, DatasetFile, dataset_content_digest

COMPANION = {"path": "server_times/XAUUSD_M1.parquet", "sha256": "c" * 64, "rows": 10, "size_bytes": 500}


def built(files: Any) -> tuple[DatasetFile, ...]:
    return tuple(DatasetFile.model_validate(f) for f in files)


def with_companions(*companions: dict[str, Any], **changes: Any) -> DatasetDescriptor:
    """Descripteur dont l'empreinte est calculée sur ``files`` et sur les compagnons donnés."""
    digest = dataset_content_digest(built(FILES), companions=built(companions))
    return dataset(companion_files=list(companions), content_sha256=changes.pop("content_sha256", digest), **changes)


def test_the_descriptor_moves_to_version_2_with_the_new_field() -> None:
    assert DatasetDescriptor.CONTRACT_VERSION == 2
    assert "companion_files" in DatasetDescriptor.model_json_schema()["properties"]
    assert dataset().companion_files == ()  # facultatif, vide par défaut


def test_an_empty_companion_list_is_written_in_the_serialised_form() -> None:
    """Forme approuvée de l'ADR 0053 : ``companion_files`` est écrit même vide (``[]``), pas omis comme le champ de
    l'ADR 0047. Le lecteur de version 1 refuse donc tout ``dataset.json`` écrit après le changement."""
    current = dataset()
    assert current.model_dump(mode="json")["companion_files"] == []
    assert '"companion_files":[]' in current.model_dump_json()


def test_without_companions_the_digest_is_the_one_computed_before_the_change() -> None:
    """Rien ne s'ajoute à la liste triée (ni en-tête, ni séparateur, ni compte) : mêmes octets qu'avant."""
    files = built(FILES)
    legacy = hashlib.sha256("".join(sorted(f"{f.path}\t{f.sha256}\n" for f in files)).encode("utf-8")).hexdigest()
    assert dataset_content_digest(files) == legacy
    assert dataset_content_digest(files, companions=()) == legacy
    assert dataset().content_sha256 == legacy


def test_a_companion_joins_the_sorted_lines_under_a_fixed_prefix() -> None:
    files, companions = built(FILES), built([COMPANION])
    lines = [f"{f.path}\t{f.sha256}\n" for f in files] + [f"companion:{COMPANION['path']}\t{COMPANION['sha256']}\n"]
    expected = hashlib.sha256("".join(sorted(lines)).encode("utf-8")).hexdigest()
    assert dataset_content_digest(files, companions=companions) == expected
    assert expected != dataset_content_digest(files)  # un compagnon change l'identité du contenu


def test_no_data_path_can_carry_the_companion_prefix() -> None:
    """La garantie tient au seul motif de ``DatasetFile.path`` : « : » refusé, donc aucune collision possible."""
    for path in ("companion:server_times/x.parquet", "data:x", "a\tb", "a\nb"):
        with pytest.raises(ValidationError):
            DatasetFile.model_validate({**COMPANION, "path": path})


def test_a_descriptor_with_a_companion_is_coherent_and_keeps_row_count_on_the_data_files() -> None:
    descriptor = with_companions(COMPANION)
    assert [f.path for f in descriptor.companion_files] == [COMPANION["path"]]
    assert descriptor.row_count == sum(f.rows for f in built(FILES))  # les lignes du compagnon n'y entrent pas


def test_the_validator_recomputes_the_digest_over_both_lists() -> None:
    with pytest.raises(ValidationError, match="content_sha256"):
        with_companions(COMPANION, content_sha256=dataset_content_digest(built(FILES)))  # compagnon oublié
    with pytest.raises(ValidationError, match="content_sha256"):
        dataset(companion_files=[COMPANION])  # empreinte de ``files`` seul, compagnon listé


def test_a_companion_listed_twice_is_refused() -> None:
    with pytest.raises(ValidationError, match="fichier en double"):
        with_companions(COMPANION, {**COMPANION, "sha256": "d" * 64})


@pytest.mark.parametrize(
    "path",
    [
        "data/bars/x.parquet",
        "dataset.json",
        "quality.json",
        "other/x.parquet",
        "server_times",
        "server_times/",
        "server_timesx/x.parquet",
    ],
)
def test_a_companion_stays_under_server_times(path: str) -> None:
    """Racine unique et fermée : ``data/``, ``dataset.json`` et ``quality.json`` sont exclus par construction."""
    with pytest.raises(ValidationError, match="server_times"):
        with_companions({**COMPANION, "path": path})


def test_a_descriptor_written_before_the_change_reads_back_unchanged() -> None:
    """Un ``dataset.json`` sans le champ se relit avec ``companion_files == ()`` et la même empreinte."""
    current = dataset()
    payload = json.loads(current.model_dump_json())
    payload.pop("companion_files", None)
    older = DatasetDescriptor.model_validate_json(json.dumps(payload))
    assert older == current
    assert older.content_sha256 == current.content_sha256
