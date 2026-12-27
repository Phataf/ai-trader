"""Échantillons FICTIFS du calendrier officiel intérimaire (ADR 0046), pour les tests seulement.

Aucune date ni aucun titre ne vient d'une page réelle : les publications sont inventées pour exercer les règles
(couverture, fuseaux, vraisemblance). Les heures UTC des fenêtres sont calculées ici avec ``zoneinfo`` pour les
publications de remplissage ; les tests de conversion comparent à des valeurs écrites en dur.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import yaml

from traderia.core.contracts.market import (
    CALENDAR_CATEGORY_SCOPE,
    PRIVATE_SCHEDULE_PUBLISHERS,
    UNSCHEDULED_STATEMENTS,
    CategoryCoverage,
    ScheduledRelease,
    ScheduledReleaseList,
    ScheduleSource,
)

LIST_ID = UUID("01940000-0000-7000-8000-00000000ca01")
VALID_FROM = datetime(2027, 1, 1, tzinfo=UTC)
VALID_UNTIL = datetime(2027, 4, 1, tzinfo=UTC)
NOW = datetime(2027, 2, 10, 15, 0, tzinfo=UTC)

TIME_ZONES = {
    "BLS": "America/New_York",
    "FED": "America/New_York",
    "BEA": "America/New_York",
    "CENSUS": "America/New_York",
    "DOL": "America/New_York",
    "ISM": "America/New_York",
    "ECB": "Europe/Berlin",
    "EUROSTAT": "Europe/Luxembourg",
    "DESTATIS": "Europe/Berlin",
    "SPGLOBAL": "Europe/London",
    "IFO": "Europe/Berlin",
    "ZEW": "Europe/Berlin",
}

IMPORTANCE_V1 = {
    "US_EMPLOYMENT": "HIGH",
    "US_CPI": "HIGH",
    "US_PPI": "MODERATE",
    "FOMC_DECISION": "HIGH",
    "FOMC_MINUTES": "MODERATE",
    "FED_CHAIR_TESTIMONY": "MODERATE",
    "ECB_DECISION": "HIGH",
    "ECB_ACCOUNT": "MODERATE",
    "EA_HICP_FLASH": "HIGH",
    "EA_GDP_FLASH": "MODERATE",
    "EA_UNEMPLOYMENT": "MODERATE",
    "US_PCE": "MODERATE",
    "US_GDP": "MODERATE",
    "US_RETAIL_SALES": "MODERATE",
    "US_JOBLESS_CLAIMS": "MODERATE",
    "DE_CPI_PRELIMINARY": "MODERATE",
    "DE_GDP_FLASH": "MODERATE",
    "US_ISM_MANUFACTURING": "MODERATE",
    "US_ISM_SERVICES": "MODERATE",
    "PMI_FLASH_US": "MODERATE",
    "PMI_FLASH_EA": "MODERATE",
    "DE_IFO": "MODERATE",
    "DE_ZEW": "MODERATE",
}
"""Table d'importance v1 de l'ADR 0046, § 5 (sans la catégorie des déclarations non programmées)."""


def table_document(version: str = "1.0.0", rows: dict[str, str] | None = None) -> dict[str, Any]:
    return {"version": version, "rows": dict(IMPORTANCE_V1 if rows is None else rows)}


def dump_yaml(data: dict[str, Any]) -> bytes:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True).encode("utf-8")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def table_bytes(**kwargs: Any) -> bytes:
    return dump_yaml(table_document(**kwargs))


def source(producer: str, **overrides: Any) -> ScheduleSource:
    fields: dict[str, Any] = {
        "producer": producer,
        "source_kind": "PUBLISHER_SCHEDULE" if producer in PRIVATE_SCHEDULE_PUBLISHERS else "OFFICIAL_SCHEDULE",
        "time_zone": TIME_ZONES[producer],
        "document_title": f"Calendrier fictif {producer} 2027",
        "document_published_on": date(2026, 12, 1),
        "read_by_owner_on": date(2026, 12, 15),
        "rights_note": "Mention fictive pour les tests : usage interne, source citée, aucune redistribution.",
    }
    fields.update(overrides)
    return ScheduleSource(**fields)


def exact(category: str, local_day: date, at: time, *, key: str | None = None, **overrides: Any) -> ScheduledRelease:
    """Publication EXACT dont la fenêtre UTC est calculée ici (remplissage)."""
    producer, region = CALENDAR_CATEGORY_SCOPE[category]
    zone = TIME_ZONES[producer]
    instant = datetime.combine(local_day, at, tzinfo=ZoneInfo(zone)).astimezone(UTC)
    fields: dict[str, Any] = {
        "release_key": key or f"{producer.lower()}.{category.lower()}.{local_day:%Y-%m-%d}",
        "category": category,
        "producer": producer,
        "region": region,
        "currency": "USD" if region == "US" else "EUR",
        "name": f"Publication fictive {category}",
        "importance": IMPORTANCE_V1[category],
        "time_precision": "EXACT",
        "local_date": local_day,
        "local_start": at,
        "local_end": None,
        "time_zone": zone,
        "window_start_utc": instant,
        "window_end_utc": instant,
    }
    fields.update(overrides)
    return ScheduledRelease(**fields)


def core_monthly(start: date, months: int) -> list[ScheduledRelease]:
    """Emploi américain, CPI et IPCH rapide fictifs, un de chaque par mois (vraisemblance)."""
    out: list[ScheduledRelease] = []
    for index in range(months):
        year, month = start.year + (start.month - 1 + index) // 12, (start.month - 1 + index) % 12 + 1
        out.append(exact("US_EMPLOYMENT", date(year, month, 5), time(8, 30)))
        out.append(exact("US_CPI", date(year, month, 12), time(8, 30)))
        out.append(exact("EA_HICP_FLASH", date(year, month, 2), time(11, 0)))
    return out


def coverage(residual: Iterable[str] = ()) -> list[CategoryCoverage]:
    risky = (
        set(residual)
        | {UNSCHEDULED_STATEMENTS}
        | {c for c, (producer, _) in CALENDAR_CATEGORY_SCOPE.items() if producer in PRIVATE_SCHEDULE_PUBLISHERS}
    )
    names = [*CALENDAR_CATEGORY_SCOPE, UNSCHEDULED_STATEMENTS]
    return [CategoryCoverage(category=n, status="RESIDUAL_RISK" if n in risky else "COVERED") for n in names]


def release_list(
    releases: list[ScheduledRelease] | None = None,
    *,
    table: bytes | None = None,
    residual: Iterable[str] = (),
    **overrides: Any,
) -> ScheduledReleaseList:
    items = core_monthly(date(2027, 1, 1), 3) if releases is None else releases
    covered = {CALENDAR_CATEGORY_SCOPE[c.category][0] for c in coverage(residual) if c.status == "COVERED"}
    producers = sorted({r.producer for r in items} | covered)
    fields: dict[str, Any] = {
        "list_id": LIST_ID,
        "version": "1.0.0",
        "valid_from": VALID_FROM,
        "valid_until": VALID_UNTIL,
        "currencies": ("EUR", "USD"),
        "importance_table_version": "1.0.0",
        "importance_table_sha256": sha256(table_bytes() if table is None else table),
        "sources": tuple(source(p) for p in producers),
        "coverage": tuple(coverage(residual)),
        "releases": tuple(items),
    }
    fields.update(overrides)
    return ScheduledReleaseList(**fields)


def list_bytes(model: ScheduledReleaseList) -> bytes:
    return dump_yaml(model.model_dump(mode="json"))


def write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def plus(value: datetime, **delta: float) -> datetime:
    return value + timedelta(**delta)
