"""Reproductibilité d'un essai (jalon 2.2) : empreintes du code, des données, de la configuration, de la graine et de
l'environnement (``ReproducibilityRecord``), puis vérification du rejeu (``ReplayCheck``).

Un rejeu relit seulement les contenus exposés par l'exécution d'origine (contrôlé par la base). Il vérifie la
reproductibilité, rien d'autre : ce n'est jamais une confirmation, une réplication (``ExperimentKind`` ``REPLICATION``
exige un segment jamais ouvert) ni une preuve pour un statut.
"""

from __future__ import annotations

import hashlib
import platform
import subprocess
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final
from uuid import UUID

from traderia.core.contracts.lab import ExperimentResult, ExperimentSpec, ReproducibilityRecord

from .canonical import spec_digest, unsigned_canonical_value, unsigned_sha256
from .errors import LabRegistryError
from .records import ReplayCheck

RESULT_IDENTITY_FIELDS: Final = frozenset(
    {"result_id", "completed_at", "reproducibility", "supersedes_result_id", "analysis", "notes", "artifacts"}
)
"""Champs exclus de l'empreinte d'un résultat : identité, dates, environnement et texte libre. Les nombres, la décision,
les estimations et les scénarios de coûts doivent être identiques au rejeu."""


@dataclass(frozen=True, slots=True)
class CodeState:
    commit: str
    dirty: bool


def git_state(repository: Path) -> CodeState:
    """Commit courant et état de l'arbre de travail (un arbre modifié rend le résultat non reproductible)."""

    def git(*args: str) -> str:
        completed = subprocess.run(  # noqa: S603 - arguments fixes, sans entrée externe
            ["git", "-C", str(repository), *args],  # noqa: S607 - git du poste
            capture_output=True,
            text=True,
            check=True,
        )
        return completed.stdout.strip()

    return CodeState(commit=git("rev-parse", "HEAD"), dirty=bool(git("status", "--porcelain")))


def environment_digest(lock_file: Path, python_version: str, platform_name: str) -> str:
    """Verrou des dépendances (``uv.lock``), version de Python et plateforme."""
    lock = hashlib.sha256(lock_file.read_bytes()).hexdigest()
    return unsigned_sha256({"uv_lock_sha256": lock, "python": python_version, "platform": platform_name})


def config_digest(config: Mapping[str, Any]) -> str:
    return unsigned_sha256(dict(config))


def reproducibility_record(
    spec: ExperimentSpec,
    *,
    repository: Path,
    config: Mapping[str, Any],
    dataset_sha256s: Iterable[str],
) -> ReproducibilityRecord:
    """Empreintes d'une exécution de ``spec`` sur ce poste."""
    code = git_state(repository)
    python_version = platform.python_version()
    platform_name = platform.platform(terse=True)[:120]
    return ReproducibilityRecord(
        spec_sha256=spec.spec_sha256 or spec_digest(spec),
        code_ref=code.commit,
        code_dirty=code.dirty,
        config_sha256=config_digest(config),
        dataset_sha256s=tuple(sorted(set(dataset_sha256s))),
        seed=spec.seed,
        environment_sha256=environment_digest(repository / "uv.lock", python_version, platform_name),
        python_version=python_version,
        platform=platform_name or sys.platform,
    )


def result_fingerprint(result: ExperimentResult) -> str:
    document = unsigned_canonical_value(result)
    for field in RESULT_IDENTITY_FIELDS:
        document.pop(field, None)
    return unsigned_sha256(document)


def _differences(original: ExperimentResult, replayed: ExperimentResult) -> tuple[str, ...]:
    left, right = unsigned_canonical_value(original), unsigned_canonical_value(replayed)
    keys = sorted((set(left) | set(right)) - RESULT_IDENTITY_FIELDS)
    return tuple(
        f"{key} : {left.get(key)!r} -> {right.get(key)!r}"[:300] for key in keys if left.get(key) != right.get(key)
    )


def replay_check(
    original: ExperimentResult,
    replayed: ExperimentResult,
    *,
    check_id: UUID,
    checked_at: datetime,
) -> ReplayCheck:
    """Compare un résultat rejoué à l'original. Le rejeu doit porter la même spécification, la même graine et les mêmes
    contenus de données que l'original ; seules les empreintes d'environnement peuvent différer (elles sont
    consignées)."""
    if original.reproducibility is None or replayed.reproducibility is None:
        raise LabRegistryError("un rejeu compare deux essais exécutés")
    source, replay = original.reproducibility, replayed.reproducibility
    if (replay.spec_sha256, replay.seed) != (source.spec_sha256, source.seed):
        raise LabRegistryError("rejeu : spécification ou graine différente")
    if not set(replay.dataset_sha256s) <= set(source.dataset_sha256s):
        raise LabRegistryError("rejeu : contenus de données absents de l'essai d'origine")
    expected, actual = result_fingerprint(original), result_fingerprint(replayed)
    return ReplayCheck(
        check_id=check_id,
        result_id=original.result_id,
        checked_at=checked_at,
        expected_sha256=expected,
        actual_sha256=actual,
        matched=expected == actual,
        replay=replay,
        differences=() if expected == actual else _differences(original, replayed),
    )
