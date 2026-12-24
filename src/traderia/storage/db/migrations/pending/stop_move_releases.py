"""Levée d'un déplacement de stop sans issue dont la position a disparu (ADR 0048, amendement 1), et tickets successifs
d'une même position (amendement 2, partie A).

**En attente** : Alembic ne lit que ``versions/``. Le numéro et ``down_revision`` se donnent à l'arrivée ; le fichier
passe alors dans ``versions/``. Pour la CI et DEV-SIM seulement, jamais pour la base du propriétaire.

- ``tia.stop_move_releases`` : une levée par commande, en ajout seul, avec ses deux lectures. Ni numéro de compte, ni
  serveur.
- ``tia.release_stop_move`` : seule voie d'écriture, ouverte à ``tia_exec`` seul, sous son bail et avec un battement
  frais. Elle revérifie tout ce que la base peut vérifier ; **elle croit le connecteur sur l'existence des lectures**.
  Elle verrouille la tête de la commande : une issue ou une autre levée en cours d'écriture la fait attendre, puis se
  voit. La même levée, réécrite, ne fait rien.
- ``tia.move_command`` : une condition change. Une commande ``UNKNOWN`` qui a sa levée ne rend plus le journal incertain
  pour une entrée. ``SENDING`` n'est jamais levé. Tout autre refus, leur ordre et les verrous restent identiques
  (``tests/unit/test_stop_move_releases_migration.py``).

La commande reste ``UNKNOWN`` au journal. Une sortie ne lit rien de tout cela.

- ``tia.position_tickets`` : les tickets qu'une position a portés, quand ils diffèrent de son identifiant. L'émetteur
  des sorties l'écrit dans la transaction de la commande signée, et y retrouve les fermetures signées sous un ancien
  ticket. Vide tant que le courtier ne change aucun ticket. En ajout seul ; la base écrit elle-même la provenance.

Descente refusée si une ligne existe dans l'une des deux tables ; sinon elle remet le corps précédent, à l'identique.

**À faire à l'arrivée** :

- le numéro ; ``FORMER``, si une autre migration a réécrit ``tia.move_command`` entre-temps ;
- ``stop_move_releases`` et ``position_tickets`` dans ``roles.ENVIRONMENT_EXEMPT``, car chacune a sa propre garde, avec
  les trois essais existants qui figent cette liste ;
- les essais de montée (à vide, puis avec un déplacement déjà ``UNKNOWN``), de descente à vide et de descente refusée.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

from alembic import op

from traderia.storage.db import roles as r

revision = "stop_move_releases"
down_revision = "a_donner_a_l_arrivee"
branch_labels = None
depends_on = None

FORMER = "0018_command_journal.py"  # dernière migration qui écrit ``tia.move_command`` ; à relire à l'arrivée
SEARCH_PATH = r.COMMAND_JOURNAL_FUNCTION_SEARCH_PATH
CALLERS = ("tia_exec",)
TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
_REPLACED = "CREATE OR REPLACE FUNCTION tia.move_command("


def _once(body: str, found: str, given: str) -> str:
    """Remplace un passage présent **une seule fois** : un corps qui a changé arrête la migration."""
    if body.count(found) != 1:
        raise RuntimeError("corps de tia.move_command inattendu")
    return body.replace(found, given)


def _former_move() -> str:
    path = Path(__file__).resolve().parents[1] / "versions" / FORMER
    spec = importlib.util.spec_from_file_location("migration_precedente", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"migration précédente illisible : {FORMER}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    body = str(module.MOVE).replace("CREATE FUNCTION tia.move_command(", _REPLACED)
    return _once(body, _REPLACED, _REPLACED)


def _refuse(refusal: str, message: str) -> str:
    return f"RAISE EXCEPTION '{message}' USING ERRCODE = '{r.STOP_MOVE_RELEASE_REFUSALS[refusal]}'"


def _texts(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


GUARD_NAME = "stop_move_releases_environment"
# Même règle que ``command_transitions_environment`` (0018) : la garde commune (0003) lit ``payload``, absent ici.
ENVIRONMENT_GUARD = f"""CREATE FUNCTION tia.{GUARD_NAME}() RETURNS trigger LANGUAGE plpgsql
    SET search_path = {SEARCH_PATH} AS $$
    DECLARE
        environment text := tia.environment_kind();
    BEGIN
        IF environment IS NULL
                OR (environment = 'OPERATIONAL' AND NEW.data_origin <> 'XM_DEMO')
                OR (environment = 'SIMULATION' AND NEW.data_origin <> 'SIMULATED') THEN
            RAISE EXCEPTION 'provenance % refusée dans tia.stop_move_releases (base %)', NEW.data_origin,
                coalesce(environment, 'sans type') USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""

POSITION_TICKETS_GUARD_NAME = "position_tickets_environment"
# La provenance vient de la base, jamais de l'appelant ; une base sans type refuse.
POSITION_TICKETS_GUARD = f"""CREATE FUNCTION tia.{POSITION_TICKETS_GUARD_NAME}() RETURNS trigger LANGUAGE plpgsql
    SET search_path = {SEARCH_PATH} AS $$
    BEGIN
        NEW.data_origin := CASE tia.environment_kind()
            WHEN 'SIMULATION' THEN 'SIMULATED' WHEN 'OPERATIONAL' THEN 'XM_DEMO' END;
        IF NEW.data_origin IS NULL THEN
            RAISE EXCEPTION 'provenance inconnue dans tia.position_tickets (base sans type)'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""
POSITION_TICKETS = """CREATE TABLE tia.position_tickets (
    account_ref text NOT NULL CHECK (length(account_ref) BETWEEN 1 AND 40),
    position_ticket bigint NOT NULL CHECK (position_ticket > 0),
    position_identifier bigint NOT NULL CHECK (position_identifier > 0),
    data_origin text NOT NULL CHECK (data_origin IN ('XM_DEMO', 'SIMULATED')),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (account_ref, position_ticket, position_identifier),
    CHECK (position_ticket <> position_identifier)
)"""
POSITION_TICKETS_INDEX = (
    "CREATE INDEX position_tickets_identifier ON tia.position_tickets (account_ref, position_identifier)"
)

GAP = f"make_interval(secs => {r.RELEASE_MIN_GAP_SECONDS})"

TABLE = f"""CREATE TABLE tia.stop_move_releases (
    command_id uuid PRIMARY KEY REFERENCES tia.management_commands (command_id),
    account_ref text NOT NULL CHECK (length(account_ref) BETWEEN 1 AND 40),
    position_ticket bigint NOT NULL CHECK (position_ticket > 0),
    first_reading_id uuid NOT NULL,
    first_started_at timestamptz NOT NULL,
    first_ended_at timestamptz NOT NULL,
    second_reading_id uuid NOT NULL,
    second_started_at timestamptz NOT NULL,
    second_ended_at timestamptz NOT NULL,
    session_epoch bigint NOT NULL CHECK (session_epoch > 0),
    process_id uuid NOT NULL,
    generation bigint NOT NULL CHECK (generation > 0),
    data_origin text NOT NULL CHECK (data_origin IN ('XM_DEMO', 'SIMULATED')),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (first_reading_id <> second_reading_id),
    CHECK (first_ended_at >= first_started_at AND second_ended_at >= second_started_at),
    CHECK (second_started_at - first_ended_at >= {GAP})
)"""
INDEX = "CREATE INDEX stop_move_releases_account ON tia.stop_move_releases (account_ref)"

# ``IS NOT TRUE`` : une valeur absente ne passe jamais pour une condition tenue.
RELEASE = f"""CREATE FUNCTION tia.release_stop_move(p_command_id uuid, p_position_ticket bigint,
    p_first_reading_id uuid, p_first_started_at timestamptz, p_first_ended_at timestamptz,
    p_second_reading_id uuid, p_second_started_at timestamptz, p_second_ended_at timestamptz,
    p_session_epoch bigint, p_process_id uuid, p_generation bigint)
    RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = {SEARCH_PATH} AS $$
    DECLARE
        wanted record;
        lease tia.connector_leases%ROWTYPE;
        head_seq integer;
        known tia.stop_move_releases%ROWTYPE;
        last record;
    BEGIN
        IF current_setting('transaction_isolation') <> 'read committed' THEN
            RAISE EXCEPTION 'tia.release_stop_move : READ COMMITTED exigé'
                USING ERRCODE = 'invalid_transaction_state';
        END IF;
        PERFORM set_config('synchronous_commit', 'on', true);

        SELECT c.account_ref, m.action, (m.payload::jsonb ->> 'position_ticket')::bigint AS position_ticket
            INTO wanted FROM (
                SELECT o.command_id, o.account_ref FROM tia.order_commands AS o
                UNION ALL
                SELECT g.command_id, g.account_ref FROM tia.management_commands AS g
            ) AS c LEFT JOIN tia.management_commands AS m ON m.command_id = c.command_id
            WHERE c.command_id = p_command_id;
        IF NOT FOUND THEN
            {_refuse("UNKNOWN_COMMAND", "commande absente de la base")};
        END IF;
        IF (wanted.action = 'MOVE_STOP') IS NOT TRUE THEN
            {_refuse("NOT_A_STOP_MOVE", "seul un déplacement de stop se lève")};
        END IF;
        IF (wanted.position_ticket = p_position_ticket) IS NOT TRUE THEN
            {_refuse("OTHER_POSITION", "position différente de celle du contenu signé")};
        END IF;

        SELECT * INTO lease FROM tia.connector_leases AS l WHERE l.account_ref = wanted.account_ref FOR SHARE;
        IF NOT FOUND OR lease.process_id IS DISTINCT FROM p_process_id
                OR lease.generation IS DISTINCT FROM p_generation THEN
            {_refuse("LEASE_NOT_HELD", "bail du compte non détenu par l''appelant")};
        END IF;
        IF lease.heartbeat_at <= clock_timestamp()
                - make_interval(secs => {r.COMMAND_JOURNAL_LEASE_STALE_SECONDS}) THEN
            {_refuse("LEASE_STALE", "battement du bail périmé")};
        END IF;

        -- Les levées d'une commande et ses changements d'état s'attendent sur sa tête, puis se voient.
        SELECT h.last_seq INTO head_seq FROM tia.command_journal_heads AS h
            WHERE h.command_id = p_command_id FOR UPDATE;

        SELECT * INTO known FROM tia.stop_move_releases AS s WHERE s.command_id = p_command_id;
        IF FOUND THEN
            IF (known.first_reading_id = p_first_reading_id AND known.first_started_at = p_first_started_at
                    AND known.first_ended_at = p_first_ended_at AND known.second_reading_id = p_second_reading_id
                    AND known.second_started_at = p_second_started_at AND known.second_ended_at = p_second_ended_at
                    AND known.session_epoch = p_session_epoch) IS TRUE THEN
                RETURN false;
            END IF;
            {_refuse("RELEASE_FIXED", "commande déjà levée avec d''autres lectures")};
        END IF;

        SELECT t.seq, t.after_status, t.noted_at INTO last FROM tia.command_transitions AS t
            WHERE t.command_id = p_command_id ORDER BY t.seq DESC LIMIT 1;
        IF (last.seq = head_seq AND last.after_status = 'UNKNOWN') IS NOT TRUE THEN
            {_refuse("NOT_UNKNOWN", "le dernier état de la commande n''est pas une issue inconnue")};
        END IF;

        IF (p_first_reading_id <> p_second_reading_id
                AND p_first_started_at > last.noted_at
                AND p_first_ended_at >= p_first_started_at
                AND p_second_started_at - p_first_ended_at >= {GAP}
                AND p_second_ended_at >= p_second_started_at) IS NOT TRUE THEN
            {_refuse("READINGS_REFUSED", "deux lectures distinctes, espacées et postérieures sont exigées")};
        END IF;
        IF (p_second_ended_at <= clock_timestamp()
                + make_interval(secs => {r.RELEASE_CLOCK_TOLERANCE_SECONDS})) IS NOT TRUE THEN
            {_refuse("READING_IN_THE_FUTURE", "lecture datée après l''heure de la base")};
        END IF;

        INSERT INTO tia.stop_move_releases (command_id, account_ref, position_ticket, first_reading_id,
                first_started_at, first_ended_at, second_reading_id, second_started_at, second_ended_at,
                session_epoch, process_id, generation, data_origin)
            VALUES (p_command_id, wanted.account_ref, p_position_ticket, p_first_reading_id, p_first_started_at,
                p_first_ended_at, p_second_reading_id, p_second_started_at, p_second_ended_at, p_session_epoch,
                p_process_id, p_generation,
                CASE tia.environment_kind() WHEN 'SIMULATION' THEN 'SIMULATED' WHEN 'OPERATIONAL' THEN 'XM_DEMO' END);
        RETURN true;
    END $$"""  # noqa: S608 - constantes de roles

BLOCKING = "(t.command_id IS NULL OR t.after_status IN ('SENDING', 'UNKNOWN'))"
BLOCKING_UNLESS_RELEASED = """(t.command_id IS NULL OR t.after_status = 'SENDING'
                        OR (t.after_status = 'UNKNOWN' AND NOT EXISTS (
                            SELECT 1 FROM tia.stop_move_releases AS s WHERE s.command_id = h.command_id)))"""

FORMER_MOVE = _former_move()
MOVE = _once(FORMER_MOVE, BLOCKING, BLOCKING_UNLESS_RELEASED)

REFUSE_DOWNGRADE = """DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM tia.stop_move_releases) THEN
            RAISE EXCEPTION 'descente refusée : des levées de déplacement de stop sont écrites'
                USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
        IF EXISTS (SELECT 1 FROM tia.position_tickets) THEN
            RAISE EXCEPTION 'descente refusée : des tickets de position sont écrits'
                USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
    END $$"""


def _rights_guard() -> str:
    """Annule la montée si un rôle a un droit effectif hors de la liste, ou si un lecteur prévu ne lit pas."""
    return f"""DO $$ DECLARE deviations text; BEGIN
    WITH others AS (
        SELECT oid, rolname::text AS name FROM pg_roles
        WHERE NOT rolsuper AND rolname <> '{r.OWNER_ROLE}' AND rolname NOT LIKE 'pg\\_%'
    ), found AS (
        SELECT format('%s %s', o.name, p.priv) AS d
        FROM others AS o CROSS JOIN unnest(ARRAY[{_texts(TABLE_PRIVILEGES)}]) AS p(priv)
        WHERE has_table_privilege(o.oid, 'tia.stop_move_releases', p.priv)
            <> (p.priv = 'SELECT' AND o.name IN ({_texts(r.STOP_MOVE_RELEASE_READERS)}))
        UNION ALL
        SELECT format('%s position_tickets %s', o.name, p.priv)
        FROM others AS o CROSS JOIN unnest(ARRAY[{_texts(TABLE_PRIVILEGES)}]) AS p(priv)
        WHERE has_table_privilege(o.oid, 'tia.position_tickets', p.priv)
            <> (p.priv = 'SELECT' AND o.name IN ({_texts(r.POSITION_TICKETS_READERS)}))
        UNION ALL
        SELECT format('%s position_tickets %s (%s)', o.name, p.priv, c.attname)
        FROM others AS o CROSS JOIN unnest(ARRAY['INSERT', 'UPDATE', 'REFERENCES']) AS p(priv)
        CROSS JOIN pg_attribute AS c
        WHERE c.attrelid = 'tia.position_tickets'::regclass AND c.attnum > 0 AND NOT c.attisdropped
            AND has_column_privilege(o.oid, c.attrelid, c.attnum, p.priv) IS DISTINCT FROM
                (p.priv = 'INSERT' AND o.name = '{r.POSITION_TICKETS_WRITER}'
                    AND c.attname IN ({_texts(r.POSITION_TICKETS_WRITTEN)}))
        UNION ALL
        SELECT format('%s EXECUTE', o.name) FROM others AS o
        WHERE has_function_privilege(o.oid, 'tia.{r.STOP_MOVE_RELEASE_FUNCTION}', 'EXECUTE')
            <> (o.name IN ({_texts(CALLERS)}))
    )
    SELECT string_agg(d, ', ' ORDER BY d) INTO deviations FROM found;
    IF deviations IS NOT NULL THEN
        RAISE EXCEPTION 'droits différents de la liste : %', deviations
            USING ERRCODE = 'insufficient_privilege';
    END IF;
END $$"""  # noqa: S608 - constantes de roles


def _create_position_tickets() -> None:
    op.execute(POSITION_TICKETS)
    op.execute(POSITION_TICKETS_INDEX)
    op.execute(POSITION_TICKETS_GUARD)
    op.execute(f"REVOKE ALL ON FUNCTION tia.{POSITION_TICKETS_GUARD_NAME}() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER position_tickets_environment BEFORE INSERT ON tia.position_tickets "
        f"FOR EACH ROW EXECUTE FUNCTION tia.{POSITION_TICKETS_GUARD_NAME}()"
    )
    op.execute(
        "CREATE TRIGGER position_tickets_append_only BEFORE UPDATE OR DELETE ON tia.position_tickets "
        "FOR EACH ROW EXECUTE FUNCTION tia.forbid_change()"
    )
    op.execute(
        "CREATE TRIGGER position_tickets_no_truncate BEFORE TRUNCATE ON tia.position_tickets "
        "FOR EACH STATEMENT EXECUTE FUNCTION tia.forbid_change()"
    )
    op.execute("REVOKE ALL ON tia.position_tickets FROM PUBLIC")
    op.execute(f"GRANT SELECT ON tia.position_tickets TO {', '.join(r.POSITION_TICKETS_READERS)}")
    columns = ", ".join(r.POSITION_TICKETS_WRITTEN)  # ni la provenance, ni l'heure : la base les écrit
    op.execute(f"GRANT INSERT ({columns}) ON tia.position_tickets TO {r.POSITION_TICKETS_WRITER}")


def upgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute(TABLE)
    op.execute(INDEX)
    op.execute(ENVIRONMENT_GUARD)
    op.execute(f"REVOKE ALL ON FUNCTION tia.{GUARD_NAME}() FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER stop_move_releases_environment BEFORE INSERT ON tia.stop_move_releases "
        f"FOR EACH ROW EXECUTE FUNCTION tia.{GUARD_NAME}()"
    )
    op.execute(
        "CREATE TRIGGER stop_move_releases_append_only BEFORE UPDATE OR DELETE ON tia.stop_move_releases "
        "FOR EACH ROW EXECUTE FUNCTION tia.forbid_change()"
    )
    op.execute(
        "CREATE TRIGGER stop_move_releases_no_truncate BEFORE TRUNCATE ON tia.stop_move_releases "
        "FOR EACH STATEMENT EXECUTE FUNCTION tia.forbid_change()"
    )
    op.execute(RELEASE)
    op.execute(MOVE)
    op.execute(f"REVOKE ALL ON FUNCTION tia.{r.STOP_MOVE_RELEASE_FUNCTION} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION tia.{r.STOP_MOVE_RELEASE_FUNCTION} TO {', '.join(CALLERS)}")
    op.execute("REVOKE ALL ON tia.stop_move_releases FROM PUBLIC")
    op.execute(f"GRANT SELECT ON tia.stop_move_releases TO {', '.join(r.STOP_MOVE_RELEASE_READERS)}")
    _create_position_tickets()
    op.execute(_rights_guard())
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute("LOCK TABLE tia.stop_move_releases, tia.position_tickets IN SHARE MODE")
    op.execute(REFUSE_DOWNGRADE)
    op.execute(FORMER_MOVE)
    op.execute(f"DROP FUNCTION tia.{r.STOP_MOVE_RELEASE_FUNCTION}")
    op.execute("DROP TABLE tia.stop_move_releases")
    op.execute(f"DROP FUNCTION tia.{GUARD_NAME}()")
    op.execute("DROP TABLE tia.position_tickets")
    op.execute(f"DROP FUNCTION tia.{POSITION_TICKETS_GUARD_NAME}()")
    op.execute("RESET ROLE")
