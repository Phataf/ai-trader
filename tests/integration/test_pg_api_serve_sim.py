"""Garde de ``traderia api serve-sim`` sur une vraie base jetable, sous ``tia_ui``.

La seule lecture de plus qu'elle admet est celle que l'administrateur de DEV-SIM pose sur ``public.alembic_version`` :
les libellés attendus sont comparés à ceux du vrai catalogue. L'API du propriétaire, elle, refuse toujours cette
lecture. La cible de la base jetable n'est pas celle de DEV-SIM : la garde commune reçoit la sienne.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.pg_support import PgTestDatabase
from traderia.api.serve import ApiServeRefusedError
from traderia.api.simulation_serve import ALEMBIC_READS, open_simulation_api_engine
from traderia.api.startup_rights import simulation_rights_deviations
from traderia.cli.api import check_role
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db import migrate
from traderia.storage.db import roles as r
from traderia.storage.db.simulation import (
    SimulationDatabaseRefusedError,
    SimulationTarget,
    read_database_facts,
    simulation_refusals,
)

pytestmark = pytest.mark.integration


def admin(base: PgTestDatabase, sql: str) -> None:
    with base.engine.begin() as connection:
        connection.execute(text(sql))


def grant_the_revision(base: PgTestDatabase) -> None:
    admin(base, f"GRANT SELECT ON public.alembic_version TO {r.UI_ROLE}")


def opened(base: PgTestDatabase) -> None:
    ui = base.as_role(r.UI_ROLE)
    assert open_simulation_api_engine(base.settings, open_engine=lambda *_: ui) is ui


def test_the_only_extra_read_is_the_one_dev_sim_grants(pg_db: PgTestDatabase) -> None:
    with pg_db.child() as base:
        grant_the_revision(base)
        ui = base.as_role(r.UI_ROLE)
        with ui.connect() as connection:
            assert set(simulation_rights_deviations(connection, r.UI_ROLE)) == ALEMBIC_READS
        opened(base)


def test_the_facts_are_read_under_tia_ui(pg_db: PgTestDatabase) -> None:
    with pg_db.child() as base:
        grant_the_revision(base)
        settings = base.settings.model_copy(update={"database": base.name, "sslmode": "disable"})
        target = SimulationTarget(settings.host, settings.port, settings.database)
        facts = read_database_facts(base.as_role(r.UI_ROLE))
        assert (facts.current_role, facts.kind) == (r.UI_ROLE, EnvironmentKind.SIMULATION)
        assert facts.revision == migrate.head_revision()
        named = replace(facts, session_role=r.UI_ROLE)  # le banc se connecte en administrateur puis SET ROLE
        assert simulation_refusals(settings, named, r.UI_ROLE, target=target) == ()


def test_without_the_grant_the_revision_cannot_be_read(pg_db: PgTestDatabase) -> None:
    with pg_db.child() as base, pytest.raises(DBAPIError, match="alembic_version"):
        read_database_facts(base.as_role(r.UI_ROLE))


def test_another_right_refuses_and_is_named(pg_db: PgTestDatabase) -> None:
    with pg_db.child() as base:
        grant_the_revision(base)
        admin(base, f"GRANT SELECT ON tia.deals TO {r.UI_ROLE}")
        with pytest.raises(SimulationDatabaseRefusedError, match="lecture en trop tia\\.deals\\."):
            opened(base)


def test_the_owner_api_still_refuses_the_extra_read(pg_db: PgTestDatabase) -> None:
    with pg_db.child(kind=EnvironmentKind.OPERATIONAL) as base:
        grant_the_revision(base)
        with pytest.raises(ApiServeRefusedError, match="alembic_version"):
            check_role(base.as_role(r.UI_ROLE), r.UI_ROLE)
