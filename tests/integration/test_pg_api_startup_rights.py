"""Contrôle des droits de ``tia_ui`` au démarrage de ``traderia api serve``, sur une vraie base jetable.

À la tête, aucun écart : l'API démarre. Un droit retiré, un droit en trop ou une écriture accordée sur la base jetable
refusent le démarrage, en nommant l'objet et la colonne. Une base antérieure à la 0012 est refusée aussi. Les droits
modifiés ici le sont dans une base jetable seulement (droits de base, jamais de rôle de la grappe).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, event, text

from tests.pg_support import PgTestDatabase
from traderia.api import startup_rights
from traderia.api.serve import ApiServeRefusedError
from traderia.cli.api import check_role
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db import migrate
from traderia.storage.db import roles as r

pytestmark = pytest.mark.integration


def deviations(engine: Engine) -> list[str]:
    with engine.connect() as connection:
        return startup_rights.rights_deviations(connection)


def admin(base: PgTestDatabase, sql: str) -> None:
    with base.engine.begin() as connection:
        connection.execute(text(sql))


@contextmanager
def as_ui(engine: Engine) -> Iterator[Engine]:
    """Moteur de la base jetable, puis ``SET ROLE tia_ui`` : ``current_user`` et les droits sont ceux de l'API."""
    ui = create_engine(engine.url, hide_parameters=True)

    @event.listens_for(ui, "connect")
    def _set_role(dbapi_connection: Any, _record: Any) -> None:
        with dbapi_connection.cursor() as cursor:
            cursor.execute(f"SET ROLE {r.UI_ROLE}")
        dbapi_connection.commit()

    try:
        yield ui
    finally:
        ui.dispose()


def test_at_head_the_rights_match_and_the_api_may_start(pg_db: PgTestDatabase) -> None:
    with pg_db.child(kind=EnvironmentKind.OPERATIONAL) as base:
        ui = base.as_role(r.UI_ROLE)
        assert deviations(ui) == []
        check_role(ui, r.UI_ROLE)


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("REVOKE SELECT ON tia.queue_summary FROM tia_ui", "lecture manquante tia.queue_summary."),
        (
            "REVOKE SELECT (offset_seconds) ON tia.server_clock FROM tia_ui",
            "lecture manquante tia.server_clock.offset_seconds",
        ),
        ("GRANT SELECT ON tia.deals TO tia_ui", "lecture en trop tia.deals."),
        ("GRANT INSERT (kind) ON tia.environment TO tia_ui", "écriture tia.environment.kind:INSERT"),
        ("GRANT DELETE ON tia.service_states TO tia_ui", "table tia.service_states:DELETE"),
        ("GRANT CREATE ON SCHEMA tia TO tia_ui", "schéma tia:CREATE"),
    ],
)
def test_a_changed_right_refuses_the_start_and_names_it(pg_db: PgTestDatabase, change: str, expected: str) -> None:
    with pg_db.child(kind=EnvironmentKind.OPERATIONAL) as base:
        admin(base, change)
        ui = base.as_role(r.UI_ROLE)
        found = deviations(ui)
        assert any(item.startswith(expected) for item in found), found
        with pytest.raises(ApiServeRefusedError, match="droits de tia_ui différents de la liste exacte"):
            check_role(ui, r.UI_ROLE)


def test_a_base_older_than_0012_is_refused(pg_db: PgTestDatabase) -> None:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, "0011", environment_kind=EnvironmentKind.SIMULATION)
        with as_ui(engine) as ui:
            found = deviations(ui)
            assert "lecture manquante tia.account_snapshot_latest.balance" in found
            assert "lecture manquante tia.document_registry_redacted.hash" in found
            with pytest.raises(ApiServeRefusedError, match="droits de tia_ui différents de la liste exacte"):
                check_role(ui, r.UI_ROLE)


def test_the_refusal_names_objects_and_never_a_value(pg_db: PgTestDatabase) -> None:
    with pg_db.child(kind=EnvironmentKind.OPERATIONAL) as base:
        admin(base, f"GRANT SELECT ON tia.deals TO {r.UI_ROLE}")
        with pytest.raises(ApiServeRefusedError) as caught:
            check_role(base.as_role(r.UI_ROLE), r.UI_ROLE)
        message = str(caught.value)
        assert base.name not in message
        assert "lecture en trop tia.deals." in message
