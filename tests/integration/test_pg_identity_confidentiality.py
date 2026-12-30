"""Confidentialité des cinq tables qui portent l'identité du compte (V17-g ; conception
``docs/ui/conception-confidentialite-comptes.md`` v2, SHA-256 ``0834a909…``).

À la tête, seuls ``tia_control`` et ``tia_exec`` lisent ``account_snapshots``, ``deals``, ``order_commands``,
``management_commands`` et ``symbol_specs`` ; ``tia_ui`` ne lit que la vue ``account_snapshot_latest`` (0012). Les
droits sont lus **effectifs** (``PUBLIC`` et appartenances comprises), table et colonne, ``payload`` et
``payload_sha256`` compris, et chaque refus est éprouvé par une vraie requête (42501). La garde de fin de montée annule
la migration au moindre écart, contournement compris (vue, fonction ``SECURITY DEFINER``) ; la descente refuse dès
qu'une ligne existe (55000) et ne rend rien à ``tia_ui``.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from tests.integration.test_pg_ui_grants import IDENTITY_ROWS, WITNESSES, put_identity_row, wait_for_a_lock_wait
from tests.pg_support import PgTestDatabase
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db import migrate
from traderia.storage.db import roles as r
from traderia.storage.db.records import ContractStore

pytestmark = pytest.mark.integration

REVISION, PREVIOUS = "0014", "0013"  # fixé à l'atterrissage, après la garde du Lab (0013)
SIMULATION = EnvironmentKind.SIMULATION
# Écrits en toutes lettres : une constante changée par erreur dans ``roles`` ne déplace pas l'attente.
READERS = ("tia_control", "tia_exec")
REVOKED = ("tia_strategy", "tia_agent", "tia_ops", "tia_lab")
NEVER = ("tia_ui", "tia_models", "tia_sources", "public")
TABLES = ("account_snapshots", "deals", "order_commands", "management_commands", "symbol_specs")
OTHER_ROLES = (*REVOKED, "tia_ui", "tia_models", "tia_sources")  # rôles de service sans lecture


def refusal(engine: Engine, sql: str) -> str | None:
    with pytest.raises(DBAPIError) as caught, engine.begin() as connection:
        connection.execute(text(sql))
    return getattr(caught.value.orig, "sqlstate", None)


def columns_of(engine: Engine, table: str) -> list[str]:
    with engine.connect() as connection:
        return list(
            connection.execute(
                text(
                    "SELECT a.attname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'tia' AND c.relname = :t AND a.attnum > 0 AND NOT a.attisdropped ORDER BY 1"
                ),
                {"t": table},
            ).scalars()
        )


def writer_exists(engine: Engine) -> bool:
    with engine.connect() as connection:
        return bool(connection.execute(text("SELECT to_regrole(:r) IS NOT NULL"), {"r": r.SPEND_WRITER}).scalar_one())


def identity_rights(engine: Engine) -> set[tuple[str, str, str]]:
    """Lectures effectives des cinq tables : (rôle, table, ``*`` ou colonne), pour tous les rôles et ``PUBLIC``. Le rôle
    d'écriture du registre des dépenses (0016, hors des services) est relu lui aussi dès qu'il existe : il est global à
    la grappe, et un rôle absent ne lit rien."""
    rights: set[tuple[str, str, str]] = set()
    with engine.connect() as connection:
        writer = (r.SPEND_WRITER,) if writer_exists(engine) else ()
        for table in TABLES:
            for role in (*READERS, *REVOKED, *NEVER, *writer):
                if connection.execute(
                    text("SELECT has_table_privilege(:r, :t, 'SELECT')"), {"r": role, "t": f"tia.{table}"}
                ).scalar_one():
                    rights.add((role, table, "*"))
                    continue
                for column in columns_of(engine, table):
                    if connection.execute(
                        text("SELECT has_column_privilege(:r, :t, :c, 'SELECT')"),
                        {"r": role, "t": f"tia.{table}", "c": column},
                    ).scalar_one():
                        rights.add((role, table, column))
    return rights


# --- constantes ---------------------------------------------------------------------------------------------------


def test_the_constants_follow_the_conception() -> None:
    assert r.IDENTITY_READERS == READERS
    assert r.IDENTITY_REVOKED_ROLES == REVOKED
    assert r.UI_IDENTITY_TABLES == TABLES
    assert set(r.ALL_SERVICE_ROLES) == {*READERS, *REVOKED, "tia_ui", "tia_models", "tia_sources"}


# --- droits à la tête -------------------------------------------------------------------------------------------


def test_only_control_and_exec_read_the_five_tables(pg_db: PgTestDatabase) -> None:
    assert migrate.current_revision(pg_db.engine) == "0023"  # tête : la vue du registre des documents signés
    assert writer_exists(pg_db.engine)  # à la tête, le rôle d'écriture est relu : la preuve ne tient pas au vide
    assert identity_rights(pg_db.engine) == {(role, table, "*") for role in READERS for table in TABLES}


@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize("role", OTHER_ROLES)
def test_every_other_service_is_refused_the_table_and_its_fingerprint(
    pg_db: PgTestDatabase, role: str, table: str
) -> None:
    engine = pg_db.as_role(role)
    assert refusal(engine, f"SELECT count(*) FROM tia.{table}") == "42501"  # noqa: S608 - constantes
    assert refusal(engine, f"SELECT payload, payload_sha256 FROM tia.{table}") == "42501"  # noqa: S608
    assert refusal(engine, f"SELECT payload_sha256 FROM tia.{table}") == "42501"  # noqa: S608


@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize("role", READERS)
def test_control_and_exec_still_read_the_five_tables(pg_db: PgTestDatabase, role: str, table: str) -> None:
    with pg_db.as_role(role).connect() as connection:
        connection.execute(text(f"SELECT count(*), max(payload_sha256) FROM tia.{table}"))  # noqa: S608


def test_the_ui_still_reads_its_view_and_nothing_behind_it(pg_db: PgTestDatabase) -> None:
    ui = pg_db.as_role(r.UI_ROLE)
    with ui.connect() as connection:
        connection.execute(text(f"SELECT count(*) FROM tia.{r.UI_SNAPSHOT_VIEW}"))  # noqa: S608 - constante
    assert refusal(ui, "SELECT count(*) FROM tia.account_snapshots") == "42501"


def test_no_exec_command_is_visible_outside_control_and_exec(pg_db: PgTestDatabase) -> None:
    """La commande signée voyage dans ``exec.commands`` : la sécurité par ligne la réserve déjà aux deux lecteurs."""
    key = "c4-identity-" + datetime.now(UTC).strftime("%H%M%S%f")
    with pg_db.as_role("tia_control").begin() as connection:
        connection.execute(
            text("INSERT INTO tia.queue_messages (queue, dedup_key, body_json) VALUES ('exec.commands', :k, '{}')"),
            {"k": key},
        )
    for role in (*REVOKED, "tia_ui", "tia_models", "tia_sources"):
        engine = pg_db.as_role(role)
        try:
            with engine.connect() as connection:
                seen = connection.execute(
                    text("SELECT count(*) FROM tia.queue_messages WHERE dedup_key = :k"), {"k": key}
                ).scalar_one()
        except DBAPIError as error:
            assert getattr(error.orig, "sqlstate", None) == "42501", role
        else:
            assert seen == 0, role
    with pg_db.as_role("tia_exec").connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM tia.queue_messages WHERE dedup_key = :k"), {"k": key}
            ).scalar_one()
            == 1
        )


# --- garde de fin de montée -------------------------------------------------------------------------------------


@contextmanager
def before_the_migration(pg_db: PgTestDatabase) -> Iterator[Engine]:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, PREVIOUS, environment_kind=SIMULATION)
        yield engine


def guard_refusal(engine: Engine, *setup: str) -> str:
    with engine.begin() as connection:
        for statement in setup:
            connection.execute(text(statement))
    with pytest.raises(DBAPIError) as caught:
        migrate.upgrade(engine, REVISION, environment_kind=SIMULATION)
    assert getattr(caught.value.orig, "sqlstate", None) == "42501"
    assert migrate.current_revision(engine) == PREVIOUS  # toute la migration est annulée
    message = str(caught.value.orig)
    for hidden in WITNESSES:
        assert hidden not in message
    return message


def test_the_upgrade_succeeds_on_a_clean_base_and_removes_the_four_readers(pg_db: PgTestDatabase) -> None:
    with before_the_migration(pg_db) as engine:
        before = identity_rights(engine)
        for role in REVOKED:
            assert any(granted == role for granted, _, _ in before), role  # la 0012 les laissait lire
        migrate.upgrade(engine, REVISION, environment_kind=SIMULATION)
        assert identity_rights(engine) == {(role, table, "*") for role in READERS for table in TABLES}


@pytest.mark.parametrize(
    ("setup", "named"),
    [
        (("GRANT SELECT ON tia.deals TO PUBLIC",), "lecture public tia.deals"),
        (("GRANT SELECT (payload_sha256) ON tia.order_commands TO tia_models",), "tia.order_commands.payload_sha256"),
        (("GRANT SELECT (payload) ON tia.symbol_specs TO tia_sources",), "tia.symbol_specs.payload"),
        (("GRANT SELECT ON tia.account_snapshots TO tia_ui",), "lecture tia_ui tia.account_snapshots"),
        (
            (
                "CREATE VIEW tia.c4_leak AS SELECT count(*) AS n FROM tia.deals",
                "GRANT SELECT ON tia.c4_leak TO tia_ops",
            ),
            "vue tia.c4_leak (tia_ops)",
        ),
        (
            (
                "CREATE VIEW tia.c4_inner AS SELECT payload FROM tia.management_commands",
                "CREATE VIEW tia.c4_outer AS SELECT count(*) AS n FROM tia.c4_inner",
                "GRANT SELECT ON tia.c4_outer TO tia_strategy",
            ),
            "vue tia.c4_outer (tia_strategy)",
        ),
        (
            (f"GRANT SELECT ON tia.{r.UI_SNAPSHOT_VIEW} TO tia_agent",),
            f"vue tia.{r.UI_SNAPSHOT_VIEW} (tia_agent)",
        ),
        (
            (
                "CREATE FUNCTION tia.c4_leak() RETURNS bigint LANGUAGE sql SECURITY DEFINER "
                "SET search_path = pg_catalog AS 'SELECT count(*) FROM tia.account_snapshots'",
                "REVOKE EXECUTE ON FUNCTION tia.c4_leak() FROM PUBLIC",
                "GRANT EXECUTE ON FUNCTION tia.c4_leak() TO tia_lab",
            ),
            "fonction tia.c4_leak() (tia_lab)",
        ),
    ],
    ids=["public", "column-models", "column-sources", "ui-table", "view", "view-of-view", "ui-view", "definer"],
)
def test_the_guard_cancels_the_migration_on_any_surviving_access(
    pg_db: PgTestDatabase, setup: tuple[str, ...], named: str
) -> None:
    with before_the_migration(pg_db) as engine:
        assert named in guard_refusal(engine, *setup)


def test_the_guard_counts_a_membership_in_a_reader_role(pg_db: PgTestDatabase) -> None:
    """Une appartenance de rôle vaut pour tout le serveur : retirée dans tous les cas, avant la fin du test."""
    with before_the_migration(pg_db) as engine:
        try:
            message = guard_refusal(engine, "GRANT tia_exec TO tia_ops")
        finally:
            with engine.begin() as connection:
                connection.execute(text("REVOKE tia_exec FROM tia_ops"))
        assert "lecture tia_ops tia.account_snapshots" in message


def test_the_guard_reports_a_reader_that_lost_its_right(pg_db: PgTestDatabase) -> None:
    """La garde vérifie la liste dans les deux sens : un lecteur prévu qui ne lit plus est aussi un écart."""
    with before_the_migration(pg_db) as engine:
        assert "lecture manquante tia_exec tia.deals" in guard_refusal(
            engine, "REVOKE SELECT ON tia.deals FROM tia_exec"
        )


# --- descente ---------------------------------------------------------------------------------------------------


def test_the_downgrade_on_empty_tables_restores_exactly_the_previous_rights(pg_db: PgTestDatabase) -> None:
    with before_the_migration(pg_db) as engine:
        before = identity_rights(engine)
        migrate.upgrade(engine, REVISION, environment_kind=SIMULATION)
        migrate.downgrade(engine, PREVIOUS)
        assert migrate.current_revision(engine) == PREVIOUS
        after = identity_rights(engine)
        assert after == before
        assert not any(role == "tia_ui" for role, _, _ in after)  # rien à l'interface


@pytest.mark.parametrize("table", TABLES)
def test_the_downgrade_refuses_while_a_table_holds_an_account_identity(pg_db: PgTestDatabase, table: str) -> None:
    with before_the_migration(pg_db) as engine:
        migrate.upgrade(engine, REVISION, environment_kind=SIMULATION)
        reduced = identity_rights(engine)
        put_identity_row(engine, table)
        with pytest.raises(DBAPIError) as caught:
            migrate.downgrade(engine, PREVIOUS)
        assert getattr(caught.value.orig, "sqlstate", None) == "55000"
        message = str(caught.value.orig)
        assert f"refusée : la table tia.{table} contient des lignes" in message
        for hidden in WITNESSES:
            assert hidden not in message
        assert migrate.current_revision(engine) == REVISION
        assert identity_rights(engine) == reduced  # rien n'a bougé


def test_every_table_has_its_witness_row() -> None:
    assert tuple(IDENTITY_ROWS) == TABLES


def test_an_insert_in_flight_makes_the_downgrade_wait_then_refuse(pg_db: PgTestDatabase) -> None:
    """Une ligne non validée retient la descente sur son verrou ; validée, la descente la voit et refuse."""
    with before_the_migration(pg_db) as engine:
        migrate.upgrade(engine, REVISION, environment_kind=SIMULATION)
        outcome: list[BaseException | None] = []

        def downgrade() -> None:
            try:
                migrate.downgrade(engine, PREVIOUS)
            except DBAPIError as error:
                outcome.append(error)
            else:
                outcome.append(None)

        with engine.connect() as writer:
            transaction = writer.begin()
            ContractStore(engine).put(IDENTITY_ROWS["deals"](), connection=writer)
            worker = threading.Thread(target=downgrade)
            worker.start()
            try:
                assert wait_for_a_lock_wait(engine)
                assert not outcome  # la descente attend
            finally:
                transaction.commit()
                worker.join(timeout=30)
        assert not worker.is_alive()
        (error,) = outcome
        assert isinstance(error, DBAPIError)
        assert "la table tia.deals contient des lignes" in str(error.orig)
        assert migrate.current_revision(engine) == REVISION


# --- fonctions SECURITY DEFINER : liste fermée et droits effectifs (E5a, limite H-PG-IDENTITY-DEFINER) ------------
# La garde reconnaît une fonction au nom de la table écrit dans son texte ; une recherche textuelle n'est pas une preuve
# exhaustive. La preuve tient ici au catalogue : toute fonction ``SECURITY DEFINER`` de la base, quel que soit son
# schéma, figure dans cette liste fermée, relue une à une ; chacune ne s'exécute que pour les rôles qu'elle nomme
# (``has_function_privilege`` : droits effectifs, ``PUBLIC`` et appartenances comprises) ; aucun rôle applicatif
# n'hérite d'un autre. Une seule lit des tables d'identité : ``tia.move_command`` (0018), dans ``order_commands`` et
# ``management_commands``, et seulement l'identifiant, le type, le compte et les dates. Elle ne rend qu'un numéro et
# une heure, ses messages ne portent aucune valeur, et seul ``tia_exec``, déjà lecteur de ces tables, l'exécute. Une
# fonction nouvelle, même légitime, fait échouer le test jusqu'à sa relecture et son ajout ici, par un commit à part.
CLOSED_LIST: dict[str, tuple[str, ...]] = {
    # 0006 et 0011 : marques de visibilité, déclencheurs seulement, exécutables par aucun rôle
    "lab.mark_visible()": (),
    "tia.mark_source_visible()": (),
    # 0007 : baux du connecteur et budgets du courtier
    "tia.acquire_connector_lease(text, text, uuid)": ("tia_exec",),
    "tia.heartbeat_connector_lease(text, uuid, bigint)": ("tia_exec",),
    "tia.release_connector_lease(text, uuid, bigint)": ("tia_exec",),
    "tia.reserve_broker_budget(text[], text, text, text, uuid, bigint, timestamptz)": ("tia_exec",),
    "tia.purge_broker_budget_reservations(integer)": ("tia_ops",),
    "tia.set_broker_budget_ceiling(text, integer, integer, text)": ("tia_ops",),
    # 0008 : budgets d'IA ; tia_ui n'exécute plus rien depuis la 0012
    "tia.model_budget_committed_on(text, date)": (),
    "tia.model_budget_cap(text)": (),
    "tia.record_model_budget_caps(integer, text, text, text[], numeric[])": ("tia_ops",),
    "tia.acquire_model_gateway_lease(text, uuid)": ("tia_models",),
    "tia.heartbeat_model_gateway_lease(text, uuid, bigint)": ("tia_models",),
    "tia.reserve_model_budget(text, uuid, bigint, uuid, uuid, uuid, text[], numeric, timestamptz)": ("tia_models",),
    "tia.settle_model_budget(text, uuid, bigint, uuid, text, numeric)": ("tia_models",),
    "tia.model_budget_committed(text)": ("tia_models", "tia_ops"),
    "tia.lab_model_budget(uuid)": ("tia_models", "tia_ops", "tia_lab"),
    # 0015 : journal durable des lectures (roles.READINGS_FUNCTION_GRANTS)
    "tia.publish_durable_reading(text, text, text, timestamptz, timestamptz, integer, integer, integer, jsonb)": (
        "tia_exec",
    ),
    "tia.claim_durable_controller(text, uuid)": ("tia_control",),
    "tia.commit_durable_reading(text, uuid, bigint, jsonb, jsonb, bigint[])": ("tia_control",),
    "tia.purge_durable_readings(text)": ("tia_ops",),
    # 0016 : registre des dépenses d'IA (roles.SPEND_FUNCTION_GRANTS et roles.SPEND_BOUND_FUNCTION_GRANTS). Le rôle
    # d'écriture dédié n'est pas un service : il n'entre pas dans ``ALL_SERVICE_ROLES``, mais il est relu ici.
    "tia.ai_spend_create_identity(uuid)": ("tia_spend_admin",),
    "tia.ai_spend_inscribe(text, text, uuid, bytea, timestamptz, uuid, integer, timestamptz, timestamptz, uuid, "
    "text)": ("tia_spend_admin",),
    "tia.reserve_model_budget_signed(text, uuid, bigint, uuid, uuid, uuid, text[], numeric, timestamptz, numeric, "
    "numeric, text[])": ("tia_models",),
    # 0017 : journal des sorties (roles.EXIT_JOURNAL_FUNCTION_GRANTS)
    "tia.exit_journal_append(uuid, text, text, jsonb)": ("tia_control",),
    # 0018 : journal des commandes (roles.COMMAND_JOURNAL_FUNCTION_GRANTS)
    "tia.move_command(uuid, uuid, text, text, text, timestamptz, bigint, bigint[], uuid, bigint)": ("tia_exec",),
    # 0020 : issue d'une intention d'entrée, avec sa preuve d'audit (roles.ENTRY_OUTCOME_FUNCTION)
    "tia.record_entry_outcome(uuid, text, uuid, text, bigint, text)": ("tia_control",),
    # 0021 : journal des statuts d'une version et blocage de ses entrées (ADR 0036, amendement 1)
    "tia.read_status_journal(text, text)": ("tia_control",),
    # ADR 0048, amendement 1 : levée d'un déplacement de stop sans issue (roles.STOP_MOVE_RELEASE_FUNCTION)
    "tia.release_stop_move(uuid, bigint, uuid, timestamptz, timestamptz, uuid, timestamptz, timestamptz, bigint, "
    "uuid, bigint)": ("tia_exec",),
}
APPLICATION_ROLES = (*r.ALL_SERVICE_ROLES, r.SPEND_WRITER, "public")
WATCHED_ROLES = {*r.ALL_SERVICE_ROLES, r.SPEND_WRITER}


def definer_functions(engine: Engine) -> dict[str, set[str]]:
    """Toutes les fonctions ``SECURITY DEFINER`` hors schémas système -> rôles applicatifs qui peuvent les exécuter."""
    with engine.connect() as connection:
        oids = connection.execute(
            text(
                "SELECT p.oid::regprocedure::text FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE p.prosecdef AND n.nspname <> 'information_schema' AND n.nspname NOT LIKE 'pg\\_%' ORDER BY 1"
            )
        ).scalars()
        return {
            function: {
                role
                for role in APPLICATION_ROLES
                if connection.execute(
                    text("SELECT has_function_privilege(:r, CAST(:f AS regprocedure), 'EXECUTE')"),
                    {"r": role, "f": function},
                ).scalar_one()
            }
            for function in list(oids)
        }


def closed_list(engine: Engine) -> dict[str, set[str]]:
    """La liste fermée, signatures écrites comme le catalogue les rend (``timestamptz``, espaces, schéma)."""
    with engine.connect() as connection:
        named = {
            signature: connection.execute(
                text("SELECT CAST(to_regprocedure(:s) AS text)"), {"s": signature}
            ).scalar_one()
            for signature in CLOSED_LIST
        }
    assert None not in named.values(), named  # chaque fonction de la liste existe
    return {str(named[signature]): set(roles) for signature, roles in CLOSED_LIST.items()}


def test_the_closed_list_agrees_with_the_roles_module() -> None:
    budgets = {s.removeprefix("tia.").split("(")[0]: roles for s, roles in CLOSED_LIST.items() if "connector" in s}
    budgets |= {s.removeprefix("tia.").split("(")[0]: roles for s, roles in CLOSED_LIST.items() if "broker_budget" in s}
    assert budgets == dict(r.BUDGET_FUNCTION_ROLES)
    models = {s.removeprefix("tia."): roles for s, roles in CLOSED_LIST.items() if "model" in s}
    assert models == {
        signature: tuple(role for role in roles if role != r.UI_ROLE)
        for signature, roles in {**r.MODEL_FUNCTION_GRANTS, **r.SPEND_BOUND_FUNCTION_GRANTS}.items()
    }
    spend = {s.removeprefix("tia."): roles for s, roles in CLOSED_LIST.items() if "ai_spend" in s}
    assert spend == dict(r.SPEND_FUNCTION_GRANTS)
    exits = {s.removeprefix("tia."): roles for s, roles in CLOSED_LIST.items() if "exit_journal" in s}
    assert exits == dict(r.EXIT_JOURNAL_FUNCTION_GRANTS)
    assert not {role for roles in CLOSED_LIST.values() for role in roles} - WATCHED_ROLES


def test_every_security_definer_function_is_in_the_closed_list(pg_db: PgTestDatabase) -> None:
    assert set(definer_functions(pg_db.engine)) == set(closed_list(pg_db.engine))


def test_each_privileged_function_runs_only_for_the_roles_it_names(pg_db: PgTestDatabase) -> None:
    assert definer_functions(pg_db.engine) == closed_list(pg_db.engine)


def test_no_application_role_inherits_another_role(pg_db: PgTestDatabase) -> None:
    """Une appartenance donnerait à un rôle les exécutions et les lectures d'un autre : aucune n'existe."""
    with pg_db.engine.connect() as connection:
        memberships = connection.execute(
            text(
                "SELECT pg_get_userbyid(m.roleid), pg_get_userbyid(m.member) FROM pg_auth_members m "
                "WHERE pg_get_userbyid(m.member) = ANY(:roles) OR pg_get_userbyid(m.roleid) = ANY(:roles) ORDER BY 1, 2"
            ),
            {"roles": [*WATCHED_ROLES, r.OWNER_ROLE]},
        ).all()
    assert [(granted, member) for granted, member in memberships if member in WATCHED_ROLES] == []


def test_a_definer_function_that_builds_the_table_name_is_caught_by_the_closed_list(pg_db: PgTestDatabase) -> None:
    """Le cas que la garde textuelle ne voit pas : le nom de la table assemblé à l'exécution. La fonction ouvre bien
    la table à ``tia_ops`` ; le catalogue la montre, hors liste, exécutable par ``tia_ops``."""
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, environment_kind=SIMULATION)
        with engine.begin() as connection:
            connection.execute(text(f"SET LOCAL ROLE {r.OWNER_ROLE}"))
            connection.execute(
                text(
                    "CREATE FUNCTION tia.c4_peek(t text) RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER "
                    "SET search_path = pg_catalog AS $$ DECLARE n bigint; "
                    "BEGIN EXECUTE format('SELECT count(*) FROM tia.%I', t) INTO n; RETURN n; END $$"
                )
            )
            connection.execute(text("REVOKE EXECUTE ON FUNCTION tia.c4_peek(text) FROM PUBLIC"))
            connection.execute(text("GRANT EXECUTE ON FUNCTION tia.c4_peek(text) TO tia_ops"))
        with engine.begin() as connection:
            connection.execute(text("SET LOCAL ROLE tia_ops"))
            assert connection.execute(text("SELECT tia.c4_peek('account_snapshots')")).scalar_one() == 0
        with engine.connect() as connection:
            peek = connection.execute(text("SELECT CAST(to_regprocedure('tia.c4_peek(text)') AS text)")).scalar_one()
        found = definer_functions(engine)
        listed = closed_list(engine)
    assert set(found) - set(listed) == {peek}
    assert found[peek] == {"tia_ops"}
