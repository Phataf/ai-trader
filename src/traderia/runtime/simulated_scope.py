"""Ouverture de la portée de simulation : ce que la base et le courtier disent d'eux-mêmes (ADR 0044).

Aucune règle n'est écrite ici. ``control.simulation`` refuse un fait faux ou absent, ``storage.db.simulation`` compare
la cible à DEV-SIM. Ce module lit et transmet :

- le type du courtier est comparé **exactement** à ``FakeBroker`` : une classe dérivée, ou un autre objet qui se dit
  ``SIMULATED``, ne transmet aucune provenance ;
- une base illisible ne transmet ni type ni cible ;
- la cible n'est pas un paramètre : c'est toujours DEV-SIM.
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import Engine

from traderia.config.accounts import SimulatedAccountConfig
from traderia.control.simulation import SimulationScope
from traderia.mt5.fake_broker import FakeBroker
from traderia.observability.logging import get_logger
from traderia.storage.db.settings import DatabaseSettings
from traderia.storage.db.simulation import DatabaseFacts, read_database_facts, simulation_refusals

_log = get_logger(__name__)


def simulation_scope(
    *,
    settings: DatabaseSettings,
    facts: DatabaseFacts | None,
    role: str,
    broker: object,
    account: SimulatedAccountConfig,
) -> SimulationScope:
    """``SimulationScopeError`` au moindre écart. ``facts`` vaut ``None`` si la base n'a pas pu être lue."""
    return SimulationScope(
        environment=None if facts is None else facts.kind,
        broker_origin=broker.data_origin if type(broker) is FakeBroker else None,
        account=account,
        target_refusals=None if facts is None else simulation_refusals(settings, facts, role),
    )


def open_simulation(
    engine: Engine,
    settings: DatabaseSettings,
    role: str,
    *,
    broker: object,
    account: SimulatedAccountConfig,
    read: Callable[[Engine], DatabaseFacts] = read_database_facts,
) -> SimulationScope:
    try:
        facts = read(engine)
    except Exception as error:  # lecture impossible : la portée refuse ci-dessous, jamais en silence
        _log.critical("runtime.simulation_base_unread", error_type=type(error).__name__)
        facts = None
    return simulation_scope(settings=settings, facts=facts, role=role, broker=broker, account=account)


__all__ = ["open_simulation", "simulation_scope"]
