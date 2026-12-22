"""Constats du contrôle qualité sur une série ``M15`` : figés à l'identique.

La journée du serveur ne concerne que la ``D1``. Ces constats ont été relevés avant qu'elle existe ; une différence,
même d'un mot, ferait relire autrement les jeux ``M15`` déjà contrôlés. Données fictives."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from traderia.core.contracts import Bar, DataOrigin
from traderia.lab.data import check_bars

pytestmark = pytest.mark.unit

STEP = timedelta(minutes=15)
OPENING = datetime(2024, 2, 18, 22, tzinfo=UTC)  # dimanche 17 h à New York ; l'heure change le 10 mars
POINT = Decimal("0.00001")


def week(opening: datetime, first: int) -> list[Bar]:
    """Cinq journées de 96 barres, en dents de scie : aucun hasard."""
    bars = []
    for index in range(480):
        place = first + index
        base = Decimal("1.10000") + POINT * (place * 7 % 40)
        bars.append(
            Bar(
                account_ref="sim-lab",
                symbol="TEST",
                timeframe="M15",
                open_time_utc=opening + index * STEP,
                open=base,
                high=base + 12 * POINT,
                low=base - 9 * POINT,
                close=base + POINT * (place % 5),
                tick_volume=100 + place % 11,
                spread_points=9,
                data_origin=DataOrigin.SIMULATED,
            )
        )
    return bars


def clean() -> list[Bar]:
    """Six semaines, changement d'heure compris."""
    openings = [OPENING + timedelta(weeks=n) - timedelta(hours=1 if n >= 3 else 0) for n in range(6)]
    return [bar for n, opening in enumerate(openings) for bar in week(opening, 480 * n)]


def damaged() -> list[Bar]:
    bars = clean()
    bars[100] = bars[100].model_copy(update={"open_time_utc": bars[100].open_time_utc + timedelta(minutes=1)})
    bars[200] = bars[200].model_copy(update={"high": Decimal("1.90000")})
    bars[300] = bars[300].model_copy(update={"spread_points": 900, "tick_volume": 0})
    return [*bars[:600], *bars[620:]]  # cinq heures manquent


def seen(bars: list[Bar]) -> list[tuple[str, str, int, str]]:
    return [(f.check, f.severity, f.count, f.detail) for f in check_bars(bars, symbol="TEST", timeframe="M15")]


def test_a_sound_series_has_no_finding() -> None:
    assert len(clean()) == 2880
    assert seen(clean()) == []


def test_each_defect_keeps_its_severity_its_count_and_its_words() -> None:
    assert seen(damaged()) == [
        ("MISALIGNED", "ERROR", 1, "ouverture non alignée sur M15"),
        ("GAP", "INFO", 20, "20 barres manquantes hors fin de semaine (2 interruptions)"),
        (
            "GAP",
            "WARNING",
            1,
            "interruptions de plus de 120 min hors fin de semaine (la plus longue : 315 min)",
        ),
        ("OUTLIER", "WARNING", 1, "amplitudes de barre aberrantes"),
        ("SPREAD_ANOMALY", "WARNING", 1, "spread au-delà de 10.0 fois la médiane"),
        ("VOLUME_ANOMALY", "INFO", 1, "barres sans tick"),
    ]
