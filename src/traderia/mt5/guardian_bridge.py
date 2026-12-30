"""Pont de fichiers entre le connecteur et le gardien MQL5 (jalon 1.8.1 ; ADR 0027 ; `docs/contracts/README.md`,
section « Gardien MQL5 »).

- Un jeu de fichiers par compte dans le dossier commun des terminaux : battement de cœur et configuration écrits par
  le connecteur, état écrit par le gardien, verrou écrit par l'un ou l'autre. JSON compact UTF-8, écriture atomique
  (fichier temporaire dans le même dossier, puis renommage) : le gardien ne lit jamais un fichier à moitié écrit.
- Le dossier est toujours injecté : son emplacement réel (``Common\\Files`` du terminal) est l'hypothèse
  ``H-GUARD-01``, relevée en démo. Aucun chemin de terminal n'est codé ici.
- L'empreinte de la configuration est celle des octets exacts du fichier écrit ; le gardien publie celle qu'il
  applique (``GuardianStatus.config_sha256``).
- Le verrou ne fait que monter : ``write_lock`` n'écrit jamais ``NONE`` et ne baisse jamais un niveau. Seul
  ``release_lock`` le retire ou l'abaisse, au vu d'un document de réarmement signé du propriétaire, dont il vérifie
  lui-même la signature (ADR 0008) ; les dates et l'usage unique sont contrôlés avant par l'arrêt d'urgence
  (``traderia.control.kill_switch``), qui appelle cette fonction.
- Évaluation du gardien : au moindre doute (état absent, illisible, d'un ancien protocole, d'un autre compte,
  silencieux, venu du futur, configuration absente ou différente de celle du mandat en vigueur, verrou actif, gardien
  incapable de fermer, numéro magique ou version autres que ceux attendus, position sans stop, battement vu périmé),
  toute nouvelle prise de risque est bloquée. Les sorties ne passent jamais par ici et restent permises.
- Protocole 2 (ADR 0051) : le battement nomme le verrou reconnu (``named_lock``), par les deux textes du fichier, tels
  qu'écrits, jamais réécrits.
- Les messages ne portent ni numéro de compte ni serveur, donc jamais le nom d'un fichier, qui contient le numéro : ils
  nomment sa nature (verrou, état, configuration, battement).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final, Literal, Protocol

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import ValidationError

from traderia.core.contracts import (
    GuardianConfig,
    GuardianRules,
    GuardianStatus,
    Heartbeat,
    LockFile,
    LockSeen,
    Mandate,
    RearmDocument,
    SignedEnvelope,
)
from traderia.core.contracts.base import ContractModel
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.core.signing import SignatureError, open_envelope

COMMON_FILES_HYPOTHESIS: Final = "H-GUARD-01"  # emplacement du dossier commun des terminaux, relevé en démo
STATUS_MAX_AGE_HYPOTHESIS: Final = "H-GUARD-02"  # le gardien écrit chaque seconde ; 10 s de silence = doute
STATUS_MAX_AGE: Final = timedelta(seconds=10)
FUTURE_SKEW: Final = timedelta(seconds=5)
LEVEL_RANK: Final = {KillSwitchLevel.NONE: 0, KillSwitchLevel.PAUSE_ENTRIES: 1, KillSwitchLevel.CLOSE_ALL_AND_LOCK: 2}
LOCK_ATTEMPTS: Final = 10
ASIDE_SUFFIX: Final = ".aside"
_RENAME_REFUSES_EXISTING: Final = sys.platform == "win32"  # ailleurs, ``os.rename`` écrase : lien physique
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


def _label(path: Path) -> str:
    """Nature du fichier, sans son nom : le nom contient le numéro de compte."""
    kind = path.name.removesuffix(".json").rsplit("_", 1)[-1]
    return {"heartbeat": "battement", "lock": "verrou", "guardian": "état du gardien", "config": "configuration"}[kind]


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
    temporary: Path | None = None
    try:
        temporary = _write_temporary(path, data)
        _replace(str(temporary), path)
    except OSError as error:
        raise GuardianFileError(f"écriture impossible ({_label(path)}) : {type(error).__name__}") from error
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _write_temporary(path: Path, data: bytes) -> Path:
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def _encode(model: ContractModel) -> bytes:
    return model.model_dump_json().encode("utf-8")


def _read[M: ContractModel](path: Path, model: type[M]) -> M | None:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise GuardianFileError(f"{_label(path)} illisible : {type(error).__name__}") from error
    try:
        return model.model_validate_json(raw)
    except ValidationError as error:
        if _protocol_of(raw) == 1 and model is not LockFile:
            raise GuardianFileError(f"{_label(path)} d'un ancien protocole (1) : protocole 2 attendu") from error
        raise GuardianFileError(f"{_label(path)} illisible : {error.error_count()} erreur(s) de contrat") from error


def _protocol_of(raw: bytes) -> object:
    try:
        document = json.loads(raw)
    except ValueError:
        return None
    return document.get("protocol") if isinstance(document, dict) else None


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

    def beat(self, state: ConnectorState, kill_level: KillSwitchLevel, lock_seen: LockSeen | None = None) -> Heartbeat:
        """Écrit le battement. ``lock_seen`` : le verrou reconnu (``named_lock``) ; nul, aucun verrou n'est reconnu."""
        heartbeat = Heartbeat(
            login=self.files.login,
            seq=self._seq,
            written_at_utc=self.clock.now(),
            connector_state=state,
            kill_level=kill_level,
            lock_seen=lock_seen,
        )
        _write_atomic(self.files.heartbeat_path, _encode(heartbeat))
        self._seq += 1
        return heartbeat


# La forme que le gardien lit (``ParseUtc``) : un autre texte ferait rejeter tout le battement, qui vieillirait. Seul
# endroit où elle est écrite.
_LOCK_INSTANT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?Z")


def named_lock(files: GuardianFiles, journal: Iterable[tuple[str, str]]) -> LockSeen | None:
    """Le verrou en place dans le fichier, s'il est aussi connu du journal : ses deux textes, tels que sur le disque.

    ``journal`` : les couples (origine, ``since_utc``) que le journal de l'arrêt d'urgence a gardés **tels que lus**.
    Les textes se comparent au caractère près, jamais comme des instants : un même instant écrit autrement, un ancien
    enregistrement sans couple brut, un fichier absent, illisible, d'un autre compte ou d'un autre protocole ne nomment
    aucun verrou, pas plus qu'un instant de forme autre que celle que lit le gardien. Le texte rendu est celui du
    disque, jamais un texte recalculé ; nul reste le sens sûr."""
    try:
        raw = files.lock_path.read_bytes()
        LockFile.model_validate_json(raw)
        document = json.loads(raw)
    except (OSError, ValueError):
        return None
    if document.get("login") != files.login:
        return None
    pair = (document.get("origin"), document.get("since_utc"))
    if not isinstance(pair[1], str) or _LOCK_INSTANT.fullmatch(pair[1]) is None or pair not in set(journal):
        return None
    try:
        return LockSeen(origin=pair[0], since_utc=pair[1])
    except ValidationError:
        return None


class LockStamp(Protocol):
    """Trace qu'un arrêt garde d'un verrou adopté : ses deux textes tels que lus, et l'ordre d'arrêt qui l'a adopté."""

    @property
    def origin_text(self) -> str: ...

    @property
    def since_text(self) -> str: ...

    @property
    def command_id(self) -> object: ...


def lock_namer(
    files: Mapping[str, GuardianFiles], stamps: Callable[[str], Iterable[LockStamp]]
) -> Callable[[str], LockSeen | None]:
    """Fournisseur ``lock_seen`` de la boucle du gardien. ``stamps`` lit le journal durable de l'arrêt d'urgence à
    chaque appel. Un couple porté par deux ordres d'arrêt différents est ambigu : il n'est pas nommé, le gardien garde
    son verrou (sens sûr)."""

    def named(account_ref: str) -> LockSeen | None:
        commands: dict[tuple[str, str], set[object]] = {}
        for stamp in stamps(account_ref):
            commands.setdefault((stamp.origin_text, stamp.since_text), set()).add(stamp.command_id)
        return named_lock(files[account_ref], [pair for pair, ids in commands.items() if len(ids) == 1])

    return named


def _require_folder(files: GuardianFiles) -> None:
    """Sans dossier commun, rien ne dit qu'aucun verrou n'est posé."""
    if not files.directory.is_dir():
        raise GuardianFileError("dossier commun du gardien disparu : verrou inconnu")


def read_lock(files: GuardianFiles) -> LockFile | None:
    lock = _read(files.lock_path, LockFile)
    if lock is None:
        _require_folder(files)
        return None
    _same_account(files, lock.login, "verrou")
    if lock.level is KillSwitchLevel.NONE:
        raise GuardianFileError("verrou illisible : le niveau NONE n'existe pas dans ce fichier")
    return lock


# Borne des deux textes d'un verrou gardés par le journal : celle du battement (``LockSeen``, 40 caractères chacun), pas
# une configuration. Un texte plus long ou hors ASCII imprimable n'est pas gardé : le verrou ne sera jamais reconnu.
LOCK_TEXT_MAX: Final = 40


@dataclass(frozen=True, slots=True)
class LockTexts:
    """L'origine et l'instant du verrou, tels qu'écrits dans le fichier : octet pour octet, jamais reformatés."""

    origin_text: str
    since_text: str


def _kept(text: str) -> bool:
    return 0 < len(text) <= LOCK_TEXT_MAX and all(" " <= character <= "~" for character in text)


def _lock_texts(files: GuardianFiles, lock: LockFile) -> LockTexts | None:
    """Les textes du fichier, seulement s'il porte encore le verrou déjà validé : sinon aucun, jamais un autre."""
    try:
        raw = files.lock_path.read_bytes()
        again = LockFile.model_validate_json(raw)
        document = json.loads(raw)
    except (OSError, ValueError):
        return None
    if again != lock:
        return None
    origin, since = document.get("origin"), document.get("since_utc")
    if not (isinstance(origin, str) and isinstance(since, str) and _kept(origin) and _kept(since)):
        return None
    return LockTexts(origin_text=origin, since_text=since)


def read_lock_texts(files: GuardianFiles) -> tuple[LockFile, LockTexts | None] | None:
    """``read_lock`` et, avec lui, les deux textes du fichier pour le journal de l'arrêt d'urgence.

    Les refus sont ceux de ``read_lock``. Les textes valent ``None`` quand ils ne sont pas sûrs : plus de 40 caractères,
    hors ASCII imprimable, ou fichier changé entre les deux lectures. Le verrou est alors rendu seul et ne sera jamais
    reconnu : le sens sûr. Aucun fichier n'est écrit."""
    lock = read_lock(files)
    if lock is None:
        return None
    return lock, _lock_texts(files, lock)


def write_lock(files: GuardianFiles, lock: LockFile) -> None:
    """Pose ou relève le verrou ; jamais ``NONE``, jamais plus bas que le verrou en place.

    Le gardien écrit le même fichier sans verrou commun avec Python. Un verrou absent est donc créé sans jamais
    écraser ; un verrou présent est d'abord écarté, puis comparé tel qu'il était au moment du renommage. Le verrou
    recouvert reste écarté sur le disque jusqu'à ce que l'arrêt d'urgence l'ait porté à son journal
    (``read_set_aside``, ``forget_set_aside``)."""
    _same_account(files, lock.login, "verrou")
    if lock.level is KillSwitchLevel.NONE:
        raise GuardianFileError("un verrou NONE serait un réarmement : document signé du propriétaire seulement")
    for _ in range(LOCK_ATTEMPTS):
        try:
            current = read_lock(files)
        except GuardianFileError:
            if lock.level is not KillSwitchLevel.CLOSE_ALL_AND_LOCK:
                raise  # le verrou illisible est peut-être plus fort : ne pas l'abaisser sans le savoir
        else:
            if current is None:
                if _create_lock(files, lock):
                    return
                continue  # posé entre-temps : le relire
            _refuse_lowering(lock, current)
        aside = _set_lock_aside(files)
        if aside is None:
            continue
        try:
            _refuse_lowering(lock, _aside_lock(aside))
            created = _create_lock(files, lock)
        except GuardianFileError:
            _put_back(files, aside)
            raise
        if created:
            return
    raise GuardianFileError("verrou remplacé sans cesse : pose abandonnée")


def _refuse_lowering(lock: LockFile, current: LockFile) -> None:
    if LEVEL_RANK[lock.level] < LEVEL_RANK[current.level]:
        raise GuardianFileError("un verrou ne peut pas baisser : réarmement par document signé seulement")


def release_lock(
    files: GuardianFiles,
    *,
    account_ref: str,
    expected: LockFile,
    remaining: LockFile | None,
    authorization: SignedEnvelope,
    public_keys: Mapping[str, Ed25519PublicKey],
) -> None:
    """Retire le verrou ``expected`` et laisse ``remaining`` (arrêt plus faible encore actif) à sa place.

    Même protection que ``write_lock`` : le fichier est écarté, puis relu. Si ce n'est pas celui que le propriétaire a
    visé, il est remis et la levée est refusée."""
    try:
        document = open_envelope(authorization, RearmDocument, public_keys).document
    except SignatureError as error:
        raise GuardianFileError(f"levée du verrou refusée : {error}") from error
    if account_ref not in document.account_refs or document.lock_level is not expected.level:
        raise GuardianFileError("levée du verrou refusée : le document vise un autre compte ou un autre niveau")
    aside = _set_lock_aside(files)
    if aside is None:
        raise GuardianFileError("levée du verrou refusée : verrou absent")
    if _aside_lock(aside) != expected:
        _put_back(files, aside)
        raise GuardianFileError("levée du verrou refusée : verrou remplacé entre-temps")
    if remaining is not None:
        _create_lock(files, remaining)  # un verrou posé entre-temps par le gardien reste en place
    _delete(aside)


def _rename(source: Path, target: Path) -> None:
    _replace(str(source), target)


def _move_new(source: Path, target: Path, attempts: int = 20) -> bool:
    """Déplace sans jamais écraser : ``False`` si ``target`` existe. Reprises si un fichier est tenu (Windows)."""
    for attempt in range(attempts):
        try:
            if _RENAME_REFUSES_EXISTING:
                os.rename(source, target)
            else:
                os.link(source, target)
                with suppress(OSError):  # le verrou est posé ; un nom resté en double est nettoyé ou repris plus tard
                    os.unlink(source)
            return True
        except FileExistsError:
            return False
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05)
    return False


def _create_lock(files: GuardianFiles, lock: LockFile) -> bool:
    temporary: Path | None = None
    try:
        temporary = _write_temporary(files.lock_path, _encode(lock))
        return _move_new(temporary, files.lock_path)
    except OSError as error:
        raise GuardianFileError(f"écriture impossible (verrou) : {type(error).__name__}") from error
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)


def _new_aside(files: GuardianFiles) -> Path:
    return files.directory / f".{files.lock_path.name}.{uuid7().hex}{ASIDE_SUFFIX}"


def _set_lock_aside(files: GuardianFiles) -> Path | None:
    """Écarte le verrou en place, quel qu'il soit ; ``None`` s'il n'y en a plus. Un seul renommage, vers un nom neuf :
    lier puis supprimer effacerait un verrou que le gardien écrirait entre les deux."""
    aside = _new_aside(files)
    try:
        _rename(files.lock_path, aside)
        return aside
    except FileNotFoundError:
        return None
    except OSError as error:
        raise GuardianFileError(f"verrou impossible à remplacer : {type(error).__name__}") from error


def _put_back(files: GuardianFiles, aside: Path) -> None:
    """Remet le verrou écarté, sauf si un autre a été posé depuis. Dans ce cas, ou en cas d'échec, il reste écarté :
    l'arrêt d'urgence le compte et le reprend."""
    with suppress(OSError):
        _move_new(aside, files.lock_path)


def _aside_lock(aside: Path) -> LockFile:
    """Verrou écarté. Un contenu illisible est supposé le plus fort, sous une identité stable d'une lecture à l'autre ;
    un fichier impossible à lire maintenant est une erreur."""
    login = int(aside.name.split("_")[1])
    try:
        lock = LockFile.model_validate_json(aside.read_bytes())
        if lock.login == login and lock.level is not KillSwitchLevel.NONE:
            return lock
        modified = aside.stat().st_mtime
    except ValidationError:
        modified = _modified(aside)
    except OSError as error:
        raise GuardianFileError(f"verrou écarté illisible : {type(error).__name__}") from error
    return LockFile(
        login=login,
        level=KillSwitchLevel.CLOSE_ALL_AND_LOCK,
        since_utc=datetime.fromtimestamp(modified, tz=UTC),
        origin="GUARDIAN",
        reason=f"verrou illisible {_token(aside)}",
    )


def _modified(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError as error:
        raise GuardianFileError(f"verrou écarté illisible : {type(error).__name__}") from error


def _token(aside: Path) -> str:
    return aside.name.removesuffix(ASIDE_SUFFIX).rsplit(".", 1)[-1]


def _asides(files: GuardianFiles) -> list[Path]:
    _require_folder(files)
    try:
        return sorted(files.directory.glob(f".{files.lock_path.name}.*{ASIDE_SUFFIX}"))
    except OSError as error:
        raise GuardianFileError(f"dossier du gardien illisible : {type(error).__name__}") from error


def read_set_aside(files: GuardianFiles) -> tuple[tuple[str, LockFile], ...]:
    """Verrous recouverts, ou écartés par une opération interrompue, avec un jeton sans numéro de compte."""
    return tuple((_token(path), _aside_lock(path)) for path in _asides(files))


def forget_set_aside(files: GuardianFiles, token: str) -> None:
    """À appeler seulement quand le journal de l'arrêt d'urgence connaît ce verrou."""
    for path in _asides(files):
        if _token(path) == token:
            _delete(path)


def _delete(aside: Path) -> None:
    """Un fichier tenu un instant reste écarté : le journal le connaît, la prochaine synchronisation l'effacera."""
    with suppress(OSError):
        aside.unlink(missing_ok=True)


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
    expected_magic: int,
    managed_magics: frozenset[int],
    rules: GuardianRules,
    max_age: timedelta = STATUS_MAX_AGE,
) -> GuardianAssessment:
    """Le gardien applique-t-il la configuration du mandat en vigueur, peut-il fermer, et est-ce bien lui ? Échec fermé.

    ``expected_magic`` est celui du connecteur ; ``managed_magics``, ceux des stratégies ; ``rules``, les règles du
    mandat en vigueur (version qualifiée, limite d'âge du battement)."""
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
    problems += _protocol_two_problems(status, expected_magic, managed_magics, rules)
    return GuardianAssessment(not problems, tuple(problems), status)


def _protocol_two_problems(
    status: GuardianStatus, expected_magic: int, managed_magics: frozenset[int], rules: GuardianRules
) -> list[str]:
    """Les refus du protocole 2 (ADR 0051), sans aucune donnée de compte."""
    problems: list[str] = []
    if not status.can_close:
        problems.append(f"le gardien ne peut pas fermer : {', '.join(status.trade_flags.missing())}")
    if status.guardian_magic in managed_magics:
        problems.append("numéro magique du gardien confondu avec celui d'une stratégie")
    elif status.guardian_magic != expected_magic:
        problems.append("numéro magique publié par le gardien différent de celui du connecteur")
    if rules.qualified_ea_version is None:
        problems.append("aucune version du gardien qualifiée par le mandat en vigueur")
    elif status.ea_version != rules.qualified_ea_version:
        problems.append("version du gardien différente de la version qualifiée par le mandat")
    if status.positions_without_stop > 0:
        problems.append("position sans stop vue par le gardien")
    if status.heartbeat_age_seconds > rules.heartbeat_stale_seconds:
        problems.append("battement du connecteur vu périmé par le gardien")
    return problems
