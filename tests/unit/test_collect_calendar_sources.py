"""Une catégorie couverte cite la page de son producteur (ADR 0046). Données FICTIVES."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests import calendar_samples as cs
from tests.unit.test_collect_calendar_official import Setup, refused
from traderia.collect.calendar import CalendarRefusal
from traderia.core.contracts.market import ScheduledReleaseList

PUBLIC = ("BLS", "FED", "ECB", "EUROSTAT", "BEA", "CENSUS", "DOL", "DESTATIS")
"""Les producteurs des catégories couvertes par défaut dans les échantillons."""


def _with_pages(*producers: str, residual: tuple[str, ...] = ()) -> ScheduledReleaseList:
    kept = [r for r in cs.release_list().releases if r.producer in producers and r.category not in residual]
    return cs.release_list(kept, residual=residual, sources=tuple(cs.source(p) for p in producers))


def test_a_list_that_cites_every_covered_producer_is_read(tmp_path: Path) -> None:
    s = Setup(tmp_path, _with_pages(*PUBLIC))
    s.verify()
    outcome = s.load()
    assert outcome.refusal is None and outcome.calendar is not None


@pytest.mark.parametrize("absent", PUBLIC)
def test_a_covered_category_without_the_page_of_its_producer_refuses_the_list(tmp_path: Path, absent: str) -> None:
    """La vérification signée nomme exactement les producteurs cités : elle ne peut pas voir celui qui manque."""
    s = Setup(tmp_path, _with_pages(*(p for p in PUBLIC if p != absent)))
    s.verify()
    outcome = s.load()
    assert outcome.calendar is None
    assert outcome.refusal is CalendarRefusal.SOURCE_MISSING
    assert outcome.detail == f"pages à lire et à citer : {absent}"


def test_the_refusal_names_every_missing_producer(tmp_path: Path) -> None:
    s = Setup(tmp_path, _with_pages("BLS", "EUROSTAT", "BEA", "CENSUS", "DOL", "DESTATIS"))
    s.verify()
    assert s.load().detail == "pages à lire et à citer : ECB, FED"


def test_a_category_left_as_an_admitted_residual_risk_needs_no_page(tmp_path: Path) -> None:
    german = ("DE_CPI_PRELIMINARY", "DE_GDP_FLASH")
    s = Setup(tmp_path, _with_pages(*(p for p in PUBLIC if p != "DESTATIS"), residual=german))
    s.verify()
    assert s.load().refusal is None


def test_one_covered_category_is_enough_to_need_the_page(tmp_path: Path) -> None:
    s = Setup(tmp_path, _with_pages(*(p for p in PUBLIC if p != "DESTATIS"), residual=("DE_GDP_FLASH",)))
    s.verify()
    refused(s, CalendarRefusal.SOURCE_MISSING)


def test_a_missing_category_is_named_before_a_missing_page(tmp_path: Path) -> None:
    s = Setup(tmp_path, _with_pages(*(p for p in PUBLIC if p != "FED"), residual=("US_GDP",)))
    s.verify()
    refused(s, CalendarRefusal.COVERAGE_INSUFFICIENT)


def test_a_missing_page_is_named_before_missing_releases(tmp_path: Path) -> None:
    model = cs.release_list([], sources=tuple(cs.source(p) for p in PUBLIC if p != "FED"))
    s = Setup(tmp_path, model)
    s.verify()
    refused(s, CalendarRefusal.SOURCE_MISSING)
