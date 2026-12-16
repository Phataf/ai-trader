"""Budgets de requêtes partagés et bail du connecteur (migration 0007).

Le bail porte un jeton de génération : un processus figé puis réveillé après une reprise ne réserve plus rien. Les
plafonds viennent de la base, jamais de l'appelant ; une clé sans plafond est refusée. Les réservations sont en ajout
seul ; seule la fonction de purge en retire, au-delà d'une rétention d'au moins 24 h. Chaque changement de plafond
laisse une ligne d'historique (ajout seul pour tous) avec l'empreinte de la configuration.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError
from structlog.testing import capture_logs

from tests.mt5_support import policy as rate_policy
from tests.pg_support import PgTestDatabase, service_roles
from traderia.core.contracts.enums import RequestCategory
from traderia.core.ports import BrokerDisconnectedError
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.rate_limit import BudgetScope, RateLimiter
from traderia.storage.db import roles as r
from traderia.storage.db.budget import (
    MAX_KEYS,
    ConnectorLease,
    LeaseError,
    PgSharedBudget,
    SharedBudgetUnavailableError,
    ceiling_rows,
    compliance_sha256,
    purge_reservations,
    sync_ceilings,
)

pytestmark = pytest.mark.integration

AT = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)
CONFIG_SHA = compliance_sha256(Path(__file__).resolve().parents[2] / "config" / "compliance.yaml")
OTHER_SHA = "0" * 64


@pytest.fixture(params=[EnvironmentKind.SIMULATION, EnvironmentKind.OPERATIONAL], ids=lambda k: k.value)
def db(pg_db: PgTestDatabase, request: pytest.FixtureRequest) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=request.param) as database:  # les budgets ne portent pas de provenance : les deux types
        yield database


def lease(db: PgTestDatabase, terminal: str = "term-a", account: str = "xm-demo-a") -> ConnectorLease:
    return ConnectorLease(db.as_role("tia_exec"), terminal, account, uuid.uuid4())


def ceilings(db: PgTestDatabase, rows: dict[str, tuple[int, int]], sha: str = CONFIG_SHA) -> int:
    return sync_ceilings(db.as_role("tia_ops"), rows, config_sha256=sha)


def keys(terminal: str = "term-a", account: str = "xm-demo-a") -> dict[str, int]:
    return {"system:HISTORY": 0, f"terminal:{terminal}:HISTORY": 0, f"account:{account}:HISTORY": 0}


def count(db: PgTestDatabase) -> int:
    with db.engine.connect() as connection:
        return int(connection.execute(text("SELECT count(*) FROM tia.broker_budget_reservations")).scalar_one())


def age_heartbeat(db: PgTestDatabase, terminal: str, seconds: int) -> None:
    with db.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE tia.connector_leases SET heartbeat_at = clock_timestamp() - make_interval(secs => :s) "
                "WHERE terminal_ref = :t"
            ),
            {"s": seconds, "t": terminal},
        )


DEFAULT_CEILINGS = {
    "system:HISTORY": (100, 60),
    "terminal:term-a:HISTORY": (3, 60),
    "account:xm-demo-a:HISTORY": (100, 60),
    "terminal:term-b:HISTORY": (100, 60),
    "account:xm-demo-b:HISTORY": (100, 60),
}


# ------------------------------------------------------------------------------------------------------ bail


def test_a_frozen_process_is_fenced_after_another_takes_the_lease_over(db: PgTestDatabase) -> None:
    ceilings(db, DEFAULT_CEILINGS)
    first = lease(db)
    assert first.acquire() == 1 and first.acquire() == 1  # même processus : même génération
    second = lease(db)
    with pytest.raises(LeaseError, match="refusé"):  # bail frais : un second processus ne démarre pas
        second.acquire()
    age_heartbeat(db, "term-a", 31)  # A figé plus de 30 s
    assert second.acquire() == 2
    assert PgSharedBudget(second, "vps-1").reserve(keys(), AT) == 0.0
    with pytest.raises(SharedBudgetUnavailableError):  # A réveillé : refusé, donc aucun appel au terminal
        PgSharedBudget(first, "vps-1").reserve(keys(), AT)
    with pytest.raises(LeaseError, match="perdu"):
        first.heartbeat()
    assert count(db) == 3  # seule la réservation de B


def test_a_stale_heartbeat_refuses_reservations_and_a_released_lease_is_taken_at_once(db: PgTestDatabase) -> None:
    ceilings(db, DEFAULT_CEILINGS)
    holder = lease(db)
    holder.acquire()
    age_heartbeat(db, "term-a", 31)
    with pytest.raises(SharedBudgetUnavailableError):
        PgSharedBudget(holder, "vps-1").reserve(keys(), AT)
    holder.heartbeat()
    assert PgSharedBudget(holder, "vps-1").reserve(keys(), AT) == 0.0
    holder.release()
    assert lease(db).acquire() == 2


def test_a_terminal_stays_bound_to_one_account(db: PgTestDatabase) -> None:
    lease(db).acquire()
    with pytest.raises(LeaseError):
        lease(db, account="xm-demo-b").acquire()
    with pytest.raises(LeaseError):  # le même compte sur un second terminal
        lease(db, terminal="term-b").acquire()


# ------------------------------------------------------------------------------------------------- plafonds


def test_ceilings_come_from_the_database_and_a_full_window_returns_a_wait(db: PgTestDatabase) -> None:
    ceilings(db, DEFAULT_CEILINGS)
    holder = lease(db)
    holder.acquire()
    budget = PgSharedBudget(holder, "vps-1")
    generous = {key: 10_000 for key in keys()}  # l'appelant ne peut pas relever un plafond
    assert [budget.reserve(generous, AT) for _ in range(3)] == [0.0, 0.0, 0.0]
    wait = budget.reserve(generous, AT)
    assert 0 < wait <= 60
    assert count(db) == 9  # refus : rien d'inséré


def test_a_key_without_ceiling_is_refused_and_symbol_families_apply(db: PgTestDatabase) -> None:
    ceilings(db, {**DEFAULT_CEILINGS, "symbol:xm-demo-a:HISTORY:*": (1, 60)})
    holder = lease(db)
    holder.acquire()
    budget = PgSharedBudget(holder, "vps-1")
    with pytest.raises(SharedBudgetUnavailableError):
        budget.reserve({**keys(), "vps:vps-unknown:HISTORY": 0}, AT)
    symbol = {**keys(), "symbol:xm-demo-a:HISTORY:EURUSD": 0}
    assert budget.reserve(symbol, AT) == 0.0
    assert budget.reserve(symbol, AT) > 0  # plafond de la famille : 1 par minute et par symbole
    assert budget.reserve({**keys(), "symbol:xm-demo-a:HISTORY:XAUUSD": 0}, AT) == 0.0


def test_concurrent_processes_never_exceed_a_shared_ceiling(db: PgTestDatabase) -> None:
    ceilings(db, {**DEFAULT_CEILINGS, "system:HISTORY": (10, 60), "terminal:term-a:HISTORY": (100, 60)})
    holders = [lease(db), lease(db, terminal="term-b", account="xm-demo-b")]
    for holder in holders:
        holder.acquire()
    granted: list[float] = []
    guard = threading.Lock()

    def worker(holder: ConnectorLease) -> None:
        budget = PgSharedBudget(holder, "vps-1")
        for _ in range(10):
            wait = budget.reserve(keys(holder.terminal_ref, holder.account_ref), AT)
            with guard:
                granted.append(wait)

    threads = [threading.Thread(target=worker, args=(h,)) for h in holders for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert granted.count(0.0) == 10  # exactement le plafond global, jamais au-delà


def test_the_rate_limiter_runs_on_the_database_budget_and_fails_closed(db: PgTestDatabase) -> None:
    policy = rate_policy()
    scope = BudgetScope("vps-1", "term-a", "xm-demo-a")
    ceilings(db, ceiling_rows(policy, vps_refs=["vps-1"], terminal_refs=["term-a"], account_refs=["xm-demo-a"]))
    holder = lease(db)
    holder.acquire()
    clock = [0.0]
    limiter = RateLimiter(
        policy,
        monotonic=lambda: clock[0],
        sleep=lambda s: clock.__setitem__(0, clock[0] + s),
        shared=PgSharedBudget(holder, "vps-1"),
        scope=scope,
        wall_clock=lambda: AT,
    )
    limiter.acquire(RequestCategory.INFO, None)
    assert count(db) == 6  # système, VPS, terminal, compte, part du connecteur et part ordinaire (D4)
    broken = ConnectorLease(
        create_engine(
            "postgresql+psycopg://nobody@127.0.0.1:1/none?connect_timeout=1", hide_parameters=True
        ),  # comme en production : délai de connexion borné (settings.connect_timeout_seconds)
        "term-a",
        "xm-demo-a",
        holder.process_id,
        holder.generation,
    )
    unreachable = RateLimiter(
        policy,
        monotonic=lambda: clock[0],
        sleep=lambda s: clock.__setitem__(0, clock[0] + s),  # seaux vides au démarrage : le temps avance
        shared=PgSharedBudget(broken, "vps-1"),
        scope=scope,
        wall_clock=lambda: AT,
    )
    with capture_logs() as logs, pytest.raises(BrokerDisconnectedError):  # budget injoignable : aucun appel
        unreachable.acquire(RequestCategory.INFO, None)
    [entry] = [e for e in logs if e["event"] == "shared_budget_unavailable"]
    assert "nobody" not in repr(entry) and "127.0.0.1" not in repr(entry)  # code de raison, jamais la connexion
    assert count(db) == 6


# -------------------------------------------------------------------------------------- droits et purge


def _refused(engine: Engine, statement: str) -> None:
    with pytest.raises(DBAPIError), engine.begin() as connection:
        connection.execute(text(statement))


def test_no_role_writes_reservations_or_leases_directly(db: PgTestDatabase) -> None:
    ceilings(db, DEFAULT_CEILINGS)
    holder = lease(db)
    holder.acquire()
    PgSharedBudget(holder, "vps-1").reserve(keys(), AT)
    insert = (
        "INSERT INTO tia.broker_budget_reservations (budget_key, vps_ref, terminal_ref, account_ref, process_id, "
        "generation, connector_wall_at) VALUES ('system:INFO', 'v', 't', 'a', gen_random_uuid(), 1, now())"
    )
    for role in ("tia_exec", "tia_ops", "tia_control", "tia_lab"):
        engine = db.as_role(role)
        _refused(engine, insert)
        _refused(engine, "DELETE FROM tia.broker_budget_reservations")
        _refused(engine, "UPDATE tia.connector_leases SET generation = 99")
    for role in ("tia_exec", "tia_ops"):  # plafonds : par la fonction de tia_ops seulement
        _refused(db.as_role(role), "UPDATE tia.broker_budget_ceilings SET ceiling = 1000")
        _refused(db.as_role(role), "INSERT INTO tia.broker_budget_ceilings VALUES ('system:TRADE', 1000, 60)")
    _refused(db.as_role("tia_exec"), "SELECT tia.set_broker_budget_ceiling('system:INFO', 1000, 60)")
    _refused(
        db.as_role("tia_lab"),
        "SELECT tia.reserve_broker_budget(ARRAY['system:INFO'], 'v', 't', 'a', gen_random_uuid(), 1, now())",
    )
    _refused(db.as_role("tia_exec"), "SELECT tia.purge_broker_budget_reservations(86400)")
    for role in ("tia_exec", "tia_ops"):  # le réglage de la purge ne donne aucun droit à un rôle de service
        with pytest.raises(DBAPIError), db.as_role(role).begin() as connection:
            connection.execute(text("SELECT set_config('tia.budget_purge', 'on', true)"))
            connection.execute(text("DELETE FROM tia.broker_budget_reservations"))
    with pytest.raises(DBAPIError), db.engine.begin() as connection:  # ni à l'administrateur hors du rôle propriétaire
        connection.execute(text("SELECT set_config('tia.budget_purge', 'on', true)"))
        connection.execute(text("DELETE FROM tia.broker_budget_reservations"))
    _refused(db.engine, "DELETE FROM tia.broker_budget_reservations")  # même le propriétaire : ajout seul
    _refused(db.engine, "UPDATE tia.broker_budget_reservations SET budget_key = 'system:TRADE'")
    _refused(db.engine, "TRUNCATE tia.broker_budget_reservations")
    assert count(db) == 3


def test_purge_removes_only_rows_older_than_the_retention(db: PgTestDatabase) -> None:
    ceilings(db, DEFAULT_CEILINGS)
    holder = lease(db)
    holder.acquire()
    PgSharedBudget(holder, "vps-1").reserve(keys(), AT)
    with db.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tia.broker_budget_reservations (budget_key, vps_ref, terminal_ref, account_ref, "
                "process_id, generation, reserved_at, connector_wall_at) VALUES ('system:INFO', 'vps-1', 'term-a', "
                "'xm-demo-a', gen_random_uuid(), 1, clock_timestamp() - interval '15 days', now())"
            )
        )
    ops = db.as_role("tia_ops")
    with pytest.raises(ValueError, match="24 h"):
        purge_reservations(ops, retention_days=0)
    _refused(ops, "SELECT tia.purge_broker_budget_reservations(3600)")
    assert purge_reservations(ops) == 1  # 14 jours par défaut
    assert count(db) == 3


# -------------------------------------------------------------------------------------- historique des plafonds


def history(db: PgTestDatabase) -> list[tuple[object, ...]]:
    with db.engine.connect() as connection:
        return [
            tuple(row)
            for row in connection.execute(
                text(
                    "SELECT budget_key, old_ceiling, old_window_seconds, new_ceiling, new_window_seconds, "
                    "config_sha256, set_by <> '' FROM tia.broker_budget_ceiling_history ORDER BY history_id"
                )
            )
        ]


def test_every_ceiling_change_leaves_a_history_row_with_the_config_fingerprint(db: PgTestDatabase) -> None:
    assert ceilings(db, DEFAULT_CEILINGS) == len(DEFAULT_CEILINGS)
    first = history(db)
    assert len(first) == len(DEFAULT_CEILINGS)
    assert all(row[1] is None and row[5] == CONFIG_SHA and row[6] for row in first)
    assert ceilings(db, DEFAULT_CEILINGS) == 0  # rien de changé : aucune ligne
    assert history(db) == first
    raised = {**DEFAULT_CEILINGS, "terminal:term-a:HISTORY": (50, 30)}
    assert ceilings(db, raised, OTHER_SHA) == len(DEFAULT_CEILINGS)  # nouvelle configuration : chaque clé tracée
    changed = [row for row in history(db)[len(first) :] if row[0] == "terminal:term-a:HISTORY"]
    assert changed == [("terminal:term-a:HISTORY", 3, 60, 50, 30, OTHER_SHA, True)]
    with pytest.raises(ValueError, match="empreinte"):
        sync_ceilings(db.as_role("tia_ops"), DEFAULT_CEILINGS, config_sha256="not-a-sha")


def test_the_ceiling_history_is_append_only_for_everyone(db: PgTestDatabase) -> None:
    ceilings(db, DEFAULT_CEILINGS)
    insert = (
        "INSERT INTO tia.broker_budget_ceiling_history (budget_key, new_ceiling, new_window_seconds, config_sha256, "
        "set_by) VALUES ('system:TRADE', 1000, 60, repeat('0', 64), 'x')"
    )
    for role in service_roles():
        engine = db.as_role(role)
        _refused(engine, insert)
        _refused(engine, "UPDATE tia.broker_budget_ceiling_history SET new_ceiling = 1000")
        _refused(engine, "DELETE FROM tia.broker_budget_ceiling_history")
        _refused(engine, "TRUNCATE tia.broker_budget_ceiling_history")
    _refused(db.engine, "UPDATE tia.broker_budget_ceiling_history SET new_ceiling = 1000")  # même le propriétaire
    _refused(db.engine, "DELETE FROM tia.broker_budget_ceiling_history")
    _refused(db.engine, "TRUNCATE tia.broker_budget_ceiling_history")
    assert len(history(db)) == len(DEFAULT_CEILINGS)


@pytest.mark.parametrize(
    ("key", "ceiling", "window"),
    [
        ("system:HISTORY", 0, 60),
        ("system:HISTORY", -1, 60),
        ("system:HISTORY", 10, 0),
        ("system:HISTORY", 10, 3601),
        ("bogus:HISTORY", 10, 60),
        ("system:HISTORY; DROP", 10, 60),
    ],
)
def test_out_of_bounds_ceilings_are_refused(db: PgTestDatabase, key: str, ceiling: int, window: int) -> None:
    with pytest.raises(DBAPIError):
        ceilings(db, {key: (ceiling, window)})
    assert history(db) == []


def test_each_budget_function_is_executable_only_by_its_roles(db: PgTestDatabase) -> None:
    with db.engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT p.proname, has_function_privilege(:role, p.oid, 'EXECUTE') FROM pg_proc p "
                "JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'tia' AND p.proname = ANY(:names)"
            ).bindparams(role="public", names=list(r.BUDGET_FUNCTION_ROLES)),
        ).all()
        assert sorted(name for name, _ in rows) == sorted(r.BUDGET_FUNCTION_ROLES)
        assert not any(allowed for _, allowed in rows)  # PUBLIC : rien
        matrix = {
            (role, name): bool(allowed)
            for role in service_roles()
            for name, allowed in connection.execute(
                text(
                    "SELECT p.proname, has_function_privilege(:role, p.oid, 'EXECUTE') FROM pg_proc p "
                    "JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = 'tia' AND p.proname = ANY(:names)"
                ),
                {"role": role, "names": list(r.BUDGET_FUNCTION_ROLES)},
            )
        }
    assert matrix == {
        (role, name): role in roles for role in service_roles() for name, roles in r.BUDGET_FUNCTION_ROLES.items()
    }
    assert not matrix["tia_exec", "purge_broker_budget_reservations"]
    assert not matrix["tia_exec", "set_broker_budget_ceiling"]
    assert not matrix["tia_ops", "reserve_broker_budget"] and not matrix["tia_ops", "acquire_connector_lease"]
    for role in ("tia_agent", "tia_strategy", "tia_lab", "tia_ui", "tia_control"):
        assert not any(matrix[role, name] for name in r.BUDGET_FUNCTION_ROLES)


def test_reservation_inputs_are_bounded(db: PgTestDatabase) -> None:
    many = {f"symbol:xm-demo-a:HISTORY:S{i}": 1 for i in range(MAX_KEYS + 1)}
    ceilings(db, {**DEFAULT_CEILINGS, "symbol:xm-demo-a:HISTORY:*": (100, 60)})
    holder = lease(db)
    holder.acquire()
    with pytest.raises(SharedBudgetUnavailableError):  # au plus MAX_KEYS clés : verrous pris bornés
        PgSharedBudget(holder, "vps-1").reserve(many, AT)
    with pytest.raises(SharedBudgetUnavailableError):  # référence démesurée : refusée par la table
        PgSharedBudget(holder, "v" * 65).reserve(keys(), AT)
    assert count(db) == 0
    PgSharedBudget(holder, "vps-1").reserve(dict(list(many.items())[:MAX_KEYS]), AT)
    assert count(db) == MAX_KEYS
