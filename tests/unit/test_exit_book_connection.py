"""Une écriture au carnet des sorties n'a plus sa propre limite de durée : celle de sa connexion doit donc exister.

``PgExitDutyStore.append`` est une seule instruction, qui ne peut pas raccourcir sa propre durée. Le service donne dix
secondes au plus à chaque instruction de ses connexions ; l'effet sur le serveur se prouve dans
``tests/integration/test_pg_service_limits.py``. Aucune connexion ne s'ouvre ici.

Un nouvel endroit qui nomme ce carnet s'ajoute ici, avec la preuve que sa connexion porte la même limite.
"""

from __future__ import annotations

import ast
from typing import Any

import pytest
from sqlalchemy import Engine

from tests.factories import NOW
from tests.simulated_service_support import ROOT
from tests.unit.test_runtime_service_limits import LIMITS, accepted, given
from traderia.config.simulation_market import SimulationMarket
from traderia.control import exit_store_pg
from traderia.control.exit_store_pg import PgExitDutyStore
from traderia.core.ports import Clock, FixedClock
from traderia.runtime import entry_point, simulated_stores
from traderia.runtime.simulated_service import SimulatedWorld

pytestmark = pytest.mark.unit


def test_the_connection_that_writes_the_book_carries_the_ten_second_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    given_to_the_book: list[dict[str, str]] = []

    class Noted(PgExitDutyStore):
        def __init__(self, engine: Engine, **over: Any) -> None:
            given_to_the_book.append(given(engine))
            super().__init__(engine, **over)

    def no_market(market: SimulationMarket, clock: Clock) -> SimulatedWorld:
        raise AssertionError("aucun marché ne s'ouvre ici")

    monkeypatch.setattr(simulated_stores, "PgExitDutyStore", Noted)
    monkeypatch.setattr(entry_point, "open_simulation_engine", accepted)
    with entry_point.opened_service(FixedClock(NOW), open_market=no_market):
        assert given_to_the_book == [LIMITS]
    assert LIMITS["statement_timeout"] == "10s"


def test_only_two_places_name_the_book() -> None:
    """Toute mention compte : un import renommé, ou ``partial(PgExitDutyStore, ...)``, construirait aussi un carnet.
    La limite de la connexion du service XM se prouve dans ``tests/unit/test_xm_stores.py``."""
    source, name = ROOT / "src/traderia", PgExitDutyStore.__name__
    users = {
        path.relative_to(source).as_posix()
        for path in source.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if (isinstance(node, ast.Name) and node.id == name)
        or (isinstance(node, ast.alias) and node.name == name)
        or (isinstance(node, ast.Attribute) and node.attr == name)
    }
    assert users == {"runtime/simulated_stores.py", "runtime/xm_stores.py"}


def test_a_write_asks_for_no_duration_of_its_own() -> None:
    """Sinon, la phrase du module qui renvoie à la connexion serait fausse."""
    assert "statement_timeout" not in exit_store_pg._APPEND.text
