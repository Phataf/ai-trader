"""Contrôle d'activité 1.0.0 de la règle H1 2.0.0 : le nombre de ticks seulement, aucun prix. L'activité de Londres
et de New York doit se décaler comme la base le prévoit ; le contrôle ne peut que refuser. Jeux fictifs."""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path

import pytest

from tests.h1_fictitious import fictitious_bars
from traderia.lab.data import LabDataError
from traderia.lab.data.external.h1 import EASTERN_EUROPE, NEW_YORK_PLUS_7
from traderia.lab.data.external.h1_activity import (
    ActivityResult,
    WindowResult,
    activity,
    read_ticks,
    window_verdict,
)

YEARS = (date(2024, 1, 7), date(2025, 12, 14))
EXPECTED = {"eastern_europe": (0, -1, EASTERN_EUROPE), "new_york_plus_7": (1, 0, NEW_YORK_PLUS_7)}


@pytest.mark.parametrize("server", sorted(EXPECTED))
@pytest.mark.parametrize("seed", [0, 1])
def test_the_shifts_of_the_two_bases(server: str, seed: int) -> None:
    """Sens du décalage : une activité arrivée une heure plus tôt à l'heure du serveur donne -1 h."""
    result = activity(fictitious_bars(server, *YEARS, seed=seed))
    european, american, base = EXPECTED[server]
    assert (result.european.shift, result.american.shift, result.matched) == (european, american, base)
    assert result.gap_weeks == 8 and result.reference_weeks > 80


@pytest.mark.parametrize("shape", ["flat", "ramp"])
@pytest.mark.parametrize("server", sorted(EXPECTED))
def test_a_profile_without_a_shape_never_concludes(server: str, shape: str) -> None:
    result = activity(fictitious_bars(server, *YEARS, shape=shape))
    assert result.european == WindowResult(shift=None, agreeing=0, weeks=8)
    assert result.american == WindowResult(shift=None, agreeing=0, weeks=8)
    assert result.matched is None


@pytest.mark.parametrize(
    ("wins", "shift", "agreeing"),
    [
        ([-1, -1, -1, -1, None], -1, 4),  # quatre sur cinq : juste au seuil
        ([-1, -1, -1, 0, None], None, 3),
        ([0] * 8 + [1, None], 0, 8),
        ([0] * 7 + [1, 1, None], None, 7),
        ([None, None], None, 0),
        ([], None, 0),
    ],
)
def test_four_weeks_out_of_five(wins: list[int | None], shift: int | None, agreeing: int) -> None:
    assert window_verdict(wins) == WindowResult(shift=shift, agreeing=agreeing, weeks=len(wins))


def test_too_few_gap_weeks_is_not_conclusive() -> None:
    result = activity(fictitious_bars("eastern_europe", date(2025, 1, 5), date(2025, 4, 6)))
    assert result.gap_weeks == 3
    assert result.european.shift is None and result.american.shift is None and result.matched is None


@pytest.mark.parametrize(("european", "american"), [(0, 0), (1, -1), (-1, -1), (None, -1), (1, None)])
def test_any_other_pair_of_shifts_is_not_conclusive(european: int | None, american: int | None) -> None:
    result = ActivityResult(
        reference_weeks=10,
        gap_weeks=4,
        excluded_weeks=2,
        european=WindowResult(european, 4, 4),
        american=WindowResult(american, 4, 4),
    )
    assert result.matched is None


def test_a_dominant_london_close_refuses_and_never_names_the_other_basis() -> None:
    """Essai comparé avant de figer : avec un pic à 18:00 sur un serveur d'Europe de l'Est, la fenêtre américaine
    approuvée (14:00-18:00) ne retrouve pas -1 h. Le contrôle refuse alors ; il n'annonce jamais New York + 7 h."""
    result = activity(fictitious_bars("eastern_europe", *YEARS, shape="london_close"))
    assert result.american.shift != -1
    assert result.matched is None


def test_the_five_lines_show_counts_and_shifts_only() -> None:
    lines = activity(fictitious_bars("eastern_europe", *YEARS)).lines()
    assert lines == (
        "contrôle d'activité 1.0.0 (nombre de ticks seulement, aucun prix)",
        lines[1],
        "fenêtre européenne : décalage 0 ; semaines d'accord 8/8",
        "fenêtre américaine : décalage -1 h ; semaines d'accord 8/8",
        "résultat : concorde avec Europe de l'Est",
    )
    assert re.fullmatch(
        r"semaines de référence : \d+ ; semaines d'écart : 8 ; semaines écartées \(fêtes, partielles\) : \d+", lines[1]
    )
    assert not re.search(r"\d{4}-\d{2}-\d{2}", " ".join(lines))


def test_only_the_time_and_the_tick_count_are_read(tmp_path: Path) -> None:
    path = tmp_path / "EURUSD_M15.csv"
    path.write_text(
        "datetime,open,high,low,close,tick_volume,spread,real_volume\n"
        "2024-03-18 00:00:00,x,x,x,x,12,x,x\n"
        "2024-03-18 00:15:00,x,x,x,x,7,x,x\n",
        encoding="utf-8",
    )
    at = datetime(2024, 3, 18)  # noqa: DTZ001 - heure du serveur, sans fuseau
    assert read_ticks(path) == [(at, 12), (at.replace(minute=15), 7)]


@pytest.mark.parametrize("ticks", ["", "-1", "1.5", "x"])
def test_an_unreadable_tick_count_is_refused_without_being_shown(tmp_path: Path, ticks: str) -> None:
    path = tmp_path / "EURUSD_M15.csv"
    path.write_text(
        f"datetime,open,high,low,close,tick_volume,spread,real_volume\n2024-03-18 00:00:00,1,2,3,4,{ticks},1,0\n",
        encoding="utf-8",
    )
    with pytest.raises(LabDataError, match=r"^nombre de ticks illisible dans le fichier M15$"):
        read_ticks(path)
