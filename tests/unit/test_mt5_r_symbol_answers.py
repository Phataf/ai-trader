"""Les quatre réponses en clair de la lecture de R : limite à l'achat, à la vente, stop joint, fin à heure précise.

Elles viennent des seuls réglages du symbole, sur le module simulé. Ces essais ne prouvent pas qu'XM accepterait un tel
ordre.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Final

import pytest

from tests.unit.test_mt5_r_symbol_launch import READING, Launch

pytestmark = pytest.mark.unit

YES: Final = {"limit_buy": "oui", "limit_sell": "oui", "stop_with_the_order": "oui", "end_at_an_exact_time": "oui"}


@pytest.fixture
def launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Launch:
    return Launch(tmp_path, monkeypatch, capsys)


def answers(launch: Launch, **raw: object) -> dict[str, Any]:
    def change(info: Any) -> None:
        for name, value in raw.items():
            setattr(info, name, value)

    launch.answer(change)
    code, report = launch.run()
    assert code == 0
    found: dict[str, Any] = report["answers"]
    return found


def test_everything_allowed_is_four_times_yes_in_one_reading(launch: Launch) -> None:
    assert answers(launch) == YES
    assert launch.module.calls == READING


@pytest.mark.parametrize(
    ("raw", "changed"),
    [
        ({"order_mode": 127 - 2}, {"limit_buy": "non", "limit_sell": "non"}),
        ({"order_mode": 2 + 16}, {}),
        ({"order_mode": 127 - 16}, {"stop_with_the_order": "non"}),
        ({"expiration_mode": 15 - 4}, {"end_at_an_exact_time": "non"}),
        ({"expiration_mode": 4}, {}),
        ({"expiration_mode": 8}, {"end_at_an_exact_time": "non"}),  # un jour précis n'est pas une heure précise
        ({"trade_mode": 0}, {"limit_buy": "non", "limit_sell": "non"}),
        ({"trade_mode": 1}, {"limit_sell": "non"}),
        ({"trade_mode": 2}, {"limit_buy": "non"}),
        ({"trade_mode": 3}, {"limit_buy": "non", "limit_sell": "non"}),
    ],
)
def test_each_answer_follows_its_own_setting(launch: Launch, raw: dict[str, int], changed: dict[str, str]) -> None:
    assert answers(launch, **raw) == YES | changed


@pytest.mark.parametrize("value", [0, -1, None, True, "4", 4.0, math.nan])
@pytest.mark.parametrize(
    ("field", "unknown"),
    [
        ("order_mode", ("limit_buy", "limit_sell", "stop_with_the_order")),
        ("expiration_mode", ("end_at_an_exact_time",)),
    ],
)
def test_a_zero_or_an_unreadable_setting_is_unknown_never_yes_nor_no(
    launch: Launch, field: str, unknown: tuple[str, ...], value: object
) -> None:
    """Zéro est aussi ce que rend un champ pas encore rempli."""
    assert answers(launch, **{field: value}) == YES | dict.fromkeys(unknown, "inconnu")


@pytest.mark.parametrize("value", [5, -1, None, 4.0])
def test_an_unknown_direction_leaves_both_limits_unknown(launch: Launch, value: object) -> None:
    assert answers(launch, trade_mode=value) == YES | {"limit_buy": "inconnu", "limit_sell": "inconnu"}


def test_a_missing_end_is_unknown_and_the_reading_is_incomplete(launch: Launch) -> None:
    launch.answer(lambda info: delattr(info, "expiration_mode"))
    _, report = launch.run()
    assert report["characteristics"]["expiration_mode"] is None and report["complete"] is False
    assert report["answers"]["end_at_an_exact_time"] == "inconnu"


@pytest.mark.parametrize(
    ("raw", "meaning"),
    [(4, "SPECIFIED"), (3, "GTC, DAY"), (8, "SPECIFIED_DAY"), (0, "aucun drapeau"), (20, "SPECIFIED, inconnue (16)")],
)
def test_the_ends_allowed_are_named_and_kept_raw(launch: Launch, raw: int, meaning: str) -> None:
    launch.answer(lambda info: setattr(info, "expiration_mode", raw))
    _, report = launch.run()
    assert (report["characteristics"]["expiration_mode"], report["meaning"]["expiration_mode"]) == (raw, meaning)


def test_a_refused_reading_answers_nothing(launch: Launch) -> None:
    launch.answer(lambda info: setattr(info, "visible", False))
    assert "answers" not in json.dumps(launch.refused("symbole", "SYMBOL_NOT_VISIBLE"))
