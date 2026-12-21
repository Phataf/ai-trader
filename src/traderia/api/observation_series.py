"""Observation périodique du compte de démo A : plusieurs passages D11 lus dans un dossier final (OBS-CODE).

La boucle de l'observation périodique fait écrire le lanceur dans ``en-cours``, puis renomme dans le dossier final,
sur le même volume, le rapport d'abord, l'issue en dernier. Ce module relit ce dossier **sans rien écrire, sans base,
sans MetaTrader5**, avec les règles du lecteur D11 (``observation_report``), passage par passage.

- **Réglage local non versionné** : ``config/ui/d11.local.yaml`` nomme soit un rapport unique (``report_path``), soit
  un dossier final (``reports_dir``), avec ``period_minutes`` (entier de 15 à 240, 30 par défaut) et, en option,
  ``checksums_path``. Liste fermée : aucune clé ne lève la règle D11 ; ce module ne lit jamais le réglage de la
  boucle.
- **Noms exacts** : ``obs-a-AAAAMMJJTHHMMSSZ.json`` et ``obs-a-AAAAMMJJTHHMMSSZ.issue.json``. L'horodatage est le
  ``debut_utc`` de l'issue tronqué à la seconde, pour une issue qui le porte (« terminé », « interrompu ») ; une issue
  « refusé » du lanceur n'en porte pas et n'est pas confrontée à son nom. La sortie d'erreur du lanceur
  (``…stderr.txt``) est ignorée sans être ouverte ni comptée ; ``en-cours`` n'est jamais lu ; tout autre nom est compté,
  jamais ouvert.
- **Lecture bornée** : au plus ``MAX_PASSES`` passages, les plus récents par nom ; un dossier de plus de
  ``MAX_DIR_ENTRIES`` entrées est refusé en entier (environ 52 jours à 30 minutes).
- **Archivage** : le sous-dossier ``archives`` (``OBSERVATION_ARCHIVE_DIR``, rempli par l'outil d'archivage du
  propriétaire) est ignoré comme ``en-cours`` : ni lu, ni compté. À partir de ``ARCHIVE_ALERT_ENTRIES`` entrées dans le
  dossier final, hors ces deux sous-dossiers, l'écran annonce « archivage à prévoir », bien avant la limite.
- **Chaque passage jugé seul**. Une heure de fin antérieure à une fin déjà vue parmi les passages lus est refusée
  (``OUT_OF_ORDER``) : l'ordre se juge dans cette fenêtre. Un rapport refusé ne masque pas les autres passages.
- **Paire rapport et issue** (contrat d'écriture v1.3) : l'issue est le marqueur de fin, publiée en dernier. Un rapport
  seul est « publication en cours » tant que son passage, compté depuis l'horodatage de son nom, a au plus
  ``PUBLICATION_GRACE_SECONDS`` ; ses empreintes ne sont alors confrontées que si une ligne l'attend déjà. Au-delà, ou
  nommé dans le futur, c'est une anomalie : « preuve absente », motif ``ISSUE_MISSING``. Jamais « observé ».
- **Dernière observation prouvée** et **dernière tentative** séparées ; une dernière tentative non prouvée signale une
  boucle arrêtée, sans reprise déduite ; au-delà de deux périodes plus ``OBSERVATION_PASS_BOUND_SECONDS``, « en
  retard », sans cause devinée. L'âge se compte depuis ``fin_utc``.
- **Journaux** : codes et compteurs seulement, jamais un chemin, un nom de fichier ni un contenu.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

from traderia.api.observation_report import (
    FUTURE_TOLERANCE,
    MAX_FILE_BYTES,
    SOURCE_NAME,
    ObservationReportReader,
    ObservationSettings,
    _expected,
    _Findings,
    _Finished,
    _Interrupted,
    _InvalidIssue,
    _issue_view,
    _LauncherRefused,
    _Observed,
    _parse_issue,
    _parse_report,
    _read_bytes,
    _read_view,
    _Refused,
    _RefusedError,
    _utc,
    load_observation_settings,
)
from traderia.api.schemas import (
    Availability,
    ChecksumCheck,
    ObservationFreshness,
    ObservationPassStatus,
    ObservationPassView,
    ObservationProof,
    ObservationRefusal,
    ObservationResponse,
    ObservationSeriesView,
    ResponseMeta,
    Source,
)
from traderia.config.loading import ConfigError, read_yaml
from traderia.core.contracts.enums import DataOrigin
from traderia.observability.logging import get_logger

log = get_logger("traderia.api")

DEFAULT_PERIOD_MINUTES: Final = 30
MIN_PERIOD_MINUTES: Final = 15
MAX_PERIOD_MINUTES: Final = 240
# Borne d'un passage, même nom et même valeur que dans ``ops/windows/observation-loop.psm1`` (contrat v1.3).
OBSERVATION_PASS_BOUND_SECONDS: Final = 240
# Délai de publication d'un passage, compté depuis l'horodatage de son nom : la borne d'un passage.
PUBLICATION_GRACE_SECONDS: Final = OBSERVATION_PASS_BOUND_SECONDS
MAX_PASSES: Final = 20
MAX_DIR_ENTRIES = 5_000  # module-level, not Final: lowered by a test
IN_PROGRESS_DIR: Final = "en-cours"
OBSERVATION_ARCHIVE_DIR: Final = "archives"  # même nom pour la boucle et l'outil d'archivage (contrat v1.3)
ARCHIVE_ALERT_ENTRIES = 3_000  # environ 31 jours à 30 minutes ; module-level, not Final: lowered by a test
_IGNORED_DIRS: Final = frozenset({IN_PROGRESS_DIR, OBSERVATION_ARCHIVE_DIR})
_STAMP: Final = r"obs-a-(\d{8}T\d{6}Z)"
_REPORT_NAME: Final = re.compile(rf"^{_STAMP}\.json$")
_ISSUE_NAME: Final = re.compile(rf"^{_STAMP}\.issue\.json$")
_ERROR_OUTPUT_NAME: Final = re.compile(rf"^{_STAMP}\.stderr\.txt$")
_SERIES_KEYS: Final = frozenset({"reports_dir", "period_minutes", "checksums_path"})
# Pour une issue « interrompu », un rapport partiel est attendu : seuls ces motifs en font un refus.
_INTERRUPTED_REFUSALS: Final = frozenset(
    {
        ObservationRefusal.REPORT_UNKNOWN_KEY,
        ObservationRefusal.REPORT_WRONG_ACCOUNT,
        ObservationRefusal.REPORT_WRONG_ORIGIN,
        ObservationRefusal.REPORT_LEVELS_INCONSISTENT,
        ObservationRefusal.REPORT_TOO_LARGE,
        ObservationRefusal.CHECKSUMS_UNREADABLE,
        ObservationRefusal.CHECKSUMS_DUPLICATE_NAME,
        ObservationRefusal.CHECKSUM_MISSING,
        ObservationRefusal.CHECKSUM_MISMATCH,
        ObservationRefusal.NAME_START_MISMATCH,
        ObservationRefusal.OUT_OF_ORDER,
        ObservationRefusal.ISSUE_IN_FUTURE,
        ObservationRefusal.ISSUE_TIMES_INCONSISTENT,
    }
)

__all__ = [
    "ARCHIVE_ALERT_ENTRIES",
    "DEFAULT_PERIOD_MINUTES",
    "IN_PROGRESS_DIR",
    "MAX_DIR_ENTRIES",
    "MAX_PASSES",
    "OBSERVATION_ARCHIVE_DIR",
    "OBSERVATION_PASS_BOUND_SECONDS",
    "PUBLICATION_GRACE_SECONDS",
    "ObservationSeriesReader",
    "ObservationSeriesSettings",
    "load_observation_config",
    "observation_reader",
]


# --- réglage local ------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ObservationSeriesSettings:
    reports_dir: Path
    period_minutes: int = DEFAULT_PERIOD_MINUTES
    checksums_path: Path | None = None


def _text_path(settings: Path, data: dict[str, object], key: str) -> Path:
    value = data[key]
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{settings} : {key} doit être un chemin non vide")
    return Path(value)


def load_observation_config(path: Path) -> ObservationSettings | ObservationSeriesSettings | None:
    """Réglage local : ``None`` s'il est absent ; un rapport unique (``report_path``) ou un dossier de passages
    (``reports_dir``) ; ``ConfigError`` sinon. Aucun message ne cite une valeur lue dans le fichier."""
    if not path.exists():
        return None
    data = read_yaml(path)
    if "reports_dir" not in data:
        return load_observation_settings(path)
    if not set(data) <= _SERIES_KEYS:
        raise ConfigError(f"{path} : champs attendus reports_dir et, en option, period_minutes et checksums_path")
    reports_dir = _text_path(path, data, "reports_dir")
    period = data.get("period_minutes", DEFAULT_PERIOD_MINUTES)
    if type(period) is not int or not MIN_PERIOD_MINUTES <= period <= MAX_PERIOD_MINUTES:
        raise ConfigError(f"{path} : period_minutes doit être un entier de 15 à 240")
    checksums = None
    if "checksums_path" in data:
        checksums = _text_path(path, data, "checksums_path")
    return ObservationSeriesSettings(reports_dir, period, checksums)


def observation_reader(
    settings: ObservationSettings | ObservationSeriesSettings | None,
) -> ObservationReportReader | ObservationSeriesReader | None:
    if settings is None:
        return None
    if isinstance(settings, ObservationSeriesSettings):
        return ObservationSeriesReader(settings)
    return ObservationReportReader(settings)


# --- dossier ------------------------------------------------------------------------------------------------------


class _DirRefusedError(Exception):
    def __init__(self, reason: ObservationRefusal) -> None:
        super().__init__(reason.value)
        self.reason = reason


@dataclass(slots=True)
class _Listing:
    reports: set[str] = field(default_factory=set)
    issues: set[str] = field(default_factory=set)
    out_of_pattern: int = 0
    entries: int = 0  # entrées du dossier final, hors ``en-cours`` et ``archives``


def _stamp_time(stamp: str) -> datetime | None:
    try:
        return datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def _list(folder: Path) -> _Listing:
    """Liste le dossier sans ouvrir aucun fichier ; ``en-cours`` et ``archives`` ignorés, tout autre nom hors motif
    compté."""
    listing = _Listing()
    entries = 0
    try:
        with os.scandir(folder) as scan:
            for entry in scan:
                entries += 1
                if entries > MAX_DIR_ENTRIES:
                    raise _DirRefusedError(ObservationRefusal.REPORTS_DIR_TOO_LARGE)
                name = entry.name
                if entry.is_symlink():
                    listing.out_of_pattern += 1
                    continue
                if name in _IGNORED_DIRS and entry.is_dir(follow_symlinks=False):
                    continue
                listing.entries += 1
                if not entry.is_file(follow_symlinks=False):
                    listing.out_of_pattern += 1
                    continue
                report, issue = _REPORT_NAME.fullmatch(name), _ISSUE_NAME.fullmatch(name)
                match = report or issue
                if match is not None and _stamp_time(match.group(1)) is not None:
                    (listing.reports if report else listing.issues).add(match.group(1))
                elif not _ERROR_OUTPUT_NAME.fullmatch(name):
                    listing.out_of_pattern += 1
    except OSError:
        raise _DirRefusedError(ObservationRefusal.REPORTS_DIR_UNREADABLE) from None
    return listing


# --- un passage ---------------------------------------------------------------------------------------------------


type _Expected = dict[str, str] | ObservationRefusal | None


@dataclass(slots=True)
class _Order:
    latest_end: datetime | None = None

    def check(self, findings: _Findings, ended: datetime | None) -> None:
        if ended is None:
            return
        if self.latest_end is not None and ended < self.latest_end:
            findings.add(ObservationRefusal.OUT_OF_ORDER)
        else:
            self.latest_end = ended


def _checksums(findings: _Findings, expected: _Expected, checks: list[tuple[str, str]]) -> ChecksumCheck:
    if expected is None:
        return ChecksumCheck.NOT_PROVIDED
    if isinstance(expected, ObservationRefusal):
        findings.add(expected)
        return ChecksumCheck.REFUSED
    status = ChecksumCheck.MATCHED
    for name, actual in checks:
        wanted = expected.get(name)
        if wanted is None:
            findings.add(ObservationRefusal.CHECKSUM_MISSING)
            status = ChecksumCheck.REFUSED
        elif wanted != actual:
            findings.add(ObservationRefusal.CHECKSUM_MISMATCH)
            status = ChecksumCheck.REFUSED
    return status


@dataclass(slots=True)
class _Pass:
    """Un passage lu : chaque fichier une seule fois, en octets bornés ; l'empreinte porte sur ces octets."""

    started: datetime
    report_path: Path
    issue_path: Path
    has_report: bool
    has_issue: bool
    findings: _Findings = field(default_factory=_Findings)
    report: _Observed | _Refused | None = None
    report_sha: str | None = None
    issue: _Finished | _Interrupted | _LauncherRefused | None = None
    issue_sha: str | None = None
    checksums: ChecksumCheck = ChecksumCheck.NOT_PROVIDED
    ended: datetime | None = None


def _read_pass(folder: Path, stamp: str, started: datetime, listing: _Listing) -> _Pass:
    read = _Pass(
        started=started,
        report_path=folder / f"obs-a-{stamp}.json",
        issue_path=folder / f"obs-a-{stamp}.issue.json",
        has_report=stamp in listing.reports,
        has_issue=stamp in listing.issues,
    )
    if read.has_report:
        raw = _read_bytes(
            read.report_path, MAX_FILE_BYTES, ObservationRefusal.REPORT_MISSING, ObservationRefusal.REPORT_TOO_LARGE
        )
        if raw.data is None:
            read.findings.add(raw.refusal or ObservationRefusal.REPORT_UNREADABLE)
        else:
            read.report_sha = hashlib.sha256(raw.data).hexdigest()
            try:
                read.report = _parse_report(raw.data)
            except _RefusedError as refused:
                read.findings.add(refused.reason)
    if read.has_issue:
        raw_issue = _read_bytes(
            read.issue_path, MAX_FILE_BYTES, ObservationRefusal.REPORT_MISSING, ObservationRefusal.REPORT_TOO_LARGE
        )
        if raw_issue.data is not None:
            read.issue_sha = hashlib.sha256(raw_issue.data).hexdigest()
            parsed = _parse_issue(raw_issue.data)
            if isinstance(parsed, _InvalidIssue):
                read.findings.add(ObservationRefusal.ISSUE_INVALID)  # lisible mais hors format : jamais « absente »
            else:
                read.issue = parsed
    return read


def _name_and_order(read: _Pass, order: _Order) -> None:
    """Pour une issue qui porte ``debut_utc`` : nom égal à ``debut_utc`` tronqué, et fin jamais en recul."""
    if not isinstance(read.issue, _Finished | _Interrupted):
        return
    begun = _utc(read.issue.debut_utc)
    if begun is not None and begun.replace(microsecond=0) != read.started:
        read.findings.add(ObservationRefusal.NAME_START_MISMATCH)
    order.check(read.findings, _utc(read.issue.fin_utc))


def _finished(read: _Pass, issue: _Finished, expected: _Expected, now: datetime) -> ObservationPassStatus:
    if not read.has_report:
        read.findings.add(ObservationRefusal.REPORT_MISSING)  # « terminé » sans rapport : anomalie
    elif read.report_sha is not None:
        read.checksums = _checksums(read.findings, expected, _present_files(read))
    if read.report is not None:
        read.ended = ObservationReportReader._coherence(read.findings, read.report, issue, now)
    if read.findings.refusals or read.report is None or read.ended is None:
        return ObservationPassStatus.REFUSED
    observed = isinstance(read.report, _Observed)
    return ObservationPassStatus.OBSERVED if observed else ObservationPassStatus.PROVEN_REFUSAL


def _present_files(read: _Pass) -> list[tuple[str, str]]:
    checks: list[tuple[str, str]] = []
    if read.report_sha is not None:
        checks.append((read.report_path.name, read.report_sha))
    if read.issue_sha is not None:
        checks.append((read.issue_path.name, read.issue_sha))
    return checks


def _interrupted(read: _Pass, issue: _Interrupted, expected: _Expected, now: datetime) -> ObservationPassStatus:
    begun, ended = _utc(issue.debut_utc), _utc(issue.fin_utc)
    if begun is not None and ended is not None and begun > ended:
        read.findings.add(ObservationRefusal.ISSUE_TIMES_INCONSISTENT)
    if ended is not None and ended - now > FUTURE_TOLERANCE:
        read.findings.add(ObservationRefusal.ISSUE_IN_FUTURE)
    read.checksums = _checksums(read.findings, expected, _present_files(read))
    if set(read.findings.refusals) & _INTERRUPTED_REFUSALS:
        return ObservationPassStatus.REFUSED
    return ObservationPassStatus.INTERRUPTED  # un rapport partiel y est attendu : son motif reste secondaire


def _launcher_refused(read: _Pass, expected: _Expected) -> ObservationPassStatus:
    if read.has_report:
        read.findings.add(ObservationRefusal.ISSUE_NOT_FINISHED)  # le lanceur n'écrit aucun rapport quand il refuse
        return ObservationPassStatus.REFUSED
    read.checksums = _checksums(read.findings, expected, _present_files(read))
    return ObservationPassStatus.REFUSED if read.findings.refusals else ObservationPassStatus.NOT_LAUNCHED


def _status(read: _Pass, expected: _Expected, now: datetime) -> ObservationPassStatus:
    issue = read.issue
    if isinstance(issue, _Finished):
        return _finished(read, issue, expected, now)
    if isinstance(issue, _Interrupted):
        return _interrupted(read, issue, expected, now)
    if isinstance(issue, _LauncherRefused):
        return _launcher_refused(read, expected)
    if not read.has_report:  # issue illisible, seule
        read.findings.add(ObservationRefusal.REPORT_MISSING)
        return ObservationPassStatus.REFUSED
    if not read.has_issue and not read.findings.refusals:
        return _report_alone(read, expected, now)
    if read.report_sha is not None:  # rapport avec une issue illisible ou hors format
        read.checksums = _checksums(read.findings, expected, [(read.report_path.name, read.report_sha)])
    return ObservationPassStatus.REFUSED if read.findings.refusals else ObservationPassStatus.PROOF_ABSENT


def _report_alone(read: _Pass, expected: _Expected, now: datetime) -> ObservationPassStatus:
    """Rapport lisible et conforme, sans issue : « publication en cours » dans le délai, anomalie au-delà."""
    age = now - read.started
    publishing = -FUTURE_TOLERANCE <= age <= timedelta(seconds=PUBLICATION_GRACE_SECONDS)
    checks = [] if read.report_sha is None else [(read.report_path.name, read.report_sha)]
    if publishing and isinstance(expected, dict) and read.report_path.name not in expected:
        return ObservationPassStatus.PUBLISHING  # aucune ligne ne l'attend encore : rien à confronter
    read.checksums = _checksums(read.findings, expected, checks)
    if read.findings.refusals:
        return ObservationPassStatus.REFUSED
    if publishing:
        return ObservationPassStatus.PUBLISHING
    read.findings.add(ObservationRefusal.ISSUE_MISSING)
    return ObservationPassStatus.PROOF_ABSENT


_PROOF: Final = {
    ObservationPassStatus.OBSERVED: ObservationProof.PROVEN,
    ObservationPassStatus.PROVEN_REFUSAL: ObservationProof.PROVEN,
    ObservationPassStatus.PROOF_ABSENT: ObservationProof.ABSENT,
    ObservationPassStatus.REFUSED: ObservationProof.REFUSED,
}


def _judge(read: _Pass, *, expected: _Expected, order: _Order, now: datetime) -> ObservationPassView:
    _name_and_order(read, order)
    status = _status(read, expected, now)
    report, ended = read.report, read.ended
    proven = _PROOF.get(status) is ObservationProof.PROVEN and report is not None and ended is not None
    origin = None if report is None or report.data_origin is None else DataOrigin(report.data_origin)
    return ObservationPassView(
        started_at=read.started,
        status=status,
        data_origin=origin,
        # Nom au motif exact : un horodatage seulement, jamais un numéro (le masque de _shown n'a pas lieu d'être).
        report_file=read.report_path.name if read.has_report else None,
        issue_file=read.issue_path.name if read.has_issue else None,
        report_sha256=read.report_sha,
        issue_sha256=read.issue_sha,
        checksums=read.checksums,
        proof=_PROOF.get(status),
        refusals=tuple(read.findings.refusals),
        issue=None if read.issue is None else _issue_view(read.issue),
        read=_read_view(report, ended, now) if proven and report is not None and ended is not None else None,
    )


# --- plusieurs passages -------------------------------------------------------------------------------------------


class ObservationSeriesReader:
    """Relit le dossier final à chaque appel ; n'écrit, ne déplace et n'efface rien ; ne suit aucun autre chemin."""

    def __init__(self, settings: ObservationSeriesSettings) -> None:
        self.settings = settings

    @property
    def late_after_seconds(self) -> int:
        return 2 * self.settings.period_minutes * 60 + OBSERVATION_PASS_BOUND_SECONDS

    def respond(self, meta: ResponseMeta) -> ObservationResponse:
        now = meta.generated_at
        folder = self.settings.reports_dir
        try:
            listing = _list(folder)
        except _DirRefusedError as refused:
            log.warning("observation_series.unavailable", refusal=refused.reason.value)
            return _response(meta, Availability.UNAVAILABLE, (refused.reason,), None, None)
        stamps = sorted(listing.reports | listing.issues, reverse=True)
        shown = stamps[:MAX_PASSES]
        expected = self._expected()
        order = _Order()
        judged = [
            _judge(_read_pass(folder, stamp, started, listing), expected=expected, order=order, now=now)
            for stamp in reversed(shown)
            if (started := _stamp_time(stamp)) is not None
        ]
        history = tuple(reversed(judged))
        latest_attempt = history[0] if history else None
        latest_proven = next((p for p in history if p.status is ObservationPassStatus.OBSERVED), None)
        silence = None if latest_proven is None or latest_proven.read is None else latest_proven.read.age_seconds
        if latest_attempt is None:
            freshness = ObservationFreshness.NONE
        elif silence is None:
            freshness = ObservationFreshness.NO_PROVEN
        elif silence > self.late_after_seconds:
            freshness = ObservationFreshness.LATE
        else:
            freshness = ObservationFreshness.FRESH
        view = ObservationSeriesView(
            period_minutes=self.settings.period_minutes,
            late_after_seconds=self.late_after_seconds,
            max_passes=MAX_PASSES,
            passes_found=len(stamps),
            passes_not_read=len(stamps) - len(shown),
            files_out_of_pattern=listing.out_of_pattern,
            final_dir_entries=listing.entries,
            archive_due=listing.entries >= ARCHIVE_ALERT_ENTRIES,
            freshness=freshness,
            silence_seconds=silence,
            interrupted=latest_attempt is not None
            and latest_attempt.status not in {ObservationPassStatus.OBSERVED, ObservationPassStatus.PUBLISHING},
            latest_proven=latest_proven,
            latest_attempt=latest_attempt,
            history=history,
        )
        log.info(
            "observation_series.read",
            passes_found=view.passes_found,
            passes_read=len(history),
            files_out_of_pattern=view.files_out_of_pattern,
            final_dir_entries=view.final_dir_entries,
            archive_due=view.archive_due,
            freshness=freshness.value,
            interrupted=view.interrupted,
            statuses=sorted({p.status.value for p in history}),
            refusals=sorted({reason.value for p in history for reason in p.refusals}),
        )
        origin = None if latest_proven is None else latest_proven.data_origin
        return _response(meta, Availability.AVAILABLE, (), origin, view)

    def _expected(self) -> _Expected:
        if self.settings.checksums_path is None:
            return None
        try:
            return _expected(self.settings.checksums_path)
        except _RefusedError as refused:
            return refused.reason


def _response(
    meta: ResponseMeta,
    availability: Availability,
    refusals: tuple[ObservationRefusal, ...],
    origin: DataOrigin | None,
    view: ObservationSeriesView | None,
) -> ObservationResponse:
    return ObservationResponse(
        meta=meta,
        availability=availability,
        source=Source(name=SOURCE_NAME, data_origin=origin),
        report_file=None,
        issue_file=None,
        report_sha256=None,
        issue_sha256=None,
        checksums=ChecksumCheck.NOT_PROVIDED,
        proof=None,
        refusals=refusals,
        issue=None,
        read=None,
        series=view,
    )
