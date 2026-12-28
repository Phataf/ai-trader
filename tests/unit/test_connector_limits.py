"""Limites des connexions du connecteur, sans base : la connexion du quota, et le refus de démarrer sans limite.

Les contrôles du démarrage se lisent sur de vraies connexions : leurs essais sont dans ``test_pg_quota_limits`` et
``test_pg_idle_limit``. Ici, les bornes seules, et la liste des fichiers qui ouvrent une connexion.
"""

from __future__ import annotations

import ast
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import QueuePool

from tests.simulated_service_support import ROOT
from traderia.storage.db import connector_limits
from traderia.storage.db.budget import ConnectorLease, PgSharedBudget, SharedBudgetUnavailableError
from traderia.storage.db.connector_limits import (
    EXEC_ROLE,
    IDLE_LIMIT,
    QUOTA_LIMITS,
    ConnectorLimitError,
    check_connections,
    check_idle_limit,
    quota_engine,
)
from traderia.storage.db.settings import DatabaseSettings

pytestmark = pytest.mark.unit

AT = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)
OPENERS = {"make_engine", "create_engine"}
KNOWN = {
    "cli/api.py",  # tia_ui
    "cli/db.py",  # administrateur de la base
    "cli/lab.py",  # tia_lab
    "storage/db/connector_limits.py",  # tia_exec, quota : limite posée par ``quota_engine``
    "storage/db/settings.py",  # la fabrique
    "storage/db/simulation.py",  # la garde de DEV-SIM et les limites des services
}


class Answer:
    def __init__(self, value: object) -> None:
        self._value = value

    def scalar_one(self) -> object:
        return self._value


class Server:
    """Rend ``value`` à toute demande, ou lève ``error``."""

    def __init__(self, value: object = None, *, error: Exception | None = None) -> None:
        self.value = value
        self.error = error
        self.asked = 0
        self.pool = object()  # le groupe de connexions, propre à chaque moteur

    @contextmanager
    def connect(self) -> Iterator[Server]:
        yield self

    begin = connect

    def execute(self, _statement: object, _parameters: object = None) -> Answer:
        self.asked += 1
        if self.error is not None:
            raise self.error
        return Answer(self.value)


def engine(server: Server) -> Engine:
    return cast(Engine, server)


class RefusalError(Exception):
    sqlstate = "55P03"


def budget_on(lease_server: Server, quota: Server | None) -> tuple[PgSharedBudget, ConnectorLease]:
    mine = ConnectorLease(engine(lease_server), "term-a", "xm-demo-a", uuid.uuid4())
    mine.acquire()
    lease_server.asked = 0
    return PgSharedBudget(mine, "vps-1", engine=None if quota is None else engine(quota)), mine


def test_the_quota_has_its_own_connection_and_the_base_commits_it() -> None:
    made = quota_engine(DatabaseSettings(), None)
    assert made.url.username == EXEC_ROLE == "tia_exec"
    assert made.url.query["options"] == QUOTA_LIMITS
    assert made.get_execution_options()["isolation_level"] == "AUTOCOMMIT"


def test_the_quota_never_opens_a_second_connection() -> None:
    pool = quota_engine(DatabaseSettings(), None).pool
    assert isinstance(pool, QueuePool)
    assert (pool.size(), pool._max_overflow, pool.timeout()) == (1, 0, 2.0)


def test_the_quota_refuses_the_connections_of_the_lease() -> None:
    """``execution_options`` rend un autre moteur sur le même groupe de connexions : c'est encore celui du bail."""
    shared, twin = Server(7), Server(7)
    mine = ConnectorLease(engine(shared), "term-a", "xm-demo-a", uuid.uuid4())
    twin.pool = shared.pool
    for same in (shared, twin):
        with pytest.raises(ValueError, match="distincte"):
            PgSharedBudget(mine, "vps-1", engine=engine(same))


def test_a_service_without_a_connection_for_its_quota_refuses_the_start() -> None:
    lease_server = Server(7)
    budget, _ = budget_on(lease_server, None)
    with pytest.raises(ConnectorLimitError, match="aucune connexion"):
        check_connections(budget)
    assert lease_server.asked == 0


def test_a_reservation_goes_through_the_connection_of_the_quota_only() -> None:
    lease_server, quota = Server(7), Server(0.0)
    budget, _ = budget_on(lease_server, quota)
    assert budget.reserve({"system:INFO": 0}, AT) == 0.0
    assert (quota.asked, lease_server.asked) == (1, 0)


def test_without_its_own_connection_a_reservation_goes_through_the_lease() -> None:
    lease_server = Server(7)
    budget, _ = budget_on(lease_server, None)
    assert budget.reserve({"system:INFO": 0}, AT) == 7.0
    assert lease_server.asked == 1


def test_a_quota_lock_awaited_too_long_never_excludes_the_program() -> None:
    """Même code que la perte du bail. L'appel n'a pas lieu, et la preuve du bail est à refaire : rien de plus."""
    cut: Any = DBAPIError("reserve", None, RefusalError())
    budget, mine = budget_on(Server(7), Server(error=cut))
    with pytest.raises(SharedBudgetUnavailableError):
        budget.reserve({"system:INFO": 0}, AT)
    assert (mine.excluded(), mine.proven_at()) == (False, None)


@pytest.mark.parametrize("milliseconds", [1, 1_000, 5_000])
def test_a_limit_up_to_five_seconds_is_accepted(milliseconds: int) -> None:
    assert check_idle_limit(engine(Server(milliseconds))) == timedelta(milliseconds=milliseconds)


@pytest.mark.parametrize("milliseconds", [0, 5_001, 30_000])
def test_no_limit_or_a_longer_one_refuses_the_start(milliseconds: int) -> None:
    with pytest.raises(ConnectorLimitError):
        check_idle_limit(engine(Server(milliseconds)))


def test_the_quota_asks_for_the_same_limit_before_any_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Posée après une première connexion, elle manquerait sur celle-ci, la seule que garde le quota."""
    capped: list[tuple[str | None, str, str]] = []

    def noted(made: Engine, role: str) -> Engine:
        pool = made.pool
        assert isinstance(pool, QueuePool)
        capped.append((made.url.username, role, f"{pool.checkedin()} ouverte"))
        return made

    monkeypatch.setattr(connector_limits, "cap_idle_transactions", noted)
    quota_engine(DatabaseSettings(), None)
    assert capped == [(EXEC_ROLE, EXEC_ROLE, "0 ouverte")] and timedelta(seconds=5) == IDLE_LIMIT


def test_every_file_that_opens_a_connection_is_known() -> None:
    """La base ne donne aucune limite d'elle-même à ``tia_exec``. Un fichier de plus ici : dire sous quel rôle il ouvre
    sa connexion, et si c'est ``tia_exec``, lui poser la limite, puis la relire."""
    source = ROOT / "src/traderia"
    users = {
        path.relative_to(source).as_posix()
        for path in source.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if (isinstance(node, ast.Name) and node.id in OPENERS)
        or (isinstance(node, ast.alias) and node.name in OPENERS)
        or (isinstance(node, ast.Attribute) and node.attr in OPENERS)
    }
    assert users == KNOWN
