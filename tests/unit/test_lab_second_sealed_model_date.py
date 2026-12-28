"""Second segment scellé : aucune étape d'un modèle dont les connaissances atteignent le 2027-01-01.

Stratégie, modèles et notes fictifs. Rien n'ouvre un segment."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from tests.factories import strategy
from traderia.lab.registry.finalist_origin import FinalistOrigin, sealed_opening_refusals
from traderia.lab.research_period import FIRST_SEALED, SECOND_SEALED_START

pytestmark = pytest.mark.unit

SECOND = (SECOND_SEALED_START, datetime(2027, 6, 20, tzinfo=UTC))
LAST_ADMITTED, FIRST_REFUSED = date(2026, 12, 31), date(2027, 1, 1)
JUDGED = strategy(
    strategy_id="scripted-test", strategy_version="1.0.0", artifact_sha256="a" * 64, config_sha256="b" * 64
)


def refusals(cutoffs: list[date], period: tuple[datetime, datetime]) -> tuple[str, ...]:
    steps = [
        {
            "work": "WRITTEN" if number == 0 else "TUNED",
            "author": "DEVELOPER",
            "done_on": date(2027, 2, 1),
            "model": "fictitious-model-1",
            "knowledge_cutoff": cutoff,
            "evidence": "commit fictif",
        }
        for number, cutoff in enumerate(cutoffs)
    ]
    origin = FinalistOrigin.model_validate(
        {
            "strategy_id": JUDGED.strategy_id,
            "strategy_version": JUDGED.strategy_version,
            "artifact_sha256": JUDGED.artifact_sha256,
            "config_sha256": JUDGED.config_sha256,
            "steps": steps,
        }
    )
    return sealed_opening_refusals(origin, strategy=JUDGED, start=period[0], end=period[1])


def test_a_model_that_stops_the_day_before_the_second_segment_is_admitted() -> None:
    assert refusals([LAST_ADMITTED, LAST_ADMITTED], SECOND) == ()


@pytest.mark.parametrize("position", [1, 2, 3])
def test_one_step_that_reaches_the_second_segment_closes_it(position: int) -> None:
    """L'écriture compte comme les réglages, quelle que soit sa place."""
    cutoffs = [LAST_ADMITTED] * 3
    cutoffs[position - 1] = FIRST_REFUSED
    [refusal] = refusals(cutoffs, SECOND)
    assert f"étape {position}, " in refusal and "2027-01-01" in refusal and "aucun des deux segments" in refusal


def test_the_limit_is_the_first_day_of_the_segment_not_the_first_day_opened() -> None:
    late_opening = (datetime(2027, 3, 1, tzinfo=UTC), SECOND[1])
    assert len(refusals([FIRST_REFUSED], late_opening)) == 1


def test_a_strategy_written_by_a_model_that_knows_the_summer_waits_for_the_second_segment() -> None:
    [refusal] = refusals([date(2026, 10, 31)], FIRST_SEALED)
    assert "étape 1, " in refusal and "second segment seulement" in refusal
    assert refusals([date(2026, 10, 31)], SECOND) == ()


def test_a_model_that_knows_the_second_segment_has_no_segment_left() -> None:
    [refusal] = refusals([FIRST_REFUSED], FIRST_SEALED)
    assert "aucun des deux segments" in refusal
