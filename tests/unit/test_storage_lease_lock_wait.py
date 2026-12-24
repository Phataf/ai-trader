"""Une attente de verrou n'est pas une perte du bail.

PostgreSQL rend le même code (``55P03``) quand les fonctions du bail refusent un processus dépassé et quand l'attente
d'un verrou dépasse ``lock_timeout``. Le service simulé se connecte avec ``lock_timeout=5s``, et chaque passage d'une
commande verrouille la ligne du bail (migration 0018) : sans précaution, une attente trop longue exclurait un service
sain, sorties comprises. La prise et le battement retirent donc cette limite pour leur seule transaction ;
le ``statement_timeout`` de ce service (10 s) borne toujours l'attente, sous un autre code (``57014``), qui n'efface que
la preuve.

Preuve sur un vrai serveur : ``tests/integration/test_pg_lease_lock_wait.py``.
"""

from __future__ import annotations

import ast
import inspect
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError

from tests.factories import NOW
from tests.mt5_support import FakeTime
from traderia.storage.db import budget
from traderia.storage.db.budget import ConnectorLease, LeaseError, PgSharedBudget

pytestmark = pytest.mark.unit

SESSION_LOCK_TIMEOUT, STATEMENT_TIMEOUT = 5.0, 10.0  # connexion du service simulé
NO_LOCK_LIMIT = "SET LOCAL lock_timeout = 0"


class OrigError(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__("refus")
        self.sqlstate = sqlstate


class Result:
    def scalar_one(self) -> int:
        return 7


class HeldRowEngine:
    """Serveur dont une autre session tient la ligne du bail pendant ``held_for`` secondes, avec les deux limites de la
    connexion du service. La limite de verrou se règle par transaction, comme sur le vrai serveur."""

    def __init__(self, time: FakeTime) -> None:
        self.time = time
        self.held_for = 0.0
        self.lock_timeout = SESSION_LOCK_TIMEOUT
        self.statements: list[str] = []

    @contextmanager
    def begin(self) -> Iterator[HeldRowEngine]:
        self.lock_timeout = SESSION_LOCK_TIMEOUT
        yield self

    def execute(self, statement: Any, params: Any = None) -> Result:
        sql = str(statement)
        self.statements.append(sql)
        if sql == NO_LOCK_LIMIT:
            self.lock_timeout = 0.0
            return Result()
        limits = [(STATEMENT_TIMEOUT, "57014")]
        if self.lock_timeout:
            limits.append((self.lock_timeout, "55P03"))
        limit, sqlstate = min(limits)
        self.time.sleep(min(self.held_for, limit))
        if self.held_for > limit:
            raise DBAPIError("SELECT", params, OrigError(sqlstate))
        return Result()


def lease() -> tuple[ConnectorLease, HeldRowEngine]:
    time = FakeTime()
    engine = HeldRowEngine(time)
    held = ConnectorLease(
        engine=cast(Engine, engine),
        terminal_ref="terminal-a",
        account_ref="sim-s01",
        process_id=uuid4(),
        monotonic=time.monotonic,
    )
    held.acquire()
    return held, engine


CALLS = [
    pytest.param(ConnectorLease.heartbeat, id="heartbeat"),
    pytest.param(ConnectorLease.acquire, id="acquire"),
]


@pytest.mark.parametrize("call", CALLS)
def test_a_row_held_longer_than_the_session_lock_timeout_is_waited_for(call: Callable[[ConnectorLease], Any]) -> None:
    held, engine = lease()
    engine.held_for = 7.0  # plus que lock_timeout, moins que statement_timeout
    call(held)
    assert not held.excluded()
    assert held.proven_at() is not None


@pytest.mark.parametrize("call", CALLS)
def test_a_wait_that_reaches_the_statement_limit_erases_the_proof_and_never_excludes(
    call: Callable[[ConnectorLease], Any],
) -> None:
    held, engine = lease()
    engine.held_for = 60.0
    before = engine.time.monotonic()
    with pytest.raises(LeaseError):
        call(held)
    assert engine.time.monotonic() - before == STATEMENT_TIMEOUT  # l'attente reste bornée
    assert held.proven_at() is None
    assert not held.excluded()
    engine.held_for = 0.0
    held.heartbeat()  # ligne rendue : le battement suivant rend la preuve
    assert held.proven_at() is not None


# --- garde : la limite n'est retirée que là, et seulement à zéro ------------------------------------------------------


def test_only_the_take_and_the_heartbeat_remove_the_limit_first_in_their_own_transaction() -> None:
    held, engine = lease()
    calls: list[tuple[Callable[[], object], list[str]]] = [
        (held.acquire, [NO_LOCK_LIMIT, "tia.acquire_connector_lease"]),
        (held.heartbeat, [NO_LOCK_LIMIT, "tia.heartbeat_connector_lease"]),
        (lambda: PgSharedBudget(held, "vps-a").reserve({"trade": 1}, NOW), ["tia.reserve_broker_budget"]),
        (held.release, ["tia.release_connector_lease"]),
    ]
    for call, expected in calls:
        engine.statements.clear()
        call()
        assert len(engine.statements) == len(expected)
        assert all(part in sql for part, sql in zip(expected, engine.statements, strict=True))


def test_the_only_lock_limit_written_in_the_module_is_zero() -> None:
    """Toutes les chaînes du module, hors documentation : une autre valeur, ou ``NOWAIT``, ferait mentir ``55P03``."""
    tree = ast.parse(inspect.getsource(budget))
    documentation = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    written = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in documentation
    ]
    assert [sql for sql in written if "lock_timeout" in sql.lower() or "nowait" in sql.lower()] == [NO_LOCK_LIMIT]
