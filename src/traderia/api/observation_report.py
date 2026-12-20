"""Rapport d'observation du compte de démo A (D11), lu hors du dépôt et raccordé à l'interface (RACCORD-A).

Le lanceur (``ops/windows/observation-launch.ps1``) laisse deux fichiers : le rapport JSON (sortie standard de
``traderia.mt5.observation_launch``) et son issue, ``<rapport>.issue.json`` (« terminé » avec le code de sortie,
« interrompu » ou « refusé »). Ce module les relit **sans rien écrire, sans base, sans MetaTrader5** : l'API n'importe
pas ``traderia.mt5`` (contrat ``import-linter``), elle revalide le format elle-même, par une liste de clés fermée.

- **Réglage local non versionné** : ``config/ui/d11.local.yaml`` (ignoré par git, comme le fichier des comptes) nomme le
  rapport (``report_path``) et, en option, un fichier d'empreintes attendues au format ``sha256sum``
  (``checksums_path``). Fichier absent : « non déployé » ; fichier invalide : l'API refuse de démarrer, sans citer le
  chemin.
- **Lecture** : chaque fichier est lu une seule fois, en octets, avec une taille bornée ; l'empreinte SHA-256 se
  calcule sur ces octets, qui sont ensuite analysés (aucun écart possible entre ce qui est haché et ce qui est lu).
- **Preuve d'exécution** : seule une issue « terminé » dont le code de sortie correspond au résultat (0 pour
  « observé », 1 pour « refus ») prouve le rapport. Issue absente ou illisible : « preuve absente », aucun niveau ;
  issue au JSON valide mais hors format : refus ``ISSUE_INVALID``.
  Incohérence, ou empreinte attendue absente, en double ou différente : refus, jamais « observé ».
- **JSON strict** : une clé en double et les constantes ``NaN``, ``Infinity`` et ``-Infinity`` sont refusées ; les
  types sont exacts (aucun booléen à la place d'un entier) ; ``data_origin`` ne prend qu'une valeur connue.
- **Horodatage** : l'heure de fin de l'issue ; l'âge se compte depuis elle sur l'horloge injectée.
- **Montant** : aucun. Le rapport ne porte que des booléens (``attached``, ``account_checked``, ``balance_read``) ; une
  clé hors de la liste fermée (``balance``, ``equity``…) refuse le rapport entier. Le build et le code d'erreur du
  terminal sont des clés admises, jamais recopiées dans la réponse.
- **Journaux** : des codes seulement, jamais un chemin, un nom de fichier ni un contenu.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from traderia.api.schemas import (
    ACCOUNT_A_LABEL,
    AMOUNT_NOT_AVAILABLE,
    HISTORICAL_LABEL,
    Availability,
    ChecksumCheck,
    ObservationIssueView,
    ObservationLevel,
    ObservationProof,
    ObservationReadView,
    ObservationRefusal,
    ObservationResponse,
    ObservationResult,
    ResponseMeta,
    Source,
)
from traderia.config.loading import ConfigError, read_yaml
from traderia.core.contracts.enums import DEMO_EXECUTION_ORIGINS, DataOrigin
from traderia.observability.logging import get_logger

log = get_logger("traderia.api")

DEFAULT_OBSERVATION_SETTINGS_PATH: Final = Path("config/ui/d11.local.yaml")
SOURCE_NAME: Final = "rapport d'observation local (D11)"
MAX_FILE_BYTES: Final = 65_536
MAX_CHECKSUMS_BYTES: Final = 1_048_576
FUTURE_TOLERANCE: Final = timedelta(seconds=60)
ALLOWED_REPORT_ORIGINS: Final = DEMO_EXECUTION_ORIGINS
OBSERVED_CONTROLS: Final = "contrôles 1 à 6 du texte n° 2 satisfaits au rattachement"
SYMBOLS_NOT_READ: Final = "non lus : leur relevé demande un second feu vert"
_REQUIRED_KEYS: Final = frozenset({"report_path"})
_OPTIONAL_KEYS: Final = frozenset({"checksums_path"})
_SAFE_NAME: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,150}$")
_ACCOUNT_NUMBER_LIKE: Final = re.compile(r"\d{5,}")
_CHECKSUM_LINE: Final = re.compile(r"^([0-9a-fA-F]{64}) [ *](.+)$")

__all__ = [
    "ACCOUNT_A_LABEL",
    "ALLOWED_REPORT_ORIGINS",
    "AMOUNT_NOT_AVAILABLE",
    "DEFAULT_OBSERVATION_SETTINGS_PATH",
    "HISTORICAL_LABEL",
    "MAX_FILE_BYTES",
    "ObservationReader",
    "ObservationReportReader",
    "ObservationSettings",
    "issue_path_for",
    "load_observation_settings",
    "observation_response",
]


# --- réglage local ------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ObservationSettings:
    report_path: Path
    checksums_path: Path | None = None


def _path(settings: Path, data: dict[str, object], key: str) -> Path:
    value = data[key]
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{settings} : {key} doit être un chemin non vide")
    return Path(value)


def load_observation_settings(path: Path = DEFAULT_OBSERVATION_SETTINGS_PATH) -> ObservationSettings | None:
    """Réglage local ; ``None`` s'il est absent ; ``ConfigError`` s'il est invalide. Aucun message ne cite un chemin
    lu dans le fichier (il peut nommer le compte Windows)."""
    if not path.exists():
        return None
    data = read_yaml(path)
    keys = set(data)
    if not keys >= _REQUIRED_KEYS or not keys <= _REQUIRED_KEYS | _OPTIONAL_KEYS:
        raise ConfigError(f"{path} : champs attendus report_path et, en option, checksums_path")
    report = _path(path, data, "report_path")
    name = report.name.lower()
    if not name.endswith(".json") or name.endswith(".issue.json"):
        raise ConfigError(f"{path} : report_path doit nommer le rapport .json, pas son issue")
    checksums = None
    if data.get("checksums_path") is not None:
        checksums = _path(path, data, "checksums_path")
    return ObservationSettings(report_path=report, checksums_path=checksums)


def issue_path_for(report: Path) -> Path:
    """Même règle que le lanceur (``[IO.Path]::ChangeExtension($Rapport, '.issue.json')``)."""
    return report.with_suffix(".issue.json")


# --- formats fermés -----------------------------------------------------------------------------------------------


_KNOWN_ORIGINS: Final = frozenset(origin.value for origin in DataOrigin)


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


def _known_origin(value: str | None) -> str | None:
    if value is not None and value not in _KNOWN_ORIGINS:
        raise ValueError("unknown data_origin")  # jamais la valeur : elle ne sort pas du lecteur
    return value


class _Observed(_Strict):
    result: Literal["observé"]
    data_origin: str | None
    account: str
    controls: Literal["contrôles 1 à 6 du texte n° 2 satisfaits au rattachement"]
    trading_rights: str = Field(max_length=80)
    authentication: str = Field(max_length=80)
    account_trade_allowed: bool
    dlls_allowed: bool | None
    terminal_build: int | None = Field(ge=0)
    symbols: Literal["non lus : leur relevé demande un second feu vert"]
    attached: bool
    account_checked: bool
    balance_read: bool

    _origin = field_validator("data_origin")(_known_origin)


class _Refused(_Strict):
    result: Literal["refus"]
    data_origin: str | None
    palier: Literal["poste", "terminal", "compte", "engagements", "historique"] | None
    reasons: list[str] = Field(min_length=1, max_length=20)
    attach_error_code: int | None = None
    attached: bool
    account_checked: bool
    balance_read: bool

    _origin = field_validator("data_origin")(_known_origin)


_OBSERVED_KEYS: Final = frozenset(_Observed.model_fields)
_REFUSED_KEYS: Final = frozenset(_Refused.model_fields)
_REASON: Final = re.compile(r"^[A-Z][A-Z0-9_]{2,47}$")


class _Finished(_Strict):
    issue: Literal["terminé"]
    code_sortie: int
    debut_utc: str
    fin_utc: str
    delai_s: int
    attente_prudentielle_s: int
    debut_attente_utc: str | None
    fin_attente_utc: str | None


class _Interrupted(_Strict):
    issue: Literal["interrompu"]
    code_sortie: None
    debut_utc: str
    fin_utc: str
    delai_s: int
    processus_arretes: int
    non_arretes: int
    lanceur_termine: bool
    attente_prudentielle_s: int
    debut_attente_utc: str | None
    fin_attente_utc: str | None


class _Process(_Strict):
    pid: int
    image: str = Field(max_length=260)


class _LauncherRefused(_Strict):
    issue: Literal["refusé"]
    motif: str = Field(max_length=80)
    verification: str = Field(max_length=80)
    processus: list[_Process] | _Process
    attente_prudentielle_s: int
    debut_attente_utc: str | None
    fin_attente_utc: str | None


class _RefusedError(Exception):
    def __init__(self, reason: ObservationRefusal) -> None:
        super().__init__(reason.value)
        self.reason = reason


class _NonConformingJsonError(ValueError):
    """JSON lisible mais hors du format strict : clé en double, ``NaN``, ``Infinity`` ou ``-Infinity``."""


def _no_duplicate(pairs: list[tuple[str, object]]) -> dict[str, object]:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise _NonConformingJsonError("duplicate key")
    return data


def _no_constant(name: str) -> object:
    raise _NonConformingJsonError(name)


def _strict_json(raw: bytes) -> object:
    """``UnicodeDecodeError`` ou ``JSONDecodeError`` si illisible ; ``_NonConformingJsonError`` si hors format."""
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_no_duplicate, parse_constant=_no_constant)


def _json(raw: bytes) -> object:
    try:
        return _strict_json(raw)
    except _NonConformingJsonError:
        raise _RefusedError(ObservationRefusal.REPORT_INVALID) from None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise _RefusedError(ObservationRefusal.REPORT_NOT_JSON) from None


def _parse_report(raw: bytes) -> _Observed | _Refused:
    data = _json(raw)
    if not isinstance(data, dict):
        raise _RefusedError(ObservationRefusal.REPORT_INVALID)
    result = data.get("result")
    if result not in {"observé", "refus"}:
        raise _RefusedError(ObservationRefusal.REPORT_INVALID)
    keys = _OBSERVED_KEYS if result == "observé" else _REFUSED_KEYS
    if not set(data) <= keys:
        raise _RefusedError(ObservationRefusal.REPORT_UNKNOWN_KEY)  # jamais une valeur : seul le code sort
    try:
        report: _Observed | _Refused = (
            _Observed.model_validate(data) if result == "observé" else _Refused.model_validate(data)
        )
    except ValidationError:
        raise _RefusedError(ObservationRefusal.REPORT_INVALID) from None
    if isinstance(report, _Refused) and not all(_REASON.fullmatch(reason) for reason in report.reasons):
        raise _RefusedError(ObservationRefusal.REPORT_INVALID)
    allowed = {origin.value for origin in ALLOWED_REPORT_ORIGINS}
    if report.data_origin not in allowed and (isinstance(report, _Observed) or report.data_origin is not None):
        raise _RefusedError(ObservationRefusal.REPORT_WRONG_ORIGIN)  # un refus avant le module peut n'en avoir aucune
    if isinstance(report, _Observed) and report.account != ACCOUNT_A_LABEL:
        raise _RefusedError(ObservationRefusal.REPORT_WRONG_ACCOUNT)
    if (report.account_checked and not report.attached) or (report.balance_read and not report.account_checked):
        raise _RefusedError(ObservationRefusal.REPORT_LEVELS_INCONSISTENT)
    if isinstance(report, _Observed) and not (report.attached and report.account_checked):
        raise _RefusedError(ObservationRefusal.REPORT_LEVELS_INCONSISTENT)  # « observé » : palier compte passé
    return report


type _Issue = _Finished | _Interrupted | _LauncherRefused


@dataclass(frozen=True, slots=True)
class _InvalidIssue:
    """Issue au JSON lisible mais hors format : refus ``ISSUE_INVALID``, jamais « preuve absente »."""


INVALID_ISSUE: Final = _InvalidIssue()


def _parse_issue(raw: bytes) -> _Issue | _InvalidIssue | None:
    """Issue lue ; ``None`` si elle est illisible (« preuve absente ») ; ``INVALID_ISSUE`` si elle est hors format."""
    try:
        data = _strict_json(raw)
    except _NonConformingJsonError:
        return INVALID_ISSUE
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return INVALID_ISSUE
    models: dict[str, type[_Finished] | type[_Interrupted] | type[_LauncherRefused]] = {
        "terminé": _Finished,
        "interrompu": _Interrupted,
        "refusé": _LauncherRefused,
    }
    model = models.get(str(data.get("issue")))
    try:
        issue = None if model is None else model.model_validate(data)
    except ValidationError:
        return INVALID_ISSUE
    if issue is None or (
        isinstance(issue, _Finished | _Interrupted) and (_utc(issue.debut_utc) is None or _utc(issue.fin_utc) is None)
    ):
        return INVALID_ISSUE
    return issue


def _utc(text: str | None) -> datetime | None:
    if text is None or not text.endswith("Z"):
        return None
    try:
        at = datetime.fromisoformat(text)
    except ValueError:
        return None
    return at if at.utcoffset() == timedelta(0) else None


# --- lecture --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Raw:
    data: bytes | None = None
    refusal: ObservationRefusal | None = None


def _read_bytes(path: Path, limit: int, missing: ObservationRefusal, too_large: ObservationRefusal) -> _Raw:
    try:
        if not path.is_file():
            return _Raw(refusal=missing)
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
    except OSError:
        unreadable = ObservationRefusal.REPORT_UNREADABLE if missing is ObservationRefusal.REPORT_MISSING else missing
        return _Raw(refusal=unreadable)
    if len(data) > limit:
        return _Raw(refusal=too_large)
    return _Raw(data=data)


def _shown(path: Path) -> str | None:
    name = path.name
    if not _SAFE_NAME.fullmatch(name) or _ACCOUNT_NUMBER_LIKE.search(name):
        return None
    return name


def _expected(path: Path) -> dict[str, str]:
    raw = _read_bytes(
        path, MAX_CHECKSUMS_BYTES, ObservationRefusal.CHECKSUMS_UNREADABLE, ObservationRefusal.CHECKSUMS_UNREADABLE
    )
    if raw.data is None:
        raise _RefusedError(ObservationRefusal.CHECKSUMS_UNREADABLE)
    try:
        text = raw.data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise _RefusedError(ObservationRefusal.CHECKSUMS_UNREADABLE) from None
    expected: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        match = _CHECKSUM_LINE.fullmatch(line.rstrip("\r"))
        if match is None:
            raise _RefusedError(ObservationRefusal.CHECKSUMS_UNREADABLE)
        digest, name = match.group(1).lower(), match.group(2)
        if name in expected:
            raise _RefusedError(ObservationRefusal.CHECKSUMS_DUPLICATE_NAME)
        expected[name] = digest
    return expected


@dataclass(slots=True)
class _Findings:
    refusals: list[ObservationRefusal] = field(default_factory=list)

    def add(self, reason: ObservationRefusal) -> None:
        if reason not in self.refusals:
            self.refusals.append(reason)


def _level(report: _Observed | _Refused) -> ObservationLevel:
    if report.balance_read:
        return ObservationLevel.BALANCE_READ
    if report.account_checked:
        return ObservationLevel.ACCOUNT_CHECKED
    if report.attached:
        return ObservationLevel.ATTACHED
    return ObservationLevel.VALID_JSON


def _read_view(report: _Observed | _Refused, ended: datetime, now: datetime) -> ObservationReadView:
    observed = isinstance(report, _Observed)
    return ObservationReadView(
        result=ObservationResult.OBSERVED if observed else ObservationResult.LAUNCHER_REFUSAL,
        level=_level(report),
        complete=observed and report.attached and report.account_checked and report.balance_read,
        attached=report.attached,
        account_checked=report.account_checked,
        balance_read=report.balance_read,
        account=ACCOUNT_A_LABEL if observed else None,
        launcher_tier=report.palier if isinstance(report, _Refused) else None,
        launcher_reasons=tuple(report.reasons) if isinstance(report, _Refused) else (),
        observed_at=ended,
        age_seconds=max(0, int((now - ended).total_seconds())),
    )


def _issue_view(issue: _Issue) -> ObservationIssueView:
    if isinstance(issue, _LauncherRefused):
        return ObservationIssueView(outcome="refusé", exit_code=None, started_at=None, ended_at=None)
    return ObservationIssueView(
        outcome=issue.issue,
        exit_code=issue.code_sortie,
        started_at=_utc(issue.debut_utc),
        ended_at=_utc(issue.fin_utc),
    )


class ObservationReportReader:
    """Relit le rapport et son issue à chaque appel ; n'écrit rien, ne suit aucun autre chemin que le réglage."""

    def __init__(self, settings: ObservationSettings) -> None:
        self.settings = settings

    def respond(self, meta: ResponseMeta) -> ObservationResponse:
        now = meta.generated_at
        report_path = self.settings.report_path
        issue_path = issue_path_for(report_path)
        raw_report = _read_bytes(
            report_path, MAX_FILE_BYTES, ObservationRefusal.REPORT_MISSING, ObservationRefusal.REPORT_TOO_LARGE
        )
        if raw_report.data is None:
            refusal = raw_report.refusal or ObservationRefusal.REPORT_UNREADABLE
            log.warning("observation_report.unavailable", refusal=refusal.value)
            return ObservationResponse(
                meta=meta,
                availability=Availability.UNAVAILABLE,
                source=Source(name=SOURCE_NAME),
                report_file=_shown(report_path),
                issue_file=_shown(issue_path),
                report_sha256=None,
                issue_sha256=None,
                checksums=ChecksumCheck.NOT_PROVIDED,
                proof=None,
                refusals=(refusal,),
                issue=None,
                read=None,
            )
        findings = _Findings()
        report: _Observed | _Refused | None = None
        try:
            report = _parse_report(raw_report.data)
        except _RefusedError as refused:
            findings.add(refused.reason)
        origin = None if report is None or report.data_origin is None else DataOrigin(report.data_origin)
        raw_issue = _read_bytes(
            issue_path, MAX_FILE_BYTES, ObservationRefusal.REPORT_MISSING, ObservationRefusal.REPORT_TOO_LARGE
        )
        parsed = None if raw_issue.data is None else _parse_issue(raw_issue.data)
        if isinstance(parsed, _InvalidIssue):
            findings.add(ObservationRefusal.ISSUE_INVALID)
        issue = None if isinstance(parsed, _InvalidIssue) else parsed
        report_sha = hashlib.sha256(raw_report.data).hexdigest()
        issue_sha = None if raw_issue.data is None else hashlib.sha256(raw_issue.data).hexdigest()
        checksums = self._checksums(findings, report_path, report_sha, issue_path, issue_sha)
        ended: datetime | None = None
        if issue is not None and report is not None:
            ended = self._coherence(findings, report, issue, now)
        if findings.refusals:
            proof = ObservationProof.REFUSED
        elif issue is None:
            proof = ObservationProof.ABSENT
        else:
            proof = ObservationProof.PROVEN
        read = None
        if proof is ObservationProof.PROVEN and report is not None and ended is not None:
            read = _read_view(report, ended, now)
        log.info(
            "observation_report.read",
            proof=proof.value,
            refusals=[reason.value for reason in findings.refusals],
            checksums=checksums.value,
        )
        return ObservationResponse(
            meta=meta,
            availability=Availability.AVAILABLE,
            source=Source(name=SOURCE_NAME, data_origin=origin),
            report_file=_shown(report_path),
            issue_file=_shown(issue_path),
            report_sha256=report_sha,
            issue_sha256=issue_sha,
            checksums=checksums,
            proof=proof,
            refusals=tuple(findings.refusals),
            issue=None if issue is None else _issue_view(issue),
            read=read,
        )

    def _checksums(
        self, findings: _Findings, report_path: Path, report_sha: str, issue_path: Path, issue_sha: str | None
    ) -> ChecksumCheck:
        if self.settings.checksums_path is None:
            return ChecksumCheck.NOT_PROVIDED
        try:
            expected = _expected(self.settings.checksums_path)
        except _RefusedError as refused:
            findings.add(refused.reason)
            return ChecksumCheck.REFUSED
        status = ChecksumCheck.MATCHED
        checks = [(report_path.name, report_sha)]
        if issue_sha is not None:
            checks.append((issue_path.name, issue_sha))
        for name, actual in checks:
            wanted = expected.get(name)
            if wanted is None:
                findings.add(ObservationRefusal.CHECKSUM_MISSING)
                status = ChecksumCheck.REFUSED
            elif wanted != actual:
                findings.add(ObservationRefusal.CHECKSUM_MISMATCH)
                status = ChecksumCheck.REFUSED
        return status

    @staticmethod
    def _coherence(findings: _Findings, report: _Observed | _Refused, issue: _Issue, now: datetime) -> datetime | None:
        if not isinstance(issue, _Finished):
            findings.add(ObservationRefusal.ISSUE_NOT_FINISHED)
            return None
        expected_code = 0 if isinstance(report, _Observed) else 1
        if issue.code_sortie != expected_code:
            findings.add(ObservationRefusal.EXIT_CODE_MISMATCH)
        started, ended = _utc(issue.debut_utc), _utc(issue.fin_utc)
        if started is None or ended is None or started > ended:
            findings.add(ObservationRefusal.ISSUE_TIMES_INCONSISTENT)
            return None
        if ended - now > FUTURE_TOLERANCE:
            findings.add(ObservationRefusal.ISSUE_IN_FUTURE)
            return None
        return ended


class ObservationReader(Protocol):
    """Lecteur d'observation : un rapport unique (ce module) ou plusieurs passages (``observation_series``)."""

    def respond(self, meta: ResponseMeta) -> ObservationResponse: ...


def observation_response(meta: ResponseMeta, reader: ObservationReader | None) -> ObservationResponse:
    """Réponse de ``GET /api/v1/observation`` ; sans réglage local : « non déployé », rien n'est lu."""
    if reader is None:
        return ObservationResponse(
            meta=meta,
            availability=Availability.NOT_DEPLOYED,
            source=Source(name=SOURCE_NAME),
            report_file=None,
            issue_file=None,
            report_sha256=None,
            issue_sha256=None,
            checksums=ChecksumCheck.NOT_PROVIDED,
            proof=None,
            refusals=(),
            issue=None,
            read=None,
        )
    return reader.respond(meta)
