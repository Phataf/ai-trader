"""Segment scellé et origine d'une finaliste : date de connaissances tardive, code ou réglages changés depuis la note.

Stratégie, modèles et notes fictifs. Rien n'ouvre un segment."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.factories import strategy
from traderia.core.contracts.orders import StrategyRef
from traderia.lab.registry.finalist_origin import FinalistOrigin, sealed_opening_refusals
from traderia.lab.research_period import FIRST_SEALED, SECOND_SEALED_START
from traderia.strategies.composition import source_sha256

pytestmark = pytest.mark.unit

SRC = Path(__file__).resolve().parents[2] / "src" / "traderia"
FIRST_START, FIRST_END = FIRST_SEALED
SECOND_END = SECOND_SEALED_START + timedelta(days=170)
EARLY, LATE = date(2026, 6, 30), date(2026, 7, 1)
CODE, SETTINGS, OTHER = "a" * 64, "b" * 64, "c" * 64
JUDGED = strategy(strategy_id="scripted-test", strategy_version="1.0.0", artifact_sha256=CODE, config_sha256=SETTINGS)


def step(cutoff: date | str, work: str = "TUNED") -> dict[str, Any]:
    return {
        "work": work,
        "author": "DEVELOPER",
        "done_on": date(2026, 12, 12),
        "model": "aucun" if cutoff == "aucun" else "fictitious-model-1",
        "knowledge_cutoff": cutoff,
        "evidence": "commit fictif",
    }


def note(*cutoffs: date | str, **changes: Any) -> FinalistOrigin:
    first, *others = cutoffs or (EARLY,)
    fields: dict[str, Any] = {
        "strategy_id": "scripted-test",
        "strategy_version": "1.0.0",
        "artifact_sha256": CODE,
        "config_sha256": SETTINGS,
        "steps": (step(first, "WRITTEN"), *(step(cutoff) for cutoff in others)),
    }
    return FinalistOrigin.model_validate({**fields, **changes})


def refusals(
    origin: FinalistOrigin | None,
    start: datetime = FIRST_START,
    end: datetime = FIRST_END,
    judged: StrategyRef = JUDGED,
) -> tuple[str, ...]:
    return sealed_opening_refusals(origin, strategy=judged, start=start, end=end)


def test_a_model_that_stops_the_day_before_the_first_segment_is_admitted() -> None:
    assert refusals(note(EARLY, EARLY, "aucun")) == ()


@pytest.mark.parametrize("position", [1, 2, 3, 4])
def test_one_late_step_alone_closes_the_first_segment(position: int) -> None:
    """L'écriture compte comme les réglages, quelle que soit sa place."""
    cutoffs = [EARLY] * 4
    cutoffs[position - 1] = LATE
    [refusal] = refusals(note(*cutoffs))
    assert f"étape {position}, " in refusal and "2026-07-01" in refusal and "second segment seulement" in refusal


def test_every_late_step_is_named() -> None:
    assert len(refusals(note(LATE, EARLY, date(2026, 10, 31)))) == 2


def test_the_segment_is_read_from_the_dates() -> None:
    """Une période commencée avant le second suit la règle du premier, même commencée tard ou débordant sur 2027."""
    late = note(EARLY, date(2026, 10, 31))
    for start, end in (
        (FIRST_START, FIRST_END),
        (datetime(2026, 11, 2, tzinfo=UTC), FIRST_END),
        (datetime(2026, 11, 2, tzinfo=UTC), SECOND_END),
    ):
        assert len(refusals(late, start, end)) == 1
    assert refusals(late, SECOND_SEALED_START, SECOND_END) == ()


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (FIRST_START, FIRST_START),
        (FIRST_END, FIRST_START),
        (SECOND_END, SECOND_SEALED_START),
        (FIRST_START - timedelta(minutes=1), FIRST_END),
        (FIRST_END, SECOND_END),
        (SECOND_SEALED_START - timedelta(minutes=1), SECOND_END),
    ],
)
def test_a_period_outside_the_sealed_days_is_refused(start: datetime, end: datetime) -> None:
    [refusal] = refusals(note(), start, end)
    assert "hors des segments scellés" in refusal


@pytest.mark.parametrize(
    ("changes", "judged", "named"),
    [
        ({"artifact_sha256": None}, JUDGED, "absente de la note (code)"),
        ({"config_sha256": None}, JUDGED, "absente de la note (réglages)"),
        ({}, JUDGED.model_copy(update={"artifact_sha256": OTHER}), "changée depuis sa note (code)"),
        ({}, JUDGED.model_copy(update={"config_sha256": OTHER}), "changée depuis sa note (réglages)"),
    ],
)
@pytest.mark.parametrize(("start", "end"), [FIRST_SEALED, (SECOND_SEALED_START, SECOND_END)])
def test_a_strategy_changed_since_its_note_is_refused_in_both_segments(
    changes: dict[str, Any], judged: StrategyRef, named: str, start: datetime, end: datetime
) -> None:
    [refusal] = refusals(note(**changes), start, end, judged)
    assert named in refusal


def test_what_opening_refusals_already_refuses_is_said_once() -> None:
    [missing] = refusals(None)
    [other] = refusals(note(strategy_version="1.0.1"))
    [unknown] = refusals(note(EARLY, "inconnue"))
    assert "absente" in missing and "autre version" in other and "fin des connaissances inconnue" in unknown


@pytest.mark.parametrize("changed", ["trend_breakout.py", "components.py", "composition.py"])
def test_the_code_hash_sees_a_shared_component(tmp_path: Path, changed: str) -> None:
    names = ("components.py", "composition.py", "trend_breakout.py")
    for name in names:
        (tmp_path / name).write_bytes((SRC / "strategies" / name).read_bytes())
    paths = [tmp_path / name for name in names]
    before = source_sha256(paths)
    (tmp_path / changed).write_bytes((tmp_path / changed).read_bytes() + b"# retouche\n")
    assert source_sha256(paths) != before


def test_no_code_asks_the_shorter_question() -> None:
    """``opening_refusals`` ne regarde ni la date ni les empreintes : aucun autre fichier de ``src`` ne la nomme, ni par
    son nom, ni par son module."""
    named = {
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if re.search(r"\bopening_refusals\b", path.read_text(encoding="utf-8"))
    }
    assert named == {"lab/registry/finalist_origin.py"}
