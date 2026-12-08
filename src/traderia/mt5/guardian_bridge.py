"""Pont de fichiers entre le connecteur et le gardien MQL5 (jalon 1.8.1 ; ADR 0027 ; `docs/contracts/README.md`,
section « Gardien MQL5 »).

- Un jeu de fichiers par compte dans le dossier commun des terminaux : battement de cœur et configuration écrits par
  le connecteur, état écrit par le gardien, verrou écrit par l'un ou l'autre. JSON compact UTF-8, écriture atomique
  (fichier temporaire dans le même dossier, puis renommage) : le gardien ne lit jamais un fichier à moitié écrit.
- Le dossier est toujours injecté : son emplacement réel (``Common\\Files`` du terminal) est l'hypothèse
  ``H-GUARD-01``, relevée en démo. Aucun chemin de terminal n'est codé ici.
- L'empreinte de la configuration est celle des octets exacts du fichier écrit ; le gardien publie celle qu'il
  applique (``GuardianStatus.config_sha256``).
- Le verrou ne fait que monter : ce module n'écrit jamais ``NONE``, ne baisse jamais un niveau et ne retire jamais le
  fichier. Le réarmement passe par un document signé du propriétaire (ADR 0008), hors de ce module.
- Évaluation du gardien : au moindre doute (état absent, illisible, d'un autre compte, silencieux, venu du futur,
  configuration absente ou différente de celle du mandat en vigueur, verrou actif), toute nouvelle prise de risque est
  bloquée. Les sorties ne passent jamais par ici et restent permises.
- Les messages ne portent ni numéro de compte ni serveur ; seul le nom des fichiers, imposé par le protocole, contient
  le numéro.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final, Literal

from pydantic import ValidationError

from traderia.core.contracts import GuardianConfig, GuardianStatus, Heartbeat, LockFile, Mandate
from traderia.core.contracts.base import ContractModel
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.core.ports import Clock

COMMON_FILES_HYPOTHESIS: Final = "H-GUARD-01"  # emplacement du dossier commun des terminaux, relevé en démo
STATUS_MAX_AGE_HYPOTHESIS: Final = "H-GUARD-02"  # le gardien écrit chaque seconde ; 10 s de silence = doute
STATUS_MAX_AGE: Final = timedelta(seconds=10)
FUTURE_SKEW: Final = timedelta(seconds=5)
LEVEL_RANK: Final = {KillSwitchLevel.NONE: 0, KillSwitchLevel.PAUSE_ENTRIES: 1, KillSwitchLevel.CLOSE_ALL_AND_LOCK: 2}
ConnectorState = Literal["STARTING", "CONNECTED", "DEGRADED", "PAUSED", "STOPPING"]


class GuardianFileError(Exception):
    """Fichier du protocole du gardien absent du bon dossier, illisible, d'un autre compte, ou écriture refusée."""


@dataclass(frozen=True, slots=True)
class GuardianFiles:
    directory: Path
    login: int

    def __post_init__(self) -> None:
        if not self.directory.is_dir():
            raise GuardianFileError(f"dossier commun du gardien introuvable ({COMMON_FILES_HYPOTHESIS})")

    def _path(self, kind: str) -> Path:
        return self.directory / f"traderia_{self.login}_{kind}.json"

    @property
    def heartbeat_path(self) -> Path:
        return self._path("heartbeat")

    @property
    def lock_path(self) -> Path:
        return self._path("lock")

    @property
    def status_path(self) -> Path:
        return self._path("guardian")

    @property
    def config_path(self) -> Path:
        return self._path("config")


def _replace(source: str, target: Path, attempts: int = 20) -> None:
    """``os.replace`` avec reprises : sous Windows, un antivirus ou le gardien peut tenir la cible un instant."""
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05)


def _write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _replace(tmp, path)
    except OSError as error:
        raise GuardianFileError(f"écriture de {path.name} impossible : {type(error).__name__}") from error
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _encode(model: ContractModel) -> bytes:
    return model.model_dump_json().encode("utf-8")


def _read[M: ContractModel](path: Path, model: type[M]) -> M | None:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise GuardianFileError(f"{path.name} illisible : {type(error).__name__}") from error
    try:
        return model.model_validate_json(raw)
    except ValidationError as error:
        raise GuardianFileError(f"{path.name} illisible : {error.error_count()} erreur(s) de contrat") from error


def _same_account(files: GuardianFiles, login: int, what: str) -> None:
    if login != files.login:
        raise GuardianFileError(f"{what} d'un autre compte")


def guardian_config(
    mandate: Mandate, *, login: int, envelope_sha256: str, managed_magics: tuple[int, ...], now: datetime
) -> GuardianConfig:
    """Configuration du gardien tirée du mandat signé en vigueur (ADR 0027)."""
    return GuardianConfig(
        login=login,
        mandate_id=mandate.mandate_id,
        mandate_version=mandate.version,
        mandate_envelope_sha256=envelope_sha256,
        written_at_utc=now,
        rules=mandate.guardian,
        managed_magics=managed_magics,
    )


def write_config(files: GuardianFiles, config: GuardianConfig) -> str:
    """Écrit la configuration et rend l'empreinte SHA-256 des octets écrits."""
    _same_account(files, config.login, "configuration")
    data = _encode(config)
    _write_atomic(files.config_path, data)
    return hashlib.sha256(data).hexdigest()


@dataclass
class HeartbeatWriter:
    files: GuardianFiles
    clock: Clock
    _seq: int = field(default=0, init=False)

    def beat(self, state: ConnectorState, kill_level: KillSwitchLevel) -> Heartbeat:
        heartbeat = Heartbeat(
            login=self.files.login,
            seq=self._seq,
            written_at_utc=self.clock.now(),
            connector_state=state,
            kill_level=kill_level,
        )
        _write_atomic(self.files.heartbeat_path, _encode(heartbeat))
        self._seq += 1
        return heartbeat


def read_lock(files: GuardianFiles) -> LockFile | None:
    lock = _read(files.lock_path, LockFile)
    if lock is not None:
        _same_account(files, lock.login, "verrou")
    return lock


def write_lock(files: GuardianFiles, lock: LockFile) -> None:
    """Pose ou relève le verrou ; jamais ``NONE``, jamais plus bas que le verrou en place."""
    _same_account(files, lock.login, "verrou")
    if lock.level is KillSwitchLevel.NONE:
        raise GuardianFileError("un verrou NONE serait un réarmement : document signé du propriétaire seulement")
    current = read_lock(files)
    if current is not None and LEVEL_RANK[lock.level] < LEVEL_RANK[current.level]:
        raise GuardianFileError("un verrou ne peut pas baisser : réarmement par document signé seulement")
    _write_atomic(files.lock_path, _encode(lock))


def read_status(files: GuardianFiles) -> GuardianStatus | None:
    status = _read(files.status_path, GuardianStatus)
    if status is not None:
        _same_account(files, status.login, "état du gardien")
    return status


@dataclass(frozen=True, slots=True)
class GuardianAssessment:
    allows_new_risk: bool
    problems: tuple[str, ...]
    status: GuardianStatus | None


def assess_guardian(
    files: GuardianFiles,
    *,
    expected_config_sha256: str,
    now: datetime,
    max_age: timedelta = STATUS_MAX_AGE,
) -> GuardianAssessment:
    """Le gardien applique-t-il, en ce moment, la configuration du mandat en vigueur ? Échec fermé."""
    if now.tzinfo is None or now.utcoffset() != timedelta(0):
        raise GuardianFileError("instant UTC à fuseau explicite attendu")
    try:
        status = read_status(files)
        modified = files.status_path.stat().st_mtime if status is not None else None
    except (GuardianFileError, OSError) as error:
        return GuardianAssessment(False, (str(error),), None)
    if status is None or modified is None:
        return GuardianAssessment(False, ("état du gardien absent",), None)
    problems: list[str] = []
    written = datetime.fromtimestamp(modified, tz=UTC)
    if written > now + FUTURE_SKEW:
        problems.append("état du gardien daté du futur : horloge douteuse")
    elif now - written > max_age:
        problems.append(
            f"gardien silencieux depuis plus de {int(max_age.total_seconds())} s ({STATUS_MAX_AGE_HYPOTHESIS})"
        )
    if status.config_sha256 is None:
        problems.append("aucune configuration appliquée par le gardien")
    elif status.config_sha256 != expected_config_sha256:
        problems.append("configuration appliquée différente de celle du mandat en vigueur")
    if status.lock_state is not KillSwitchLevel.NONE:
        problems.append(f"verrou actif côté gardien : {status.lock_state.value}")
    return GuardianAssessment(not problems, tuple(problems), status)
