"""Producteur du calendrier officiel intérimaire pour EURUSD (ADR 0046, piste 2).

Il lit deux fichiers saisis à la main, sans aucun secret, et un dossier de vérifications signées par le propriétaire :

- la liste des publications programmées (``config/calendar/eurusd-official.yaml``, ``ScheduledReleaseList``), dont
  les dates viennent des pages des producteurs lues par le propriétaire ;
- la table d'importance (``config/calendar/importance-eurusd.yaml``) ;
- les enveloppes ``CalendarVerification`` (JSON), déposées chaque jour de trading.

Il ne fait **aucune** récupération par le réseau et aucune lecture de marché. Il rend une liste validée avec l'instant
de la vérification signée qui l'engage, ou **aucune capture** (``calendar = None``) avec un motif typé, dans tous les
cas où une capture fraîche et vide laisserait passer une entrée à tort (ADR 0046, § 4). Sans capture, la lecture des
faits du Risk Engine n'a pas de calendrier et l'entrée est refusée ; les sorties ne lisent jamais le calendrier.

Il ne transforme en refus que ses propres erreurs typées et les lectures que le système refuse : toute autre exception
remonte, et l'entrée est refusée par celui qui appelle. Le motif journalisé ne contient aucun contenu externe (ni nom,
ni titre, ni valeur saisie).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Final
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import Field, ValidationError, model_validator

from traderia.config.loading import ConfigError, parse_yaml
from traderia.core.contracts.base import ContractModel, Version
from traderia.core.contracts.documents import MAX_CALENDAR_VERIFICATION_AGE, CalendarVerification, SignedEnvelope
from traderia.core.contracts.market import (
    CALENDAR_CATEGORY_SCOPE,
    REGION_CURRENCY,
    UNSCHEDULED_STATEMENTS,
    CalendarCategory,
    ReleaseImportance,
    ScheduledRelease,
    ScheduledReleaseList,
)
from traderia.core.signing import SignatureError, open_envelope
from traderia.observability.logging import get_logger

_log = get_logger(__name__)

PLAUSIBILITY_CATEGORIES: Final = ("US_EMPLOYMENT", "US_CPI", "EA_HICP_FLASH")
"""Catégories mensuelles dont l'absence sur un mois civil couvert rend la liste invraisemblable (ADR 0046, § 8)."""
RESIDUAL_RISK_ADMITTED: Final = frozenset(
    {
        "DE_CPI_PRELIMINARY",
        "DE_GDP_FLASH",
        "US_ISM_MANUFACTURING",
        "US_ISM_SERVICES",
        "PMI_FLASH_US",
        "PMI_FLASH_EA",
        "DE_IFO",
        "DE_ZEW",
        UNSCHEDULED_STATEMENTS,
    }
)
"""Les seules catégories qu'une liste peut laisser en risque résiduel (ADR 0046, amendement 1, A1). Toute autre est
couverte, sinon la liste est refusée. Cette liste ne change que par un amendement."""
VERIFICATION_SUFFIX: Final = ".json"


class CalendarRefusal(StrEnum):
    """Motif typé d'une absence de capture (ADR 0046, § 4)."""

    FILE_MISSING = "FILE_MISSING"
    FILE_UNREADABLE = "FILE_UNREADABLE"
    SCHEMA_INVALID = "SCHEMA_INVALID"
    TABLE_SHA_MISMATCH = "TABLE_SHA_MISMATCH"
    IMPORTANCE_MISMATCH = "IMPORTANCE_MISMATCH"
    TIMEZONE_UNKNOWN = "TIMEZONE_UNKNOWN"
    UTC_MISMATCH = "UTC_MISMATCH"
    COVERAGE_INSUFFICIENT = "COVERAGE_INSUFFICIENT"
    SOURCE_MISSING = "SOURCE_MISSING"
    IMPLAUSIBLE = "IMPLAUSIBLE"
    OUT_OF_VALIDITY = "OUT_OF_VALIDITY"
    VERIFICATION_MISSING = "VERIFICATION_MISSING"
    VERIFICATION_INVALID = "VERIFICATION_INVALID"
    VERIFICATION_MISMATCH = "VERIFICATION_MISMATCH"
    LIST_SHA_MISMATCH = "LIST_SHA_MISMATCH"
    VERIFICATION_FUTURE = "VERIFICATION_FUTURE"
    VERIFICATION_STALE = "VERIFICATION_STALE"


class CalendarRejectedError(Exception):
    """Refus typé du producteur, transformé en absence de capture."""

    def __init__(self, refusal: CalendarRefusal, detail: str) -> None:
        super().__init__(f"{refusal}: {detail}")
        self.refusal = refusal
        self.detail = detail


class CalendarImportanceTable(ContractModel):
    """Table d'importance versionnée (ADR 0046, § 5) : une importance par catégorie programmée, aucune pour les
    déclarations non programmées."""

    version: Version
    rows: Annotated[dict[CalendarCategory, ReleaseImportance], Field(min_length=1)]

    @model_validator(mode="after")
    def _complete(self) -> CalendarImportanceTable:
        if set(self.rows) != set(CALENDAR_CATEGORY_SCOPE):
            raise ValueError("la table donne une importance à chaque catégorie programmée, et à elles seules")
        return self


@dataclass(frozen=True, slots=True, kw_only=True)
class OfficialCalendar:
    """Liste validée et vérification signée qui l'engage. ``verified_at`` devient ``CalendarReading.captured_at``."""

    release_list: ScheduledReleaseList
    list_sha256: str
    verified_at: datetime
    verification_id: UUID

    @property
    def covered_currencies(self) -> frozenset[str]:
        """Les devises vraiment suivies : déclarées par la liste, avec au moins une catégorie couverte. Une devise
        seulement déclarée n'a aucune annonce : son absence d'annonce ne veut rien dire."""
        followed = {
            REGION_CURRENCY[CALENDAR_CATEGORY_SCOPE[c.category][1]]
            for c in self.release_list.coverage
            if c.status == "COVERED"
        }
        return frozenset(followed & set(self.release_list.currencies))


@dataclass(frozen=True, slots=True, kw_only=True)
class CalendarOutcome:
    calendar: OfficialCalendar | None
    refusal: CalendarRefusal | None
    detail: str


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except FileNotFoundError as exc:
        raise CalendarRejectedError(CalendarRefusal.FILE_MISSING, f"fichier absent : {path.name}") from exc
    except OSError as exc:
        raise _unreadable(path) from exc


def _unreadable(path: Path) -> CalendarRejectedError:
    """Un fichier que le système refuse de lire, par exemple pendant une copie ou une analyse antivirus sous Windows :
    un refus nommé, qui cesse de lui-même à la lecture suivante, jamais une exception qui remonte."""
    return CalendarRejectedError(CalendarRefusal.FILE_UNREADABLE, f"lecture refusée par le système : {path.name}")


def _schema_detail(exc: ValidationError) -> str:
    """Emplacements des erreurs seulement, jamais les valeurs saisies."""
    return ", ".join(".".join(str(p) for p in err["loc"]) or "<racine>" for err in exc.errors()[:5])


def _parse[M: ContractModel](data: bytes, model_type: type[M], origin: str) -> M:
    try:
        raw = parse_yaml(data.decode("utf-8"), origin=origin)
        return model_type.model_validate(raw)
    except UnicodeDecodeError as exc:
        raise CalendarRejectedError(CalendarRefusal.SCHEMA_INVALID, f"{origin} : UTF-8 invalide") from exc
    except ConfigError as exc:
        raise CalendarRejectedError(CalendarRefusal.SCHEMA_INVALID, f"{origin} : YAML refusé") from exc
    except ValidationError as exc:
        detail = f"{origin} : non conforme à {model_type.__name__} ({_schema_detail(exc)})"
        raise CalendarRejectedError(CalendarRefusal.SCHEMA_INVALID, detail) from exc


def parse_importance_table(data: bytes) -> CalendarImportanceTable:
    return _parse(data, CalendarImportanceTable, "table d'importance")


def parse_release_list(data: bytes) -> ScheduledReleaseList:
    return _parse(data, ScheduledReleaseList, "liste des publications")


# --- table, fuseaux, couverture, vraisemblance ------------------------------------------------------------------------


def check_table(release_list: ScheduledReleaseList, table: CalendarImportanceTable, table_sha256: str) -> None:
    if (release_list.importance_table_version, release_list.importance_table_sha256) != (table.version, table_sha256):
        raise CalendarRejectedError(CalendarRefusal.TABLE_SHA_MISMATCH, "la liste vise une autre table d'importance")
    for release in release_list.releases:
        if release.importance != table.rows[release.category]:
            raise CalendarRejectedError(
                CalendarRefusal.IMPORTANCE_MISMATCH, f"{release.release_key} : importance différente de la table"
            )


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise CalendarRejectedError(CalendarRefusal.TIMEZONE_UNKNOWN, "fuseau IANA inconnu de tzdata") from exc


def _instant(day: date, at: time, zone: ZoneInfo, key: str) -> datetime:
    """Heure locale publiée en UTC ; une heure inexistante (passage à l'heure d'été) ou ambiguë (retour à l'heure
    d'hiver) est refusée plutôt que devinée."""
    early = datetime.combine(day, at, tzinfo=zone).replace(fold=0)
    late = early.replace(fold=1)
    if early.utcoffset() != late.utcoffset():
        raise CalendarRejectedError(CalendarRefusal.UTC_MISMATCH, f"{key} : heure locale inexistante ou ambiguë")
    return early.astimezone(UTC)


def expected_window(release: ScheduledRelease, zone: ZoneInfo) -> tuple[datetime, datetime]:
    """Fenêtre UTC attendue d'une publication, dans le fuseau de son éditeur (jamais celui du VPS)."""
    key, day, start, end = release.release_key, release.local_date, release.local_start, release.local_end
    match release.time_precision:
        case "EXACT" if start is not None:
            at = _instant(day, start, zone, key)
            return at, at
        case "RANGE" if start is not None and end is not None:
            return _instant(day, start, zone, key), _instant(day, end, zone, key)
        case "DAY":
            return _instant(day, time(0, 0), zone, key), _instant(day + timedelta(days=1), time(0, 0), zone, key)
        case _:  # exclu par le contrat ScheduledRelease
            raise CalendarRejectedError(
                CalendarRefusal.SCHEMA_INVALID, f"{key} : heures incohérentes avec la précision"
            )


def check_times(release_list: ScheduledReleaseList) -> None:
    zones = {source.producer: _zone(source.time_zone) for source in release_list.sources}
    for release in release_list.releases:
        expected = expected_window(release, zones[release.producer])
        if expected != (release.window_start_utc, release.window_end_utc):
            raise CalendarRejectedError(
                CalendarRefusal.UTC_MISMATCH, f"{release.release_key} : fenêtre UTC discordante avec l'heure publiée"
            )


def check_coverage(release_list: ScheduledReleaseList) -> None:
    missing = sorted(
        entry.category
        for entry in release_list.coverage
        if entry.status == "RESIDUAL_RISK" and entry.category not in RESIDUAL_RISK_ADMITTED
    )
    if missing:
        raise CalendarRejectedError(
            CalendarRefusal.COVERAGE_INSUFFICIENT, f"catégories à couvrir : {', '.join(missing)}"
        )


def check_sources(release_list: ScheduledReleaseList) -> None:
    """Une catégorie couverte a la page de son producteur. Sinon, la liste la dirait couverte sans que personne ait lu
    cette page, et la vérification signée, qui nomme les producteurs lus, ne le dirait pas non plus."""
    needed = {CALENDAR_CATEGORY_SCOPE[c.category][0] for c in release_list.coverage if c.status == "COVERED"}
    missing = sorted(needed - {source.producer for source in release_list.sources})
    if missing:
        raise CalendarRejectedError(CalendarRefusal.SOURCE_MISSING, f"pages à lire et à citer : {', '.join(missing)}")


def _full_months(start: datetime, end: datetime) -> Iterable[tuple[datetime, datetime]]:
    month = datetime(start.year, start.month, 1, tzinfo=UTC)
    if month < start:
        month = _next_month(month)
    while (following := _next_month(month)) <= end:
        yield month, following
        month = following


def _next_month(month: datetime) -> datetime:
    return month.replace(year=month.year + 1, month=1) if month.month == 12 else month.replace(month=month.month + 1)


def check_plausible(release_list: ScheduledReleaseList) -> None:
    covered = {c.category for c in release_list.coverage if c.status == "COVERED"}
    for start, end in _full_months(release_list.valid_from, release_list.valid_until):
        for category in PLAUSIBILITY_CATEGORIES:
            if category in covered and not any(
                r.category == category and start <= r.window_start_utc < end for r in release_list.releases
            ):
                raise CalendarRejectedError(
                    CalendarRefusal.IMPLAUSIBLE, f"{category} absente du mois {start:%Y-%m} pourtant couvert"
                )


# --- vérifications signées --------------------------------------------------------------------------------------------


def latest_verification(directory: Path, public_keys: Mapping[str, Ed25519PublicKey]) -> CalendarVerification:
    """La plus récente des vérifications signées du dossier. Une seule enveloppe illisible ou mal signée suffit à
    refuser : le dossier ne contient que des documents du propriétaire."""
    if not directory.is_dir():
        raise CalendarRejectedError(CalendarRefusal.VERIFICATION_MISSING, "aucun dossier de vérifications")
    try:  # ``glob`` tairait un dossier refusé par le système : la vérification passerait pour absente
        paths = sorted(p for p in directory.iterdir() if p.name.lower().endswith(VERIFICATION_SUFFIX))
    except OSError as exc:
        raise _unreadable(directory) from exc
    found: list[CalendarVerification] = []
    for path in paths:
        try:
            envelope = SignedEnvelope.model_validate_json(path.read_bytes())
            found.append(open_envelope(envelope, CalendarVerification, public_keys).document)
        except (ValidationError, SignatureError) as exc:
            raise CalendarRejectedError(
                CalendarRefusal.VERIFICATION_INVALID, f"{path.name} : enveloppe illisible ou signature refusée"
            ) from exc
        except OSError as exc:
            raise _unreadable(path) from exc
    if not found:
        raise CalendarRejectedError(CalendarRefusal.VERIFICATION_MISSING, "aucune vérification signée")
    return max(found, key=lambda doc: doc.verified_at)


def check_verification(
    verification: CalendarVerification,
    release_list: ScheduledReleaseList,
    *,
    list_sha256: str,
    table_sha256: str,
    now: datetime,
    clock_skew: timedelta,
) -> None:
    producers = tuple(sorted({source.producer for source in release_list.sources}))
    engaged = (
        verification.list_id,
        verification.list_version,
        verification.importance_table_version,
        verification.producers_checked,
    )
    if engaged != (release_list.list_id, release_list.version, release_list.importance_table_version, producers):
        raise CalendarRejectedError(
            CalendarRefusal.VERIFICATION_MISMATCH, "la dernière vérification signée vise une autre version"
        )
    if verification.list_sha256 != list_sha256:
        raise CalendarRejectedError(CalendarRefusal.LIST_SHA_MISMATCH, "la liste diffère de celle signée")
    if verification.importance_table_sha256 != table_sha256:
        raise CalendarRejectedError(CalendarRefusal.TABLE_SHA_MISMATCH, "la table diffère de celle signée")
    if verification.verified_at > now + clock_skew:
        raise CalendarRejectedError(CalendarRefusal.VERIFICATION_FUTURE, "vérification datée de l'avenir")
    if now - verification.verified_at > MAX_CALENDAR_VERIFICATION_AGE:
        raise CalendarRejectedError(CalendarRefusal.VERIFICATION_STALE, "vérification de plus de 24 heures")


# --- point d'entrée ---------------------------------------------------------------------------------------------------


def load_official_calendar(
    *,
    list_path: Path,
    table_path: Path,
    verification_dir: Path,
    public_keys: Mapping[str, Ed25519PublicKey],
    now: datetime,
    clock_skew: timedelta,
) -> CalendarOutcome:
    """Liste validée et vérifiée, ou aucune capture avec son motif (ADR 0046, § 4 et 8)."""
    try:
        list_bytes = _read(list_path)
        table_bytes = _read(table_path)
        table = parse_importance_table(table_bytes)
        release_list = parse_release_list(list_bytes)
        list_sha256, table_sha256 = sha256_hex(list_bytes), sha256_hex(table_bytes)
        check_table(release_list, table, table_sha256)
        check_times(release_list)
        check_coverage(release_list)
        check_sources(release_list)
        check_plausible(release_list)
        if not release_list.valid_from <= now <= release_list.valid_until:
            raise CalendarRejectedError(CalendarRefusal.OUT_OF_VALIDITY, "instant hors de la validité de la liste")
        verification = latest_verification(verification_dir, public_keys)
        check_verification(
            verification,
            release_list,
            list_sha256=list_sha256,
            table_sha256=table_sha256,
            now=now,
            clock_skew=clock_skew,
        )
    except CalendarRejectedError as exc:
        _log.warning("calendar.official.no_capture", refusal=exc.refusal.value, detail=exc.detail)
        return CalendarOutcome(calendar=None, refusal=exc.refusal, detail=exc.detail)
    calendar = OfficialCalendar(
        release_list=release_list,
        list_sha256=list_sha256,
        verified_at=verification.verified_at,
        verification_id=verification.verification_id,
    )
    _log.info("calendar.official.capture", releases=len(release_list.releases), list_version=release_list.version)
    return CalendarOutcome(calendar=calendar, refusal=None, detail="")
