"""Défauts de données ouverts (``open_defects``) : constats d'un rapport de qualité que rien n'explique encore. Barres
fictives ; aucun calendrier ni horaire n'est celui de XM.

Lecture de ``data_quality_resolved`` : seule la valeur ``true`` vaut une résolution ; une clé absente, nulle ou d'un
autre type interdit toute conclusion ``MARKET`` (une valeur inconnue n'est jamais favorable)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest

from tests.contract.test_lab_contracts import result_data
from tests.lab_backtest_support import CLOCK_START, MONDAY, bar
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import DataQualityReport, ExperimentResult, QualityFinding, quality_verdict
from traderia.core.ids import uuid7
from traderia.lab.data import CHECKER_VERSION, DEFAULT_THRESHOLDS, check_bars, open_defects
from traderia.lab.registry.conclusions import (
    conclusion_refusals,
    evidence_refusals,
    has_evidence_prudence,
    has_open_data_defect,
)

ABSENT = "<absente>"
"""Sentinelle : la clé n'est pas écrite."""

H1 = timedelta(hours=1)
OPENING = MONDAY - 3 * H1  # dimanche 21 h UTC


def is_open(moment: datetime) -> bool:
    return (moment - OPENING) % timedelta(days=7) < timedelta(days=5)


def report_of(findings: list[QualityFinding]) -> DataQualityReport:
    return DataQualityReport(
        report_id=uuid7(),
        dataset_id="sim-test",
        dataset_version="1.0.0",
        content_sha256="a" * 64,
        data_origin=DataOrigin.SIMULATED,
        checked_at=CLOCK_START,
        checker_version=CHECKER_VERSION,
        rows_checked=1,
        thresholds=DEFAULT_THRESHOLDS.as_dict(),
        findings=tuple(findings),
        verdict=quality_verdict(findings),
    )


def checked(weeks: int, keep: Callable[[datetime], bool] = lambda _: True) -> DataQualityReport:
    opens = [m for i in range(weeks * 7 * 24) if is_open(m := OPENING + H1 * i) and keep(m)]
    prices = [f"{100 + (i * 7 % 5) / 100:.2f}" for i in range(len(opens))]
    bars = [bar(m, p, "100.10", "99.90", p, spread=10) for m, p in zip(opens, prices, strict=True)]
    return report_of(
        check_bars(bars, symbol="TEST", timeframe="H1", has_spread=True, has_volume=True, thresholds=DEFAULT_THRESHOLDS)
    )


def out(first_day: int, days: int) -> Callable[[datetime], bool]:
    """Panne de ``days`` journées ouvertes à 21 h UTC, ``first_day`` journées après la quatrième ouverture."""
    start = OPENING + timedelta(days=21 + first_day)
    return lambda moment: not start <= moment < start + timedelta(days=days)


def test_a_regular_history_has_no_open_defect() -> None:
    assert open_defects(checked(8)) == ()


@pytest.mark.parametrize(
    ("first_day", "days"),
    [(2, 1), (4, 1), (3, 2), (0, 1), (0, 5)],
    ids=["mercredi", "vendredi", "jeudi et vendredi", "lundi", "semaine entière"],
)
def test_every_outage_of_a_day_or_more_stays_open(first_day: int, days: int) -> None:
    (defect,) = open_defects(checked(8, out(first_day, days)))
    assert (defect.check, defect.severity) == ("GAP", "WARNING")


def test_an_unknown_weekly_habit_is_open_even_as_a_mere_information() -> None:
    """Trop peu de semaines pour connaître la fermeture habituelle : une panne collée au week-end serait invisible."""
    report = checked(4)
    assert report.verdict == "PASS"
    (defect,) = open_defects(report)
    assert (defect.severity, "non établie" in defect.detail) == ("INFO", True)


def test_a_short_interruption_is_an_information_and_stays_closed() -> None:
    hole = OPENING + timedelta(days=22, hours=5)
    report = checked(8, lambda moment: moment != hole)
    assert [f.severity for f in report.findings] == ["INFO"] and open_defects(report) == ()


@pytest.mark.parametrize(
    ("check", "severity", "is_defect"),
    [
        ("TIMEZONE", "WARNING", True),
        ("OUTLIER", "WARNING", True),
        ("COVERAGE", "WARNING", True),
        ("INVALID_ROW", "ERROR", True),
        ("VOLUME_ANOMALY", "INFO", False),
    ],
)
def test_any_warning_or_error_is_open(check: str, severity: str, is_defect: bool) -> None:
    finding = QualityFinding.model_validate({"check": check, "severity": severity, "count": 1, "detail": "fictif"})
    assert open_defects(report_of([finding])) == ((finding,) if is_defect else ())


def concluding(resolved: Any, decision: str = "SUPPORTED") -> ExperimentResult:
    """Résultat ``MARKET`` qui conclut, de prudence justifiée et au jour du serveur mesuré ; seule la clé varie."""
    metrics: dict[str, Any] = {
        "mean-r": 0.1,
        "execution_prudence": "VERIFIED",
        "execution_costs": "PARTIALLY_DECLARED",
        "server_day_measured": True,
    }
    if resolved != ABSENT:
        metrics["data_quality_resolved"] = resolved
    return ExperimentResult.model_validate(result_data(decision=decision, metrics=metrics))


@pytest.mark.parametrize("resolved", [ABSENT, None, False, "true", 1])
def test_an_unknown_data_quality_is_never_a_resolution(resolved: Any) -> None:
    for decision in ("SUPPORTED", "NOT_SUPPORTED"):
        unknown = concluding(resolved, decision)
        assert unknown.claim == "MARKET"
        assert has_open_data_defect(unknown)
        assert not has_evidence_prudence(unknown)
        assert any("défaut de données" in reason for reason in conclusion_refusals(unknown))
    supported = concluding(resolved)
    assert evidence_refusals([supported.experiment_id], [supported])


def test_only_an_explicit_true_is_a_resolved_data_quality() -> None:
    resolved = concluding(True)
    assert not has_open_data_defect(resolved)
    assert has_evidence_prudence(resolved)
    assert conclusion_refusals(resolved) == []
    assert evidence_refusals([resolved.experiment_id], [resolved]) == []
