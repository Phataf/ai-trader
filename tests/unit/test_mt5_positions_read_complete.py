"""The adapter never returns part of a positions read (1.7.3, two complete readings).

An empty answer from ``positions_get`` is already a typed failure (``test_mt5_adapter``). This file covers the other
way a read could be partial: one row that cannot be converted. The whole read then fails, and no shorter list is
returned, so a position that is still there can never look gone.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from tests.fake_broker_support import LOGIN, PASSWORD, SERVER
from tests.mt5_support import make_adapter

pytestmark = pytest.mark.unit


def row(ticket: object, **override: Any) -> SimpleNamespace:
    fields: dict[str, Any] = {
        "ticket": ticket,
        "identifier": ticket,
        "symbol": "EURUSD",
        "type": 0,
        "volume": 0.01,
        "price_open": 1.1,
        "price_current": 1.1,
        "sl": 1.09,
        "tp": 0.0,
        "time": 0,
        "time_msc": 0,
        "magic": 0,
        "comment": "",
        "profit": 0.0,
        "swap": 0.0,
        "reason": 0,
    }
    fields.update(override)
    return SimpleNamespace(**fields)


def test_two_good_rows_give_both_positions(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, sim, _ = make_adapter()
    adapter.connect(LOGIN, SERVER, PASSWORD)
    monkeypatch.setattr(sim, "positions_get", lambda **_: (row(1), row(2)))
    assert [p.ticket for p in adapter.positions()] == [1, 2]


@pytest.mark.parametrize(
    "bad",
    [
        SimpleNamespace(ticket=2),  # ligne tronquée
        row("x"),  # identifiant illisible
    ],
)
def test_one_unreadable_row_fails_the_whole_read(bad: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, sim, _ = make_adapter()
    adapter.connect(LOGIN, SERVER, PASSWORD)
    monkeypatch.setattr(sim, "positions_get", lambda **_: (row(1), bad))
    with pytest.raises((AttributeError, ValueError)):
        adapter.positions()
