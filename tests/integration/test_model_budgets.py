"""Budgets d'IA persistants (migration 0008, chantier 3 ; DDL approuvée par la coordination le 2026-12-07).

Chaque test tourne sur une base ``SIMULATION`` et sur une base ``OPERATIONAL``. Les plafonds forment un jeu global à la
base : chaque test écrit son propre jeu complet, et vérifie ses plafonds sur une clé d'expérience qui lui est propre
(les clés ``global`` et ``role:`` restent au maximum, sauf quand le test les vise et part de l'engagé existant).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from tests.integration.test_lab_registry_rules import Lab
from tests.pg_support import PgTestDatabase
from traderia.core.contracts.models import ALL_ROLES, BUDGET_ALERT_FRACTION, ModelBudgetPolicy
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.lab.registry import PgLabRegistry
from traderia.models_gateway.budget import BudgetAlert, BudgetScope, InMemoryBudgetLedger, ReservationRefused
from traderia.models_gateway.caps import (
    ModelSpendAuthorization,
    effective_caps,
    file_sha256,
    load_authorization,
)
from traderia.models_gateway.envelopes import ENVELOPE_OF_ROLE, BudgetEnvelopes, check_envelopes
from traderia.models_gateway.pg_ledger import FENCED_KEY, PostgresBudgetLedger, record_caps
from traderia.storage.db import migrate
from traderia.storage.db import roles as r

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 7, 12, tzinfo=UTC)
MAX = Decimal(r.MODEL_AMOUNT_MAX_USD)
SHA = "0" * 64
AUTHORIZATION = Path(__file__).parents[2] / "config" / "models" / "authorization.yaml"


@pytest.fixture(scope="module", params=[EnvironmentKind.SIMULATION, EnvironmentKind.OPERATIONAL], ids=str)
def db(pg_db: PgTestDatabase, request: pytest.FixtureRequest) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=request.param) as database:
        yield database


def experiment() -> str:
    return "exp-" + uuid4().hex[:10]


def caps_with(db: PgTestDatabase, overrides: dict[str, Decimal]) -> None:
    """Jeu complet : global, shadow et rôles au maximum, sauf surcharge ; plus les clés données."""
    caps: dict[str, Decimal] = {"global": MAX, "shadow": MAX, **{f"role:{role}": MAX for role in ALL_ROLES}}
    caps.update(overrides)
    record_caps(db.as_role("tia_ops"), caps, policy_version=1, policy_sha256=SHA, authorization_sha256=SHA)


def ledger(db: PgTestDatabase, ref: str | None = None, alerts: list[BudgetAlert] | None = None) -> PostgresBudgetLedger:
    book = PostgresBudgetLedger(
        db.as_role(r.MODEL_SERVICE_ROLE),
        gateway_ref=ref or "gw-" + uuid4().hex[:10],
        process_id=uuid7(),
        clock=FixedClock(NOW),
        on_alert=alerts.append if alerts is not None else None,
    )
    book.open()
    return book


def scope(exp: str | None = None, **over: Any) -> BudgetScope:
    fields: dict[str, Any] = {"day": NOW.date(), "role": "TRADE_DECISION", "experiment_id": exp, "request_id": uuid4()}
    fields.update(over)
    return BudgetScope(**fields)


def db_day(engine: Engine) -> date:
    with engine.connect() as connection:
        value: date = connection.execute(text("SELECT (clock_timestamp() AT TIME ZONE 'UTC')::date")).scalar_one()
    return value


def make_stale(db: PgTestDatabase, ref: str) -> None:
    with db.engine.begin() as connection:
        connection.execute(text(f"SET LOCAL ROLE {r.OWNER_ROLE}"))
        connection.execute(
            text(
                "UPDATE tia.model_gateway_leases SET acquired_at = acquired_at - interval '1 hour', "
                "heartbeat_at = heartbeat_at - interval '1 hour' WHERE gateway_ref = :ref"
            ),
            {"ref": ref},
        )


def row(db: PgTestDatabase, sql: str, **params: Any) -> Any:
    with db.engine.connect() as connection:
        return connection.execute(text(sql), params).one()


# --- catalogue des fonctions et matrice des droits ------------------------------------------------------------------


def test_every_function_is_a_locked_down_security_definer(db: PgTestDatabase) -> None:
    for signature in r.MODEL_FUNCTION_GRANTS:
        definer, config, owner, acl_set, public = row(
            db,
            "SELECT p.prosecdef, p.proconfig, pg_get_userbyid(p.proowner), p.proacl IS NOT NULL, "  # noqa: S608 - signatures constantes
            "EXISTS (SELECT 1 FROM aclexplode(p.proacl) AS a WHERE a.grantee = 0 AND a.privilege_type = 'EXECUTE') "
            f"FROM pg_proc AS p WHERE p.oid = 'tia.{signature}'::regprocedure",
        )
        assert definer, signature
        assert f"search_path={r.MODEL_FUNCTION_SEARCH_PATH}" in (config or []), signature
        assert owner == r.OWNER_ROLE, signature
        assert acl_set and not public, signature


def test_function_privileges_match_the_roles_module(db: PgTestDatabase) -> None:
    mismatches = []
    for signature, allowed in r.MODEL_FUNCTION_GRANTS.items():
        for role in r.ALL_SERVICE_ROLES:
            (granted,) = row(db, "SELECT has_function_privilege(:role, :f, 'EXECUTE')", role=role, f=f"tia.{signature}")
            if granted != (role in allowed and role != r.UI_ROLE):  # tia_ui : test_pg_ui_grants
                mismatches.append((role, signature, granted))
    assert mismatches == []


def test_table_privileges_match_the_roles_module(db: PgTestDatabase) -> None:
    mismatches = []
    for table in r.MODEL_TABLES:
        for role in r.ALL_SERVICE_ROLES:
            expected = {
                "SELECT": role in r.MODEL_READERS and role != r.UI_ROLE,  # tia_ui : test_pg_ui_grants
                "INSERT": role == r.MODEL_SERVICE_ROLE and table == "model_calls",
                "UPDATE": False,
                "DELETE": False,
                "TRUNCATE": False,
            }
            for kind, allowed in expected.items():
                (granted,) = row(db, "SELECT has_table_privilege(:role, :t, :k)", role=role, t=f"tia.{table}", k=kind)
                if granted != allowed:
                    mismatches.append((role, table, kind, granted))
    assert mismatches == []
    (costs,) = row(db, "SELECT has_table_privilege(:role, 'tia.costs', 'INSERT')", role=r.MODEL_SERVICE_ROLE)
    assert costs


def test_the_model_role_is_outside_the_frozen_service_roles(db: PgTestDatabase) -> None:
    assert r.MODEL_SERVICE_ROLE not in r.SERVICE_ROLES
    flags = row(
        db,
        "SELECT rolsuper, rolcreatedb, rolcreaterole, rolbypassrls, rolreplication FROM pg_roles WHERE rolname = :r",
        r=r.MODEL_SERVICE_ROLE,
    )
    assert not any(flags)


def test_the_model_role_cannot_write_caps_nor_change_any_row(db: PgTestDatabase) -> None:
    caps_with(db, {})
    book = ledger(db)
    assert book.reserve(uuid4(), scope(), Decimal("0")) is None
    models = db.as_role(r.MODEL_SERVICE_ROLE)
    for sql in (
        "SELECT tia.record_model_budget_caps(1, repeat('0', 64), repeat('0', 64), ARRAY['global', 'shadow'], "
        "ARRAY[1, 1]::numeric[])",
        "INSERT INTO tia.model_budget_caps VALUES ('global', 1, 1, repeat('0', 64), repeat('0', 64), 'x', now())",
        "UPDATE tia.model_budget_reservations SET amount_usd = 0",
        "DELETE FROM tia.model_budget_reservations",
        "INSERT INTO tia.model_budget_settlements VALUES (gen_random_uuid(), 'BILLED', 0, 'CALL', 1, now())",
        "UPDATE tia.model_gateway_leases SET generation = generation + 1",
    ):
        with pytest.raises(DBAPIError, match=r"permission denied|droit"), models.begin() as connection:
            connection.execute(text(sql))


# --- réservation : plafonds, concurrence, tout ou rien ---------------------------------------------------------------


def test_concurrent_reservations_never_exceed_a_cap(db: PgTestDatabase) -> None:
    exp = experiment()
    caps_with(db, {f"experiment:{exp}": Decimal("5")})
    book = ledger(db)
    results: list[ReservationRefused | None] = []
    lock = threading.Lock()

    def worker() -> None:
        outcome = book.reserve(uuid4(), scope(exp), Decimal("1"))
        with lock:
            results.append(outcome)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(1 for outcome in results if outcome is None) == 5
    assert book.committed(("experiment", exp, NOW.date().isoformat())) == Decimal("5")


def test_a_reservation_is_all_or_nothing_across_its_keys(db: PgTestDatabase) -> None:
    exp = experiment()
    book = ledger(db)
    caps_with(db, {f"experiment:{exp}": Decimal("100")})
    role_now = book.committed(("role", "EVALUATION", "d"))
    caps_with(db, {f"experiment:{exp}": Decimal("100"), "role:EVALUATION": role_now + Decimal("1")})
    refused = book.reserve(uuid4(), scope(exp, role="EVALUATION"), Decimal("2"))
    assert refused is not None and refused.key == ("role", "EVALUATION", NOW.date().isoformat())
    assert book.committed(("experiment", exp, "d")) == 0  # rien n'est écrit sur les autres clés


def test_a_key_without_cap_is_refused(db: PgTestDatabase) -> None:
    caps_with(db, {})
    refused = ledger(db).reserve(uuid4(), scope(experiment()), Decimal("0"))
    assert refused is not None and refused.key[0] == "experiment" and refused.cap is None


def test_the_last_complete_cap_set_prevails(db: PgTestDatabase) -> None:
    exp = experiment()
    caps_with(db, {f"experiment:{exp}": Decimal("10")})
    caps_with(db, {})  # nouveau jeu sans cette expérience : elle n'a plus de plafond
    assert ledger(db).reserve(uuid4(), scope(exp), Decimal("1")) is not None


def test_shipped_zero_caps_refuse_any_paid_amount_and_let_a_zero_cost_call_through(pg_db: PgTestDatabase) -> None:
    with pg_db.child(kind=EnvironmentKind.OPERATIONAL) as fresh:  # aucune dépense du jour dans une base neuve
        _check_shipped_zero_caps(fresh)


def _check_shipped_zero_caps(db: PgTestDatabase) -> None:
    policy = ModelBudgetPolicy(
        policy_version=1,
        per_request_max_usd=Decimal("0.5"),
        global_daily_usd=Decimal("5"),
        per_experiment_daily_usd={"trader-a": Decimal("1.5")},
        shadow_daily_usd=Decimal("0.5"),
    )
    shipped = load_authorization(AUTHORIZATION)
    caps = effective_caps(policy, shipped)
    assert set(caps.values()) == {Decimal("0")}
    record_caps(
        db.as_role("tia_ops"),
        caps,
        policy_version=1,
        policy_sha256=SHA,
        authorization_sha256=file_sha256(AUTHORIZATION),
    )
    book = ledger(db)
    assert book.reserve(uuid4(), scope("trader-a"), Decimal("0.01")) is not None
    assert book.reserve(uuid4(), scope("trader-a"), Decimal("0")) is None  # modèle à prix déclaré nul
    shadow = book.reserve(uuid4(), scope(shadow=True), Decimal("0"))
    assert shadow is not None and shadow.key[0] == "shadow"


def test_an_exhausted_budget_refuses_even_a_zero_cost_call(db: PgTestDatabase) -> None:
    """Un plafond abaissé sous l'engagé du jour arrête tout, appels à prix nul compris (même règle qu'en mémoire)."""
    exp = experiment()
    caps_with(db, {f"experiment:{exp}": Decimal("2")})
    book = ledger(db)
    assert book.reserve(uuid4(), scope(exp), Decimal("1.5")) is None
    caps_with(db, {f"experiment:{exp}": Decimal("1")})
    refused = book.reserve(uuid4(), scope(exp), Decimal("0"))
    assert refused is not None and refused.key[:2] == ("experiment", exp)
    assert refused.committed == Decimal("1.5")


@pytest.mark.parametrize("exhausted", ["LAB", "TRADERS", "COMMON"])
def test_an_exhausted_envelope_leaves_the_others_open(pg_db: PgTestDatabase, exhausted: str) -> None:
    """Montants fictifs d'un centime par rôle, base neuve : l'isolation tient dans la réservation elle-même."""
    cent = Decimal("0.01")
    caps = {f"role:{role}": cent for role in ENVELOPE_OF_ROLE} | {"global": 8 * cent}
    check_envelopes(caps, BudgetEnvelopes(4 * cent, 2 * cent, 2 * cent))
    inside = [role for role, envelope in ENVELOPE_OF_ROLE.items() if envelope == exhausted]
    with pg_db.child(kind=EnvironmentKind.OPERATIONAL) as fresh:  # aucune dépense du jour dans une base neuve
        caps_with(fresh, caps)
        book = ledger(fresh)
        for role in inside:
            assert book.reserve(uuid4(), scope(role=role), cent) is None
            assert book.reserve(uuid4(), scope(role=role), cent) is not None
        for role in set(ENVELOPE_OF_ROLE) - set(inside):
            assert book.reserve(uuid4(), scope(role=role), cent) is None


def test_alert_at_eighty_percent_is_reported(db: PgTestDatabase) -> None:
    exp = experiment()
    caps_with(db, {f"experiment:{exp}": Decimal("10")})
    alerts: list[BudgetAlert] = []
    book = ledger(db, alerts=alerts)
    assert book.reserve(uuid4(), scope(exp), Decimal("7")) is None
    assert not [a for a in alerts if a.key[0] == "experiment"]
    assert book.reserve(uuid4(), scope(exp), Decimal("1")) is None
    (alert,) = [a for a in alerts if a.key[0] == "experiment"]
    assert alert.cap == Decimal("10") and alert.committed == Decimal("8") >= alert.cap * BUDGET_ALERT_FRACTION


def test_the_window_follows_the_database_clock(db: PgTestDatabase) -> None:
    caps_with(db, {})
    book = ledger(db)
    rid = uuid4()
    assert book.reserve(rid, scope(), Decimal("0")) is None  # passerelle au 2026-12-07, base à son propre jour
    reserved_day, wall = row(
        db, "SELECT reserved_day, gateway_wall_at FROM tia.model_budget_reservations WHERE reservation_id = :id", id=rid
    )
    assert reserved_day == db_day(db.engine) and wall == NOW


def test_inputs_are_bounded(db: PgTestDatabase) -> None:
    caps_with(db, {})
    book = ledger(db)
    models = db.as_role(r.MODEL_SERVICE_ROLE)
    calls = (
        ("ARRAY['global','shadow','role:A_A','role:B_B','role:C_C','role:D_D']", Decimal("1")),
        ("ARRAY['global; DROP']", Decimal("1")),
        ("ARRAY['global']", MAX + 1),
        ("ARRAY['global']", Decimal("-1")),
    )
    for keys, amount in calls:
        with pytest.raises(DBAPIError, match=r"hors bornes|double"), models.begin() as connection:
            connection.execute(
                text(
                    f"SELECT * FROM tia.reserve_model_budget(:ref, :pid, :gen, :rid, :rid, :req, {keys}, :amount, :at)"  # noqa: S608 - tableaux constants
                ),
                {
                    "ref": book.gateway_ref,
                    "pid": book.process_id,
                    "gen": book.generation,
                    "rid": uuid4(),
                    "req": uuid4(),
                    "amount": amount,
                    "at": NOW,
                },
            )


def test_repeatable_read_is_refused(db: PgTestDatabase) -> None:
    caps_with(db, {})
    book = ledger(db)
    with pytest.raises(DBAPIError, match="read committed"), db.as_role(r.MODEL_SERVICE_ROLE).begin() as connection:
        connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        connection.execute(
            text("SELECT * FROM tia.reserve_model_budget(:ref, :pid, :gen, :rid, :rid, :req, :keys, 0, :at)"),
            {
                "ref": book.gateway_ref,
                "pid": book.process_id,
                "gen": book.generation,
                "rid": uuid4(),
                "req": uuid4(),
                "keys": ["global"],
                "at": NOW,
            },
        )


# --- régularisation, bail, redémarrage, évincement ----------------------------------------------------------------


def test_settlement_is_unique_and_an_overrun_is_recorded(db: PgTestDatabase) -> None:
    exp = experiment()
    caps_with(db, {f"experiment:{exp}": Decimal("100")})
    book = ledger(db)
    rid = uuid4()
    assert book.reserve(rid, scope(exp), Decimal("2")) is None
    book.settle(rid, Decimal("3"), "BILLED")  # dépassement imputé tel quel
    assert book.last_settlement == "SETTLED"
    assert book.committed(("experiment", exp, "d")) == Decimal("3")
    with pytest.raises(DBAPIError):
        book.settle(rid, Decimal("3"), "BILLED")
    other = uuid4()
    assert book.reserve(other, scope(exp), Decimal("2")) is None
    with pytest.raises(DBAPIError, match="incertaine"):
        book.settle(other, Decimal("1"), "UNCERTAIN")


def test_a_restart_charges_pending_reservations_in_full(db: PgTestDatabase) -> None:
    exp = experiment()
    caps_with(db, {f"experiment:{exp}": Decimal("100")})
    first = ledger(db)
    rid = uuid4()
    assert first.reserve(rid, scope(exp), Decimal("4")) is None
    make_stale(db, first.gateway_ref)
    second = ledger(db, ref=first.gateway_ref)
    assert second.generation == (first.generation or 0) + 1
    billing, actual, reason = row(
        db, "SELECT billing, actual_usd, reason FROM tia.model_budget_settlements WHERE reservation_id = :id", id=rid
    )
    assert (billing, actual, reason) == ("UNCERTAIN", Decimal("4"), "RESTART")
    (events,) = row(
        db, "SELECT count(*) FROM tia.model_gateway_lease_events WHERE gateway_ref = :ref", ref=first.gateway_ref
    )
    assert events == 2


def test_a_fenced_process_is_refused_and_its_late_cost_is_observed_never_lost(db: PgTestDatabase) -> None:
    exp = experiment()
    caps_with(db, {f"experiment:{exp}": Decimal("100")})
    first = ledger(db)
    rid = uuid4()
    assert first.reserve(rid, scope(exp), Decimal("2")) is None
    make_stale(db, first.gateway_ref)
    ledger(db, ref=first.gateway_ref)  # reprise : RESTART à 2
    refused = first.reserve(uuid4(), scope(exp), Decimal("1"))
    assert refused is not None and refused.key == FENCED_KEY
    first.settle(rid, Decimal("5"), "BILLED")  # le fournisseur a facturé 5 au processus évincé
    assert first.last_settlement == "FENCED"
    restart = row(db, "SELECT actual_usd, reason FROM tia.model_budget_settlements WHERE reservation_id = :id", id=rid)
    assert tuple(restart) == (Decimal("2"), "RESTART")  # jamais modifiée
    late = row(db, "SELECT actual_usd FROM tia.model_budget_late_settlements WHERE reservation_id = :id", id=rid)
    assert late[0] == Decimal("5")
    assert first.committed(("experiment", exp, "d")) == Decimal("5")  # le dépassement compte


def test_a_late_observation_never_lowers_the_committed_amount(db: PgTestDatabase) -> None:
    exp = experiment()
    caps_with(db, {f"experiment:{exp}": Decimal("100")})
    first = ledger(db)
    rid = uuid4()
    assert first.reserve(rid, scope(exp), Decimal("3")) is None
    make_stale(db, first.gateway_ref)
    ledger(db, ref=first.gateway_ref)
    first.settle(rid, Decimal("0"), "NOT_BILLED")
    assert first.committed(("experiment", exp, "d")) == Decimal("3")


def test_a_reservation_of_an_unknown_generation_is_refused_by_the_foreign_key(db: PgTestDatabase) -> None:
    book = ledger(db)
    with pytest.raises(DBAPIError, match=r"foreign key|clé étrangère"), db.engine.begin() as connection:
        connection.execute(text(f"SET LOCAL ROLE {r.OWNER_ROLE}"))
        connection.execute(
            text(
                "INSERT INTO tia.model_budget_reservations (reservation_id, call_id, request_id, gateway_ref, "
                "process_id, generation, budget_keys, amount_usd, reserved_at, gateway_wall_at) VALUES "
                "(gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), :ref, :pid, 99, ARRAY['global'], 0, "
                "clock_timestamp(), clock_timestamp())"
            ),
            {"ref": book.gateway_ref, "pid": book.process_id},
        )


def test_a_held_lease_cannot_be_taken(db: PgTestDatabase) -> None:
    first = ledger(db)
    with pytest.raises(DBAPIError, match="bail détenu"):
        ledger(db, ref=first.gateway_ref)


def _lock_waiters(db: PgTestDatabase) -> int:
    with db.engine.connect() as connection:
        value: int = connection.execute(
            text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
        ).scalar_one()
    return value


def _wait_for_waiters(db: PgTestDatabase, count: int) -> None:
    deadline = time.monotonic() + 4
    while _lock_waiters(db) < count:
        assert time.monotonic() < deadline, f"{count} sessions en attente attendues"
        time.sleep(0.05)


class _Sessions:
    """Sessions concurrentes : chacune tourne dans son fil et range son résultat ou son erreur de base."""

    def __init__(self) -> None:
        self.outcomes: dict[str, object] = {}
        self.threads: list[threading.Thread] = []

    def start(self, name: str, call: Callable[[], object]) -> None:
        def run() -> None:
            try:
                self.outcomes[name] = call()
            except DBAPIError as error:  # résultat examiné par le test
                self.outcomes[name] = error

        thread = threading.Thread(target=run, name=name)
        self.threads.append(thread)
        thread.start()

    def join(self) -> None:
        for thread in self.threads:
            thread.join(timeout=30)
            assert not thread.is_alive(), thread.name
        deadlocks = [v for v in self.outcomes.values() if isinstance(v, DBAPIError) and "deadlock" in str(v)]
        assert not deadlocks, deadlocks


def _hold_key(connection: Connection, key: str) -> None:
    connection.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"model:{key}"})


def _settlements(db: PgTestDatabase, reservation_id: UUID) -> list[tuple[str, Decimal]]:
    with db.engine.connect() as connection:
        rows = connection.execute(
            text("SELECT reason, actual_usd FROM tia.model_budget_settlements WHERE reservation_id = :id"),
            {"id": reservation_id},
        ).all()
    return [(str(reason), Decimal(actual)) for reason, actual in rows]


def _late(db: PgTestDatabase, reservation_id: UUID) -> int:
    (count,) = row(
        db, "SELECT count(*) FROM tia.model_budget_late_settlements WHERE reservation_id = :id", id=reservation_id
    )
    return int(count)


def test_reservation_takeover_and_settlement_never_deadlock(db: PgTestDatabase) -> None:
    """Revue de la coordination (2026-12-08) : réservation en attente des clés (bail tenu en partage), reprise en
    attente du bail (FOR UPDATE), régularisation. Bail puis clés, dans cet ordre partout : aucun cycle."""
    exp = experiment()
    caps_with(db, {f"experiment:{exp}": Decimal("100")})
    book = ledger(db)
    earlier = uuid4()
    assert book.reserve(earlier, scope(exp), Decimal("1")) is None
    sessions = _Sessions()
    with db.engine.connect() as holder:
        transaction = holder.begin()
        _hold_key(holder, f"experiment:{exp}")
        base = _lock_waiters(db)
        sessions.start("reserve", lambda: book.reserve(uuid4(), scope(exp), Decimal("1")))
        _wait_for_waiters(db, base + 1)
        sessions.start("acquire", lambda: ledger(db, ref=book.gateway_ref))
        _wait_for_waiters(db, base + 2)
        sessions.start("settle", lambda: book.settle(earlier, Decimal("0.4")))
        _wait_for_waiters(db, base + 3)
        transaction.commit()
    sessions.join()
    assert sessions.outcomes["reserve"] is None
    acquire = sessions.outcomes["acquire"]
    assert isinstance(acquire, DBAPIError) and "bail détenu" in str(acquire)  # bail frais : la reprise est refusée
    assert book.last_settlement == "SETTLED"
    assert _settlements(db, earlier) == [("CALL", Decimal("0.4"))]
    assert _late(db, earlier) == 0


def test_a_takeover_waits_for_an_in_flight_settlement(db: PgTestDatabase) -> None:
    """Bail périmé : la régularisation déjà engagée sur le bail passe d'abord ; la reprise ne l'impute pas une seconde
    fois (RESTART) et n'en fait pas une observation tardive."""
    exp = experiment()
    caps_with(db, {f"experiment:{exp}": Decimal("100")})
    book = ledger(db)
    earlier = uuid4()
    assert book.reserve(earlier, scope(exp), Decimal("1")) is None
    make_stale(db, book.gateway_ref)
    sessions = _Sessions()
    with db.engine.connect() as holder:
        transaction = holder.begin()
        _hold_key(holder, f"experiment:{exp}")
        base = _lock_waiters(db)
        sessions.start("settle", lambda: book.settle(earlier, Decimal("0.7")))
        _wait_for_waiters(db, base + 1)
        sessions.start("acquire", lambda: ledger(db, ref=book.gateway_ref))
        _wait_for_waiters(db, base + 2)
        transaction.commit()
    sessions.join()
    assert book.last_settlement == "SETTLED"
    assert isinstance(sessions.outcomes["acquire"], PostgresBudgetLedger)
    (generation,) = row(
        db, "SELECT generation FROM tia.model_gateway_leases WHERE gateway_ref = :r", r=book.gateway_ref
    )
    assert generation == 2
    assert _settlements(db, earlier) == [("CALL", Decimal("0.7"))]
    assert _late(db, earlier) == 0


# --- laboratoire ----------------------------------------------------------------------------------------------------


def test_lab_budgets_come_from_the_signed_experiment(db: PgTestDatabase) -> None:
    caps_with(db, {})
    lab = Lab(PgLabRegistry(db.as_role("tia_lab")))
    funded = lab.experiment(model_budget_usd=Decimal("2"))
    unfunded = lab.experiment(model_budget_usd=Decimal("0"))
    book = ledger(db)
    book.register_lab_experiment(funded.experiment_id, Decimal("2"))
    with pytest.raises(ValueError, match="préenregistrement"):
        book.register_lab_experiment(funded.experiment_id, Decimal("3"))
    lab_scope = scope(role="RESEARCH", lab_experiment_id=funded.experiment_id)
    assert book.reserve(uuid4(), lab_scope, Decimal("1.5")) is None
    assert (
        book.reserve(uuid4(), scope(role="RESEARCH", lab_experiment_id=funded.experiment_id), Decimal("1")) is not None
    )
    zero = book.reserve(uuid4(), scope(role="RESEARCH", lab_experiment_id=unfunded.experiment_id), Decimal("0"))
    assert zero is not None and zero.key[0] == "lab"
    unknown = book.reserve(uuid4(), scope(role="RESEARCH", lab_experiment_id=uuid4()), Decimal("0"))
    assert unknown is not None and unknown.cap is None
    cap, committed = row(db, "SELECT * FROM tia.lab_model_budget(:id)", id=funded.experiment_id)
    assert (cap, committed) == (Decimal("2"), Decimal("1.5"))


# --- journal des appels et coûts ------------------------------------------------------------------------------------


def _call(engine: Engine, origin: str, recorded_at: datetime) -> UUID:
    call_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tia.model_calls (call_id, request_id, attempt, role, status, billing, shadow, started_at, "
                "finished_at, reserved_usd, cost_usd, data_origin, payload, payload_sha256, recorded_at) VALUES "
                "(:id, gen_random_uuid(), 1, 'TRADE_DECISION', 'OK', 'BILLED', false, :at, :at, 0.02, 0.01, :origin, "
                "'{}', repeat('0', 64), :recorded)"
            ),
            {"id": call_id, "at": NOW, "origin": origin, "recorded": recorded_at},
        )
    return call_id


def test_call_journal_is_outside_the_environment_guard_and_server_stamped(db: PgTestDatabase) -> None:
    models = db.as_role(r.MODEL_SERVICE_ROLE)
    for origin in ("SIMULATED", "EXTERNAL_HISTORICAL"):
        call_id = _call(models, origin, datetime(2000, 1, 1, tzinfo=UTC))
        (recorded,) = row(db, "SELECT recorded_at FROM tia.model_calls WHERE call_id = :id", id=call_id)
        assert recorded.year > 2000  # imposé par le serveur
    with pytest.raises(DBAPIError):
        _call(models, "XM_REAL", NOW)
    assert set(r.ENVIRONMENT_EXEMPT) == {
        "costs",
        "model_calls",
        "source_items",
        "durable_readings",
        "command_transitions",
        "stop_move_releases",
        "position_tickets",
    }


def test_costs_link_a_model_call_and_a_lab_experiment(db: PgTestDatabase) -> None:
    models = db.as_role(r.MODEL_SERVICE_ROLE)
    call_id = _call(models, "SIMULATED", NOW)
    insert = (
        "INSERT INTO tia.costs (cost_id, scope, category, period_start, period_end, amount_usd, payload, "
        "payload_sha256, model_call_id, lab_experiment_id) VALUES (gen_random_uuid(), :scope, :category, :at, :at, "
        "0.01, '{}', repeat('0', 64), :call, :lab)"
    )
    with models.begin() as connection:
        connection.execute(
            text(insert),
            {"scope": "LAB_EXPERIMENT", "category": "AI_MODEL", "at": NOW, "call": call_id, "lab": uuid4()},
        )
    for scope_, category, lab in (("SHARED", "AI_MODEL", uuid4()), ("SHARED", "INFRASTRUCTURE", None)):
        with pytest.raises(DBAPIError, match="costs_"), models.begin() as connection:
            connection.execute(
                text(insert), {"scope": scope_, "category": category, "at": NOW, "call": uuid4(), "lab": lab}
            )


# --- conformité : même scénario sur les deux implémentations ----------------------------------------------------------


def test_in_memory_and_postgres_ledgers_agree(db: PgTestDatabase) -> None:
    exp = experiment()
    policy = ModelBudgetPolicy(
        policy_version=1,
        per_request_max_usd=Decimal("1"),
        global_daily_usd=Decimal("1000000"),
        per_experiment_daily_usd={exp: Decimal("5")},
        shadow_daily_usd=Decimal("0"),
    )
    authorization = ModelSpendAuthorization(
        paid_daily_usd_authorized=Decimal("1000000"), decided_on=date(2026, 12, 7), decided_by="OWNER"
    )
    caps_with(db, {f"experiment:{exp}": Decimal("5"), "shadow": Decimal("0")})
    memory = InMemoryBudgetLedger(policy, authorization)
    persistent = ledger(db)
    for book in (memory, persistent):
        ids = [uuid4() for _ in range(4)]
        outcomes = [book.reserve(i, scope(exp), Decimal("2")) is None for i in ids[:3]]
        assert outcomes == [True, True, False]
        book.settle(ids[0], Decimal("0.5"), "BILLED")
        book.settle(ids[1], Decimal("2"), "UNCERTAIN")
        assert book.reserve(ids[3], scope(exp), Decimal("2.5")) is None
        assert book.reserve(uuid4(), scope(exp, shadow=True), Decimal("0")) is not None
        assert book.reserve(uuid4(), scope(experiment()), Decimal("0")) is not None
        assert book.committed(("experiment", exp, NOW.date().isoformat())) == Decimal("5")


# --- migration ------------------------------------------------------------------------------------------------------


def _model_role_snapshot(engine: Engine) -> dict[str, Any]:
    """Droits effectifs de ``tia_models`` dans une base : tables, fonctions, réglages et attributs du rôle."""
    role = r.MODEL_SERVICE_ROLE
    with engine.connect() as connection:
        tables = connection.execute(
            text(
                "SELECT n.nspname || '.' || c.relname || ':' || p.priv FROM pg_class AS c "
                "JOIN pg_namespace AS n ON n.oid = c.relnamespace "
                "CROSS JOIN unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE']) AS p(priv) "
                "WHERE n.nspname IN ('tia', 'lab') AND c.relkind IN ('r', 'p', 'v') "
                "AND has_table_privilege(:role, c.oid, p.priv) ORDER BY 1"
            ),
            {"role": role},
        ).scalars()
        functions = connection.execute(
            text(
                "SELECT p.oid::regprocedure::text FROM pg_proc AS p JOIN pg_namespace AS n ON n.oid = p.pronamespace "
                "WHERE n.nspname IN ('tia', 'lab') AND p.prorettype <> 'trigger'::regtype "
                "AND has_function_privilege(:role, p.oid, 'EXECUTE') ORDER BY 1"
            ),
            {"role": role},
        ).scalars()
        settings = connection.execute(
            text(
                "SELECT s.setconfig FROM pg_db_role_setting AS s JOIN pg_roles AS o ON o.oid = s.setrole "
                "JOIN pg_database AS d ON d.oid = s.setdatabase "
                "WHERE o.rolname = :role AND d.datname = current_database()"
            ),
            {"role": role},
        ).scalar_one_or_none()
        attributes = connection.execute(
            text(
                "SELECT rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls, rolinherit "
                "FROM pg_roles WHERE rolname = :role"
            ),
            {"role": role},
        ).one()
        members = connection.execute(
            text(
                "SELECT g.rolname FROM pg_auth_members AS m JOIN pg_roles AS g ON g.oid = m.roleid "
                "JOIN pg_roles AS u ON u.oid = m.member WHERE u.rolname = :role ORDER BY 1"
            ),
            {"role": role},
        ).scalars()
        return {
            "tables": list(tables),
            "functions": list(functions),
            "settings": sorted(settings or []),
            "attributes": tuple(attributes),
            "member_of": list(members),
        }


def test_the_model_role_is_the_same_on_a_fresh_a_migrated_and_a_re_migrated_database(pg_db: PgTestDatabase) -> None:
    """Base neuve (chaîne complète d'un trait), base migrée (0007 puis 0008) et base redescendue puis remontée : mêmes
    droits pour ``tia_models``, sans privilège de rôle, et aucun ``EXECUTE`` sur les fonctions du courtier."""
    with pg_db.scratch() as fresh:
        migrate.upgrade(fresh, environment_kind=EnvironmentKind.OPERATIONAL)
        reference = _model_role_snapshot(fresh)
    with pg_db.scratch() as migrated:
        migrate.upgrade(migrated, "0007", environment_kind=EnvironmentKind.OPERATIONAL)
        migrate.upgrade(migrated)
        assert _model_role_snapshot(migrated) == reference
        migrate.downgrade(migrated, "0007")
        migrate.upgrade(migrated)
        assert _model_role_snapshot(migrated) == reference
    assert reference["attributes"] == (False, False, False, False, False, True)
    assert reference["member_of"] == []
    # fonctions appelables (les fonctions de déclencheur, exécutables par PUBLIC, ne s'appellent pas directement)
    assert not [f for f in reference["functions"] if f.split("(", 1)[0].removeprefix("tia.") in r.BUDGET_FUNCTION_ROLES]
    assert not [f for f in reference["functions"] if "broker" in f or "connector" in f]
    granted = {sig.split("(", 1)[0] for sig, roles in r.MODEL_FUNCTION_GRANTS.items() if r.MODEL_SERVICE_ROLE in roles}
    model_functions = {sig.split("(", 1)[0] for sig in r.MODEL_FUNCTION_GRANTS}
    executable = {f.split("(", 1)[0].removeprefix("tia.") for f in reference["functions"]}
    assert executable & model_functions == granted  # les aides des migrations antérieures restent à PUBLIC
    writes = [t for t in reference["tables"] if not t.endswith(":SELECT")]
    assert writes == ["tia.costs:INSERT", "tia.model_calls:INSERT"]
    assert sorted(reference["settings"]) == sorted(f"{k}={v}" for k, v in r.MODEL_ROLE_TIMEOUTS.items())


HISTORY_ROWS = {
    "model_calls": (
        r.OWNER_ROLE,
        "INSERT INTO tia.model_calls (call_id, request_id, attempt, role, status, billing, shadow, started_at, "
        "finished_at, reserved_usd, cost_usd, data_origin, payload, payload_sha256, recorded_at) VALUES "
        "(gen_random_uuid(), gen_random_uuid(), 1, 'TRADE_DECISION', 'OK', 'NOT_BILLED', false, now(), now(), 0, 0, "
        "'SIMULATED', '{}', repeat('0', 64), now())",
    ),
    "model_budget_caps": (
        "tia_ops",
        "SELECT tia.record_model_budget_caps(1, repeat('0', 64), repeat('0', 64), ARRAY['global', 'shadow'], "
        "ARRAY[0, 0]::numeric[])",
    ),
    "model_gateway_lease_events": (
        r.MODEL_SERVICE_ROLE,
        "SELECT tia.acquire_model_gateway_lease('gw-down', gen_random_uuid())",
    ),
}


def test_the_migration_goes_down_and_up(pg_db: PgTestDatabase) -> None:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, "0008", environment_kind=EnvironmentKind.SIMULATION)
        assert migrate.current_revision(engine) == "0008"
        migrate.downgrade(engine, "0007")
        with engine.connect() as connection:
            left = connection.execute(
                text("SELECT count(*) FROM pg_tables WHERE schemaname = 'tia' AND tablename LIKE 'model_%'")
            ).scalar_one()
            columns = connection.execute(
                text(
                    "SELECT count(*) FROM information_schema.columns WHERE (table_name = 'costs' AND column_name IN "
                    "('model_call_id', 'lab_experiment_id')) OR (table_name = 'experiments' AND column_name = "
                    "'model_budget_usd')"
                )
            ).scalar_one()
        assert left == 0 and columns == 0
        migrate.upgrade(engine, "0008")
        assert migrate.current_revision(engine) == "0008"


@pytest.mark.parametrize("history", sorted(HISTORY_ROWS))
def test_the_migration_refuses_to_go_down_over_any_history(pg_db: PgTestDatabase, history: str) -> None:
    """Appels, plafonds (empreinte de l'autorisation du propriétaire) et baux : aucune descente ne les efface."""
    role, sql = HISTORY_ROWS[history]
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, "0008", environment_kind=EnvironmentKind.SIMULATION)
        with engine.begin() as connection:
            connection.execute(text(f"SET LOCAL ROLE {role}"))
            connection.execute(text(sql))
        with pytest.raises(DBAPIError, match="descente refusée"):
            migrate.downgrade(engine, "0007")
        assert migrate.current_revision(engine) == "0008"
