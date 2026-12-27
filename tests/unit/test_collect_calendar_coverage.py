"""Catégories qu'une liste officielle doit couvrir (ADR 0046, amendement 1, A1). Données FICTIVES."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests import calendar_samples as cs
from traderia.collect.calendar import CalendarOutcome, CalendarRefusal, load_official_calendar
from traderia.collect.calendar.official import RESIDUAL_RISK_ADMITTED
from traderia.core.contracts.documents import CALENDAR_VERIFICATION_STATEMENT, CalendarVerification
from traderia.core.contracts.market import CALENDAR_CATEGORY_SCOPE, UNSCHEDULED_STATEMENTS, ScheduledReleaseList
from traderia.core.signing import seal

OWNER = Ed25519PrivateKey.generate()
KEY_ID = "owner-2027"

MUST_BE_COVERED = (
    "US_EMPLOYMENT",
    "US_CPI",
    "US_PPI",
    "FOMC_DECISION",
    "FOMC_MINUTES",
    "FED_CHAIR_TESTIMONY",
    "ECB_DECISION",
    "ECB_ACCOUNT",
    "EA_HICP_FLASH",
    "EA_GDP_FLASH",
    "EA_UNEMPLOYMENT",
    "US_PCE",
    "US_GDP",
    "US_RETAIL_SALES",
    "US_JOBLESS_CLAIMS",
)
MAY_STAY_RESIDUAL = (
    "DE_CPI_PRELIMINARY",
    "DE_GDP_FLASH",
    "US_ISM_MANUFACTURING",
    "US_ISM_SERVICES",
    "PMI_FLASH_US",
    "PMI_FLASH_EA",
    "DE_IFO",
    "DE_ZEW",
)


def _load(root: Path, model: ScheduledReleaseList) -> CalendarOutcome:
    """Liste, table et vérification signée d'il y a une heure : tout est en règle, sauf ce que l'essai change."""
    table = cs.table_bytes()
    listed = cs.list_bytes(model)
    list_path = cs.write(root / "eurusd-official.yaml", listed)
    table_path = cs.write(root / "importance-eurusd.yaml", table)
    signed = CalendarVerification(
        verification_id=UUID(int=1),
        verified_at=cs.NOW - timedelta(hours=1),
        list_id=model.list_id,
        list_version=model.version,
        list_sha256=cs.sha256(listed),
        importance_table_version="1.0.0",
        importance_table_sha256=cs.sha256(table),
        producers_checked=tuple(sorted(source.producer for source in model.sources)),
        statement=CALENDAR_VERIFICATION_STATEMENT,
    )
    envelope = seal(signed, OWNER, KEY_ID, signed.verified_at)
    cs.write(root / "verifications" / "v.json", envelope.model_dump_json().encode("utf-8"))
    return load_official_calendar(
        list_path=list_path,
        table_path=table_path,
        verification_dir=root / "verifications",
        public_keys={KEY_ID: OWNER.public_key()},
        now=cs.NOW,
        clock_skew=timedelta(seconds=5),
    )


def _with_residual(*categories: str) -> ScheduledReleaseList:
    kept = [r for r in cs.core_monthly(date(2027, 1, 1), 3) if r.category not in categories]
    return cs.release_list(kept, residual=categories)


def test_every_category_is_either_required_or_admitted_as_a_residual_risk() -> None:
    assert set(MUST_BE_COVERED) | set(MAY_STAY_RESIDUAL) == set(CALENDAR_CATEGORY_SCOPE)
    assert frozenset({*MAY_STAY_RESIDUAL, UNSCHEDULED_STATEMENTS}) == RESIDUAL_RISK_ADMITTED
    assert not RESIDUAL_RISK_ADMITTED & set(MUST_BE_COVERED)


@pytest.mark.parametrize("category", MUST_BE_COVERED)
def test_a_required_category_left_as_a_residual_risk_refuses_the_whole_list(tmp_path: Path, category: str) -> None:
    outcome = _load(tmp_path, _with_residual(category))
    assert outcome.calendar is None
    assert outcome.refusal is CalendarRefusal.COVERAGE_INSUFFICIENT
    assert outcome.detail == f"catégories à couvrir : {category}"


def test_the_refusal_names_every_missing_category(tmp_path: Path) -> None:
    outcome = _load(tmp_path, _with_residual("US_GDP", "ECB_DECISION", "DE_IFO"))
    assert outcome.refusal is CalendarRefusal.COVERAGE_INSUFFICIENT
    assert outcome.detail == "catégories à couvrir : ECB_DECISION, US_GDP"


def test_the_missing_coverage_is_named_before_the_missing_releases(tmp_path: Path) -> None:
    """Trois mois sans aucune publication : la liste est aussi invraisemblable. Le premier défaut à corriger est dit."""
    outcome = _load(tmp_path, cs.release_list([], residual=("US_GDP",)))
    assert outcome.refusal is CalendarRefusal.COVERAGE_INSUFFICIENT
    assert outcome.detail == "catégories à couvrir : US_GDP"


@pytest.mark.parametrize("category", MAY_STAY_RESIDUAL)
def test_an_admitted_residual_risk_does_not_refuse_the_list(tmp_path: Path, category: str) -> None:
    assert _load(tmp_path, _with_residual(category)).refusal is None


def test_every_admitted_residual_risk_together_does_not_refuse_the_list(tmp_path: Path) -> None:
    outcome = _load(tmp_path, _with_residual(*MAY_STAY_RESIDUAL))
    assert outcome.refusal is None and outcome.calendar is not None
