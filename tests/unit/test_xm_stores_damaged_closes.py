"""Le vrai service reçoit les deux vraies lectures d'une fermeture abîmée (``runtime.xm_stores``).

``ControlSide`` les exige, sans dire lesquelles : une lecture qui ne rend jamais rien la contenterait. Aucune connexion
ne s'ouvre.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import Engine

from tests.simulation_support import SESSION
from tests.unit.test_runtime_service_limits import LIMITS, given
from tests.unit.test_xm_stores import opened
from traderia.runtime import xm_stores
from traderia.storage.db.lost_closes import PgLostCloses
from traderia.storage.db.records import ContractStore

pytestmark = pytest.mark.unit


def test_the_service_receives_both_readings_on_a_limited_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sans limite, un audit très long retiendrait la boucle, donc toutes les fermetures."""
    seen: dict[str, dict[str, str]] = {}

    class Lost(PgLostCloses):
        def __init__(self, engine: Engine, **over: Any) -> None:
            seen["audit"] = given(engine)
            super().__init__(engine, **over)

    class Store(ContractStore):
        def __init__(self, engine: Engine, **over: Any) -> None:
            seen["lignes"] = given(engine)
            super().__init__(engine, **over)

    monkeypatch.setattr(xm_stores, "PgLostCloses", Lost)
    monkeypatch.setattr(xm_stores, "ContractStore", Store)
    side = opened(SESSION)
    assert isinstance(side.lost_closes, Lost) and seen["audit"] == LIMITS
    assert getattr(side.damaged_closes, "__func__", None) is ContractStore.damaged_closes
    assert seen["lignes"] == LIMITS
