"""La limite des transactions inactives, posée à l'ouverture de chaque connexion du service XM (ADR 0056, § 3).

Aucune base ici : une connexion factice retient ce que la connexion demande, et ne garde que ce qui est validé. Sur un
vrai serveur : ``tests/integration/test_pg_xm_start.py``.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from typing import cast

import pytest
from sqlalchemy.engine.interfaces import DBAPIConnection

from tests.unit.test_runtime_service_limits import DATABASE
from traderia.runtime.xm_stores import service_connection
from traderia.storage.db.simulation import LONGEST_IDLE

pytestmark = pytest.mark.unit

IDLE = "idle_in_transaction_session_timeout"
NONE, ONE = timedelta(0), timedelta(milliseconds=1)


class Session:
    """Ce que le serveur applique à une connexion neuve. Un réglage non validé tombe avec sa transaction."""

    def __init__(self, in_place: timedelta) -> None:
        self.in_place = in_place
        self.changes = 0
        self.closed_cursors = 0
        self._pending = in_place

    def cursor(self) -> Session:
        return self

    def execute(self, statement: str, parameters: Sequence[str]) -> None:
        name, *value = parameters
        assert name == IDLE
        if statement.startswith("SELECT set_config("):
            assert statement.endswith("false)")  # pour toute la connexion, pas pour la seule transaction
            self.changes += 1
            self._pending = timedelta(milliseconds=int(value[0]))
        else:
            assert "pg_settings" in statement and not value

    def fetchone(self) -> tuple[str]:
        return (str(self.in_place // ONE),)

    def close(self) -> None:
        self.closed_cursors += 1

    def commit(self) -> None:
        self.in_place = self._pending


def opened(role: str, in_place: timedelta) -> Session:
    """La connexion passe par le geste que ``service_connection`` a posé en dernier sur ses connexions neuves."""
    engine = service_connection(DATABASE, role)
    session = Session(in_place)
    *_, cap = engine.pool.dispatch.connect
    cap(cast(DBAPIConnection, session), None)
    assert session.closed_cursors == 1
    return session


@pytest.mark.parametrize("role", LONGEST_IDLE)
@pytest.mark.parametrize("beyond", [None, ONE, timedelta(hours=1)], ids=["aucune", "un-peu-plus", "une-heure"])
def test_a_missing_or_longer_limit_becomes_that_of_the_role(role: str, beyond: timedelta | None) -> None:
    before = NONE if beyond is None else LONGEST_IDLE[role] + beyond
    assert opened(role, before).in_place == LONGEST_IDLE[role]


@pytest.mark.parametrize("role", LONGEST_IDLE)
@pytest.mark.parametrize("shorter", [NONE, ONE, timedelta(seconds=2)], ids=["egale", "un-peu-moins", "bien-moins"])
def test_a_limit_already_in_place_never_becomes_longer(role: str, shorter: timedelta) -> None:
    """Une option de connexion l'aurait remplacée : 3 secondes posées dans la base en seraient devenues 5, ou 60."""
    before = LONGEST_IDLE[role] - shorter
    session = opened(role, before)
    assert session.in_place == before and session.changes == 0


def test_a_role_without_its_own_limit_receives_no_connection() -> None:
    with pytest.raises(KeyError):
        service_connection(DATABASE, "tia_ui")
