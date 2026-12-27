"""Catalogue des jeux de données du laboratoire : instantanés immuables, empreintes SHA-256, vérification d'intégrité.

Organisation d'une version : ``<racine>/<dataset_id>/<version>/dataset.json`` (``DatasetDescriptor``),
``quality.json`` (``DataQualityReport``), ``data/`` (Parquet au format de ``traderia.storage.market``) et, pour un
jeu qui en porte, ``server_times/`` (fichiers compagnons, ADR 0053). Une version
enregistrée ne se réécrit jamais : une correction fait une nouvelle version qui cite celle qu'elle remplace. Un contrôle
refait (``recheck_dataset``) ajoute ``quality-<version du contrôle>.json``, qui fait alors foi pour cette version.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Final

import pyarrow as pa
import pyarrow.parquet as pq

from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.lab import COMPANION_ROOT, DataQualityReport, DatasetDescriptor, DatasetFile, DatasetRef
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.lab.research_period import PERIOD_REFUSALS, reaches_sealed_days
from traderia.storage.market import SPECS, MarketStore

from .quality import CHECKER_VERSION, changed_thresholds

DESCRIPTOR: Final = "dataset.json"
QUALITY: Final = "quality.json"
DATA: Final = "data"
SNAPSHOT_FILE: Final = "compact-snapshot.parquet"
_CHUNK: Final = 1 << 20
_DATASET_ID: Final = re.compile(r"[a-z0-9][a-z0-9_.\-]{1,63}")
_VERSION: Final = re.compile(r"\d+\.\d+\.\d+")
# Un jeu HISTO-XM du compte de démo importé avant les contrôles d'import ne se relit plus (conception v1.2, § 3).
_HISTO_ADAPTER: Final = "histo-xm-csv"
_HISTO_CHECKED_SINCE: Final = (1, 3, 0)


class LabDataError(RuntimeError):
    """Erreur de données du laboratoire (format, droits, provenance, catalogue)."""


class IntegrityError(LabDataError):
    """Un fichier ne correspond pas à l'empreinte attendue : les résultats ne seraient plus comparables."""


class DatasetQualityError(LabDataError):
    """Jeu de données sans preuve de qualité valable : rapport absent, illisible, d'un autre contenu, d'une autre
    version du contrôle, établi avec d'autres seuils, ou ``FAIL``."""


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def describe_file(path: Path, root: Path, *, rows: int | None = None) -> DatasetFile:
    """Décrit un fichier relativement à ``root`` ; les lignes d'un Parquet sont lues dans ses métadonnées, celles
    d'un autre fichier comptées (lignes de texte, en-tête compris) si ``rows`` n'est pas donné."""
    if rows is None:
        if path.suffix == ".parquet":
            rows = pq.read_metadata(path).num_rows
        else:
            with path.open("rb") as handle:
                rows = sum(chunk.count(b"\n") for chunk in iter(lambda: handle.read(_CHUNK), b""))
    return DatasetFile(
        path=path.relative_to(root).as_posix(),
        sha256=file_sha256(path),
        rows=rows,
        size_bytes=path.stat().st_size,
    )


def _atomic_write_bytes(target: Path, payload: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name("." + target.name + ".tmp")
    temporary.write_bytes(payload)
    os.replace(temporary, target)


def write_bar_snapshot(data_root: Path, bars: Sequence[Bar], *, ingested_at: datetime) -> list[Path]:
    """Écrit des barres déjà triées et dédoublonnées au format du magasin de marché, un fichier par symbole, unité
    de temps et jour UTC, avec un nom fixe : mêmes barres, même date d'acquisition et même version de pyarrow donnent
    les mêmes octets. ``available_at`` est la clôture de la barre (aucune information future)."""
    spec = SPECS["bars"]
    groups: dict[Path, list[dict[str, object]]] = defaultdict(list)
    for bar in bars:
        directory = data_root.joinpath(
            "bars",
            f"origin={bar.data_origin.value}",
            f"account={bar.account_ref}",
            f"symbol={bar.symbol}",
            f"tf={bar.timeframe}",
            f"date={bar.open_time_utc.date().isoformat()}",
        )
        row = spec.row(bar)
        row.update(data_origin=bar.data_origin.value, available_at=spec.available(bar), ingested_at=ingested_at)
        groups[directory].append(row)
    written = []
    for directory, rows in sorted(groups.items()):
        target = directory / SNAPSHOT_FILE
        if target.exists():
            raise LabDataError(f"instantané déjà écrit : {target}")
        directory.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name("." + target.name + ".tmp")
        pq.write_table(pa.Table.from_pylist(rows, schema=spec.schema), temporary, compression="zstd")
        os.replace(temporary, target)
        written.append(target)
    return written


class DatasetCatalog:
    def __init__(self, root: Path) -> None:
        self.root = root

    def version_dir(self, dataset_id: str, version: str) -> Path:
        if not (_DATASET_ID.fullmatch(dataset_id) and _VERSION.fullmatch(version)):
            raise LabDataError("identifiant ou version de jeu de données invalide")
        return self.root / dataset_id / version

    def data_dir(self, dataset_id: str, version: str) -> Path:
        return self.version_dir(dataset_id, version) / DATA

    def exists(self, dataset_id: str, version: str) -> bool:
        return (self.version_dir(dataset_id, version) / DESCRIPTOR).exists()

    def discard_unregistered(self, dataset_id: str, version: str) -> None:
        """Retire les restes d'une écriture interrompue ; ne touche jamais une version enregistrée."""
        directory = self.version_dir(dataset_id, version)
        if directory.exists() and not (directory / DESCRIPTOR).exists():
            shutil.rmtree(directory)

    def prepare(self, dataset_id: str, version: str) -> Path:
        """Répertoire de données vierge d'une nouvelle version (restes d'une tentative interrompue retirés)."""
        if self.exists(dataset_id, version):
            raise LabDataError(f"version déjà enregistrée : {dataset_id} {version}")
        self.discard_unregistered(dataset_id, version)
        return self.data_dir(dataset_id, version)

    def register(self, descriptor: DatasetDescriptor, report: DataQualityReport) -> None:
        """Enregistre une version après avoir vérifié que ses fichiers sont exactement ceux du descripteur et que le
        rapport porte sur ce contenu. Une version enregistrée n'est jamais remplacée. Un jeu de marché qui
        finit après la période de recherche est refusé, par quelque voie qu'il arrive."""
        if reaches_sealed_days((descriptor.data_origin,), descriptor.period_end):
            raise LabDataError(PERIOD_REFUSALS["SEALED_DAYS"])
        if (report.dataset_id, report.dataset_version, report.content_sha256) != (
            descriptor.dataset_id,
            descriptor.version,
            descriptor.content_sha256,
        ):
            raise LabDataError("le rapport de qualité ne porte pas sur ce contenu")
        if report.data_origin is not descriptor.data_origin:
            raise LabDataError("provenances différentes entre le rapport et le jeu de données")
        directory = self.version_dir(descriptor.dataset_id, descriptor.version)
        if (directory / DESCRIPTOR).exists():
            raise LabDataError(f"version déjà enregistrée : {descriptor.dataset_id} {descriptor.version}")
        problems = self._check_files(directory, descriptor)
        if problems:
            raise IntegrityError("; ".join(problems))
        _atomic_write_bytes(directory / QUALITY, _json(report))
        _atomic_write_bytes(directory / DESCRIPTOR, _json(descriptor))  # écrit en dernier : marque l'enregistrement

    def get(self, dataset_id: str, version: str) -> DatasetDescriptor:
        path = self.version_dir(dataset_id, version) / DESCRIPTOR
        if not path.exists():
            raise LabDataError(f"jeu de données inconnu : {dataset_id} {version}")
        return DatasetDescriptor.model_validate_json(path.read_bytes())

    def _quality_path(self, dataset_id: str, version: str) -> Path:
        """Rapport refait par le contrôle actuel s'il existe, même mauvais ; sinon celui de l'enregistrement."""
        directory = self.version_dir(dataset_id, version)
        current = directory / f"quality-{CHECKER_VERSION}.json"
        return current if os.path.lexists(current) else directory / QUALITY

    def quality(self, dataset_id: str, version: str) -> DataQualityReport:
        return DataQualityReport.model_validate_json(self._quality_path(dataset_id, version).read_bytes())

    def quality_reports(self, descriptor: DatasetDescriptor) -> list[DataQualityReport]:
        """Tous les rapports d'un jeu, celui de l'enregistrement en premier ; refus si un seul n'est pas sûr."""
        directory = self.version_dir(descriptor.dataset_id, descriptor.version)
        paths = [directory / QUALITY, *sorted(directory.glob("quality-*.json"))]
        return [_read_report(path, descriptor) for path in paths]

    def add_quality_report(self, report: DataQualityReport) -> None:
        """Ajoute le rapport d'un contrôle refait. Un rapport existant n'est jamais remplacé."""
        directory = self.version_dir(report.dataset_id, report.dataset_version)
        target = directory / f"quality-{report.checker_version}.json"
        temporary = directory / f".{target.name}.{uuid7()}.tmp"
        temporary.write_bytes(_json(report))
        try:
            os.link(temporary, target)  # échoue si la cible existe, sous Windows comme sous Linux
        except FileExistsError:
            raise DatasetQualityError(f"rapport déjà écrit : {target.name}") from None
        finally:
            temporary.unlink()

    def _require_checked_import(self, dataset_id: str, version: str) -> None:
        """Refuse un jeu ``XM_DEMO`` de l'adaptateur HISTO-XM antérieur aux contrôles d'import. Ni ``get``, ni
        ``entries``, ni ``verify`` ne passent par ici : un jeu refusé reste listé et vérifiable. Ce refus protège d'un
        oubli, pas d'une falsification : ``adapter`` et ``adapter_version`` n'entrent pas dans ``content_sha256``."""
        descriptor = self.get(dataset_id, version)
        if descriptor.adapter != _HISTO_ADAPTER or descriptor.data_origin is not DataOrigin.XM_DEMO:
            return
        if tuple(int(part) for part in descriptor.adapter_version.split(".")) >= _HISTO_CHECKED_SINCE:
            return
        first = ".".join(str(part) for part in _HISTO_CHECKED_SINCE)
        raise LabDataError(
            f"{dataset_id} {version} : importé par {_HISTO_ADAPTER} {descriptor.adapter_version}, sans les contrôles "
            f"d'import ; à réimporter sous une nouvelle version avec l'adaptateur {first} au moins"
        )

    def require_quality(self, ref: DatasetRef) -> DataQualityReport:
        """Rapport de qualité du contenu exact que cite une expérience ; refus s'il manque, ne se lit pas, porte sur
        autre chose, vient d'une autre version du contrôle (``CHECKER_VERSION``), applique d'autres seuils que ceux par
        défaut ou conclut ``FAIL``. Un verdict ``WARN`` passe : ses constats restent dans le rapport. Refus aussi d'un
        jeu importé sans les contrôles d'import."""
        where = f"{ref.dataset_id} {ref.version}"
        report = _read_report(self._quality_path(ref.dataset_id, ref.version), ref)
        if report.checker_version != CHECKER_VERSION:
            raise DatasetQualityError(
                f"{where} : contrôle ancien, à refaire (rapport {report.checker_version}, contrôle {CHECKER_VERSION})"
            )
        if changed := changed_thresholds(report.thresholds):
            raise DatasetQualityError(f"{where} : seuils modifiés ({', '.join(changed)})")
        if report.verdict == "FAIL":
            raise DatasetQualityError(f"{where} : verdict de qualité FAIL")
        self._require_checked_import(ref.dataset_id, ref.version)
        return report

    def entries(self) -> list[DatasetDescriptor]:
        if not self.root.exists():
            return []
        found = [DatasetDescriptor.model_validate_json(p.read_bytes()) for p in self.root.glob(f"*/*/{DESCRIPTOR}")]
        return sorted(found, key=lambda d: (d.dataset_id, tuple(int(x) for x in d.version.split("."))))

    def verify(self, dataset_id: str, version: str) -> list[str]:
        """Recalcule toutes les empreintes ; rend la liste des écarts (vide si l'instantané est intact)."""
        descriptor = self.get(dataset_id, version)
        return self._check_files(self.version_dir(dataset_id, version), descriptor)

    def market_store(self, dataset_id: str, version: str, clock: Clock) -> MarketStore:
        """Lecture par ``MarketStore`` (``as_of`` avec provenances nommées) après vérification d'intégrité ; refus d'un
        jeu importé sans les contrôles d'import."""
        self._require_checked_import(dataset_id, version)
        problems = self.verify(dataset_id, version)
        if problems:
            raise IntegrityError("; ".join(problems))
        return MarketStore(self.data_dir(dataset_id, version), clock)

    @staticmethod
    def _check_files(directory: Path, descriptor: DatasetDescriptor) -> list[str]:
        """Fichiers de ``data/`` (chemins relatifs à ``data/``), puis compagnons de ``server_times/`` (chemins
        relatifs à la version, ADR 0053). Un compagnon présent mais non listé est « inattendu », même pour un jeu
        d'avant l'ADR : la vérification ne s'assouplit jamais."""
        return [
            *_compare(directory / DATA, directory / DATA, descriptor.files),
            *_compare(directory / COMPANION_ROOT, directory, descriptor.companion_files),
        ]


def _compare(folder: Path, base: Path, listed: Iterable[DatasetFile]) -> list[str]:
    """Écarts entre le contenu de ``folder`` et la liste ; les chemins de la liste et des messages sont relatifs à
    ``base`` (``folder`` lui-même pour ``data/``, la version pour les compagnons)."""
    present = {p.relative_to(base).as_posix() for p in folder.rglob("*") if p.is_file()} if folder.exists() else set()
    expected = {item.path: item for item in listed}
    problems = [f"fichier absent : {path}" for path in sorted(set(expected) - present)]
    problems += [f"fichier inattendu : {path}" for path in sorted(present - set(expected))]
    for path in sorted(set(expected) & present):
        target = base / path  # l'empreinte d'abord : un fichier altéré n'est jamais lu
        if (file_sha256(target), target.stat().st_size) != (expected[path].sha256, expected[path].size_bytes):
            problems.append(f"empreinte différente : {path}")
    return problems


def _read_report(path: Path, dataset: DatasetRef | DatasetDescriptor) -> DataQualityReport:
    """Rapport de qualité qui se lit et porte sur ce contenu exact ; refus sinon."""
    where = f"{dataset.dataset_id} {dataset.version}, {path.name}"
    try:
        report = DataQualityReport.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        raise DatasetQualityError(f"{where} : rapport de qualité absent") from None
    except ValueError as error:  # JSON ou contrat invalide, verdict incohérent compris
        raise DatasetQualityError(f"{where} : rapport de qualité illisible") from error
    found = (report.dataset_id, report.dataset_version, report.content_sha256, report.data_origin)
    if found != (dataset.dataset_id, dataset.version, dataset.content_sha256, dataset.data_origin):
        raise DatasetQualityError(f"{where} : le rapport de qualité porte sur un autre contenu")
    return report


def snapshot_files(data_root: Path, written: Iterable[Path]) -> tuple[DatasetFile, ...]:
    return tuple(sorted((describe_file(path, data_root) for path in written), key=lambda f: f.path))


def _json(model: DatasetDescriptor | DataQualityReport) -> bytes:
    return (json.dumps(model.model_dump(mode="json"), ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
