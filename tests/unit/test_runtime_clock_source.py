"""Qui construit un convertisseur d'heure dans la racine vérifie sa source au démarrage.

``runtime/held_positions.py`` convertit l'heure d'ouverture d'une position sans connaître sa source. Un compte déclaré
en UTC à tort y rendrait donc une heure fausse de plusieurs heures, sans aucune erreur. La racine le refuse en
assemblant ses pièces, jamais au moment d'une sortie.
"""

from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.simulated_service_support import Bench
from tests.simulation_support import SESSION
from traderia.control.simulation import SimulationScope
from traderia.core.contracts.enums import DataOrigin
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.timestamps import ClockError, TimestampNormalizer
from traderia.runtime.simulated_service import SimulatedService

pytestmark = pytest.mark.unit

RUNTIME = Path(__file__).resolve().parents[2] / "src" / "traderia" / "runtime"


def _called(tree: ast.Module) -> set[str]:
    """Noms appelés, avec ou sans objet devant."""
    functions = [node.func for node in ast.walk(tree) if isinstance(node, ast.Call)]
    return {f.id for f in functions if isinstance(f, ast.Name)} | {
        f.attr for f in functions if isinstance(f, ast.Attribute)
    }


def test_every_root_module_that_builds_a_normalizer_checks_its_source() -> None:
    called = {path.name: _called(ast.parse(path.read_text(encoding="utf-8"))) for path in RUNTIME.rglob("*.py")}
    builders = {name for name, names in called.items() if "TimestampNormalizer" in names}
    assert builders  # sinon l'essai ne prouve rien
    assert {name for name in builders if "require_source" not in called[name]} == set()


def _blind_scope(_broker: object, account: Any) -> SimulationScope:
    """Une portée qui se trompe sur le courtier : le contrôle de l'heure reste alors le seul."""
    return SimulationScope(
        environment=EnvironmentKind.SIMULATION,
        broker_origin=DataOrigin.SIMULATED,
        account=account,
        target_refusals=(),
    )


def test_a_source_that_is_not_simulated_is_refused_before_the_session_begins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench, converted = Bench(monkeypatch, tmp_path), list[int]()
    bench.sign(SESSION)
    monkeypatch.setattr(FakeBroker, "data_origin", property(lambda _broker: DataOrigin.EXTERNAL_HISTORICAL))
    monkeypatch.setattr(TimestampNormalizer, "to_utc_msc", lambda _clock, raw_msc: converted.append(raw_msc))
    stores = replace(bench.stores(), open_scope=_blind_scope)
    with pytest.raises(ClockError):
        SimulatedService(bench.settings, stores, bench.clock, bench.world).start(SESSION)
    assert converted == []
    assert bench.sessions() == ()
    assert bench.base.locked_by is None and not bench.base.leases
