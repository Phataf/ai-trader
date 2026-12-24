"""Présence de la table des issues d'entrée (preuve d'audit), lue sous ``tia_ui`` sans aucun droit nouveau.

L'API doit démarrer sur une base qui ne la porte pas : la lecture ne passe que par le catalogue. Le test reste vrai
avant et après la migration qui crée la table.
"""

from __future__ import annotations

import pytest

from tests.pg_support import PgTestDatabase
from traderia.api import simulation_chain
from traderia.storage.db import roles as r

pytestmark = pytest.mark.integration


def test_the_presence_of_a_relation_is_read_under_tia_ui_without_any_grant(pg_db: PgTestDatabase) -> None:
    with pg_db.child() as database:
        ui = database.as_role(r.UI_ROLE)
        with ui.connect() as connection:
            assert simulation_chain.relation_exists(connection, "tia.trade_intents") is True
            assert simulation_chain.relation_exists(connection, "tia.no_such_relation") is False
        with database.engine.connect() as connection:
            expected = simulation_chain.relation_exists(connection, simulation_chain.ENTRY_OUTCOMES)
        assert simulation_chain.PgSimulationReads(ui).simulation_rows().outcomes_recorded is expected
