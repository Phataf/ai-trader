"""Portée de simulation ouverte par la racine : ce que la base et le courtier disent d'eux-mêmes.

Le type du courtier est comparé exactement : un autre objet, ou une classe dérivée, qui se dit ``SIMULATED`` est refusé.
Le type de la base vient de sa lecture, jamais de l'appelant.
"""

from __future__ import annotations

import inspect
from dataclasses import replace
from decimal import Decimal
from typing import Any, cast

import pytest
from sqlalchemy import Engine

from tests.fake_broker_support import START
from tests.mt5_support import demo_config
from tests.simulation_support import SESSION, session_account
from traderia.control.simulation import SimulationScope, SimulationScopeError
from traderia.core.contracts import DataOrigin
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.fake_broker import FakeAccount, FakeBroker
from traderia.runtime.simulated_scope import open_simulation, simulation_scope
from traderia.storage.db.migrate import head_revision
from traderia.storage.db.settings import DatabaseSettings
from traderia.storage.db.simulation import DEV_SIM, DatabaseFacts

pytestmark = pytest.mark.unit

ACCOUNT = session_account()
SETTINGS = DatabaseSettings(host=DEV_SIM.host, port=DEV_SIM.port, database=DEV_SIM.database, sslmode="disable")
FACTS = DatabaseFacts(
    database=DEV_SIM.database,
    session_role="tia_control",
    current_role="tia_control",
    kind=EnvironmentKind.SIMULATION,
    revision=head_revision(),
)


def broker(kind: type[FakeBroker] = FakeBroker) -> FakeBroker:
    account = FakeAccount(login=ACCOUNT.login, server=ACCOUNT.server, balance=Decimal(100))
    return kind(clock=FixedClock(START), account=account, symbols=())


class Derived(FakeBroker):
    """Hérite de la provenance ``SIMULATED`` sans être le courtier construit par le service."""


class Claiming:
    data_origin = DataOrigin.SIMULATED


def opened(**over: Any) -> SimulationScope:
    values: dict[str, Any] = {
        "settings": SETTINGS,
        "facts": FACTS,
        "role": "tia_control",
        "broker": broker(),
        "account": ACCOUNT,
    }
    values.update(over)
    return simulation_scope(**values)


def test_the_real_facts_open_the_scope() -> None:
    assert opened().account_ref == SESSION


@pytest.mark.parametrize("other", [broker(Derived), Claiming(), None])
def test_only_the_broker_built_by_the_service_is_accepted(other: Any) -> None:
    with pytest.raises(SimulationScopeError, match="courtier"):
        opened(broker=other)


@pytest.mark.parametrize(
    ("over", "named"),
    [
        ({"facts": replace(FACTS, kind=EnvironmentKind.OPERATIONAL)}, "base"),
        ({"facts": replace(FACTS, kind=None)}, "base"),
        ({"facts": replace(FACTS, revision="0001")}, "cible"),
        ({"facts": replace(FACTS, database="traderia")}, "cible"),
        ({"settings": SETTINGS.model_copy(update={"port": 5432})}, "cible"),
        ({"role": "tia_exec"}, "cible"),
        ({"account": demo_config()}, "compte"),
    ],
)
def test_each_fact_read_by_the_root_can_refuse(over: dict[str, Any], named: str) -> None:
    with pytest.raises(SimulationScopeError, match=named):
        opened(**over)


def test_an_unreadable_base_refuses() -> None:
    def unreadable(engine: Engine) -> DatabaseFacts:
        raise OSError("lecture impossible")

    with pytest.raises(SimulationScopeError, match="cible"):
        open_simulation(
            cast(Engine, object()), SETTINGS, "tia_control", broker=broker(), account=ACCOUNT, read=unreadable
        )


def test_the_target_is_never_a_parameter() -> None:
    for function in (simulation_scope, open_simulation):
        assert "target" not in inspect.signature(function).parameters
