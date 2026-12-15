"""Journal durable des lectures du courtier (chantier 1 ; blocage durable v2.1, ligne D6 de la V19 ; V20-r1).

Numéro **provisoire** : rang 3 du registre des réservations, le numéro définitif est la tête de ``main`` + 1 au moment
de l'atterrissage (docs/chantiers/COORDINATION.md § 4). Cette migration porte en base ce que
``traderia.control.durable.readings`` prouve en mémoire :

- ``tia.durable_reading_accounts`` : par compte, prochain numéro, dernier numéro traité, contrôle titulaire, état du
  registre (``jsonb``) et son instant. Modifiée par les fonctions seules ;
- ``tia.durable_readings`` : une lecture par numéro, **sans trou** : ``publish_durable_reading`` donne le numéro sous
  le verrou de la ligne du compte, dans la même transaction que l'insertion (aucune séquence, qui pourrait en perdre).
  Ajout seul ; seule la purge retire, sous son réglage local et sous le rôle propriétaire ;
- ``tia.durable_reading_keep`` : lectures qui portent une preuve (bords d'un trou, verrou), jamais purgées. Ajout seul
  pour tous (``tia.forbid_change``) ;
- ``tia.durable_blocks`` : ``EVIDENCE_MISSING`` et ``LOSS_LOCK``. Ajout seul pour tous, propriétaire compris. **Aucune
  fonction ne lève un blocage** : la levée d'un ``EVIDENCE_MISSING`` est un texte séparé, non accordé (D6).

Droits : aucun service n'a ``INSERT``, ``UPDATE``, ``DELETE`` ni ``TRUNCATE`` sur ces tables. Le connecteur
(``tia_exec``) ne peut que publier : ni marquer une lecture traitée, ni faire le ménage, ni lire le journal. Le
contrôle (``tia_control``) réclame un compte (un seul contrôle par compte) et écrit son traitement **tout ou rien** :
numéro traité, état, blocages et lectures gardées, dans une seule fonction ; une lecture déjà traitée ou absente est
refusée « hors d'ordre ». Les opérations (``tia_ops``) font le ménage : lectures traitées et non gardées, sauf la
dernière traitée, lecture précédente du prochain jugement après un redémarrage.

Journal plein : si la plus ancienne lecture non traitée a plus de 24 h à l'heure de la nouvelle lecture, la
publication est refusée ; rien n'est effacé. Provenance : même règle que la garde d'environnement de la 0003, et
``XM_DEMO`` ou ``SIMULATED`` seulement (le réel reste verrouillé). Identité du compte : jamais en clair ; une
empreinte SHA-256 de l'identité de session lue, et un corps qui porte ``login``, ``server``, ``expected_login`` ou
``expected_server`` à quelque profondeur que ce soit est refusé.

Fonctions : ``SECURITY DEFINER``, propriétaire ``tia_owner``, ``search_path`` figé ``pg_catalog, tia, pg_temp``,
``EXECUTE`` retiré à ``PUBLIC`` et accordé rôle par rôle (``roles.READINGS_FUNCTION_GRANTS``).

Revision ID: 0013 (provisoire, rang 3)
Revises: 0012
"""

from __future__ import annotations

from alembic import op

from traderia.storage.db import roles as r

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

ACCOUNT_CHECK = "length(account_ref) BETWEEN 1 AND 40"
SHA256 = r"^[0-9a-f]{64}$"
IDENTITY_FREE = " AND ".join(f"NOT jsonb_path_exists(body, 'lax $.**.{key}')" for key in r.READINGS_IDENTITY_KEYS)

TABLES = (
    f"""CREATE TABLE tia.durable_reading_accounts (
    account_ref text PRIMARY KEY CHECK ({ACCOUNT_CHECK}),
    next_seq bigint NOT NULL DEFAULT 1 CHECK (next_seq >= 1),
    processed_seq bigint NOT NULL DEFAULT 0 CHECK (processed_seq >= 0 AND processed_seq < next_seq),
    controller_id uuid,
    controller_since timestamptz,
    state jsonb,
    processed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
)""",
    f"""CREATE TABLE tia.durable_readings (
    account_ref text NOT NULL REFERENCES tia.durable_reading_accounts (account_ref),
    reading_seq bigint NOT NULL CHECK (reading_seq >= 1),
    identity_sha256 text NOT NULL CHECK (identity_sha256 ~ '{SHA256}'),
    data_origin text NOT NULL CHECK (data_origin IN ('XM_DEMO', 'SIMULATED')),
    pass_started_at timestamptz NOT NULL,
    pass_ended_at timestamptz NOT NULL CHECK (pass_ended_at >= pass_started_at),
    open_positions integer NOT NULL CHECK (open_positions >= 0),
    resting_orders integer NOT NULL CHECK (resting_orders >= 0),
    deals_count integer NOT NULL CHECK (deals_count >= 0),
    body jsonb NOT NULL CHECK ({IDENTITY_FREE}),
    published_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (account_ref, reading_seq)
)""",
    """CREATE TABLE tia.durable_reading_keep (
    account_ref text NOT NULL,
    reading_seq bigint NOT NULL,
    kept_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (account_ref, reading_seq),
    FOREIGN KEY (account_ref, reading_seq) REFERENCES tia.durable_readings (account_ref, reading_seq)
)""",
    """CREATE TABLE tia.durable_blocks (
    block_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_ref text NOT NULL REFERENCES tia.durable_reading_accounts (account_ref),
    kind text NOT NULL CHECK (kind IN ('EVIDENCE_MISSING', 'LOSS_LOCK')),
    first_seq bigint NOT NULL CHECK (first_seq >= 1),
    last_seq bigint NOT NULL CHECK (last_seq >= first_seq),
    posed_at timestamptz NOT NULL,
    reason text NOT NULL CHECK (length(reason) BETWEEN 1 AND 200),
    committed_seq bigint NOT NULL CHECK (committed_seq >= 1),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
)""",
    "CREATE INDEX durable_blocks_account ON tia.durable_blocks (account_ref, block_id)",
)

# Lectures : ajout seul ; seule la purge retire (réglage local à sa transaction, sous le rôle propriétaire).
READINGS_GUARD = """CREATE FUNCTION tia.durable_readings_append_only() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, tia, pg_temp AS $$
    BEGIN
        IF TG_OP = 'DELETE' AND current_setting('tia.readings_purge', true) = 'on'
                AND current_user = '{OWNER_ROLE}' THEN
            RETURN OLD;
        END IF;
        RAISE EXCEPTION 'tia.durable_readings : ajout seul (% refusé)', TG_OP
            USING ERRCODE = 'insufficient_privilege';
    END $$""".replace("{OWNER_ROLE}", r.OWNER_ROLE)

# Provenance : même règle que la garde de la 0003, sur la colonne de la table (qui n'a pas de ``payload``).
ENVIRONMENT_GUARD = """CREATE FUNCTION tia.durable_readings_environment() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, tia, pg_temp AS $$
    DECLARE
        environment text := tia.environment_kind();
    BEGIN
        IF environment IS NULL
                OR (environment = 'OPERATIONAL' AND NEW.data_origin <> 'XM_DEMO')
                OR (environment = 'SIMULATION' AND NEW.data_origin <> 'SIMULATED') THEN
            RAISE EXCEPTION 'provenance % refusée dans tia.durable_readings (base %)', NEW.data_origin,
                coalesce(environment, 'sans type') USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""

PUBLISH = """CREATE FUNCTION tia.publish_durable_reading(p_account_ref text, p_identity_sha256 text,
    p_data_origin text, p_pass_started_at timestamptz, p_pass_ended_at timestamptz, p_open_positions integer,
    p_resting_orders integer, p_deals_count integer, p_body jsonb)
    RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, tia, pg_temp AS $$
    DECLARE
        account tia.durable_reading_accounts%ROWTYPE;
        oldest timestamptz;
    BEGIN
        INSERT INTO tia.durable_reading_accounts (account_ref) VALUES (p_account_ref) ON CONFLICT DO NOTHING;
        SELECT * INTO account FROM tia.durable_reading_accounts WHERE account_ref = p_account_ref FOR UPDATE;
        SELECT min(pass_ended_at) INTO oldest FROM tia.durable_readings
            WHERE account_ref = p_account_ref AND reading_seq > account.processed_seq;
        IF oldest IS NOT NULL AND p_pass_started_at - oldest > make_interval(hours => {HOURS}) THEN
            RAISE EXCEPTION 'journal plein : plus de {HOURS} h de lectures non traitées pour %', p_account_ref
                USING ERRCODE = 'program_limit_exceeded';
        END IF;
        INSERT INTO tia.durable_readings (account_ref, reading_seq, identity_sha256, data_origin, pass_started_at,
            pass_ended_at, open_positions, resting_orders, deals_count, body)
        VALUES (p_account_ref, account.next_seq, p_identity_sha256, p_data_origin, p_pass_started_at,
            p_pass_ended_at, p_open_positions, p_resting_orders, p_deals_count, p_body);
        UPDATE tia.durable_reading_accounts SET next_seq = account.next_seq + 1 WHERE account_ref = p_account_ref;
        RETURN account.next_seq;
    END $$""".replace("{HOURS}", str(r.READINGS_MAX_UNPROCESSED_HOURS))

CLAIM = """CREATE FUNCTION tia.claim_durable_controller(p_account_ref text, p_controller_id uuid)
    RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, tia, pg_temp AS $$
    DECLARE
        account tia.durable_reading_accounts%ROWTYPE;
    BEGIN
        INSERT INTO tia.durable_reading_accounts (account_ref) VALUES (p_account_ref) ON CONFLICT DO NOTHING;
        SELECT * INTO account FROM tia.durable_reading_accounts WHERE account_ref = p_account_ref FOR UPDATE;
        IF account.controller_id IS NOT NULL AND account.controller_id <> p_controller_id THEN
            RETURN false;
        END IF;
        IF account.controller_id IS NULL THEN
            UPDATE tia.durable_reading_accounts SET controller_id = p_controller_id,
                controller_since = clock_timestamp() WHERE account_ref = p_account_ref;
        END IF;
        RETURN true;
    END $$"""

COMMIT = """CREATE FUNCTION tia.commit_durable_reading(p_account_ref text, p_controller_id uuid, p_reading_seq bigint,
    p_state jsonb, p_blocks jsonb, p_keep bigint[])
    RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, tia, pg_temp AS $$
    DECLARE
        account tia.durable_reading_accounts%ROWTYPE;
    BEGIN
        SELECT * INTO account FROM tia.durable_reading_accounts WHERE account_ref = p_account_ref FOR UPDATE;
        IF NOT FOUND OR account.controller_id IS DISTINCT FROM p_controller_id THEN
            RAISE EXCEPTION 'le contrôle n''est pas titulaire du compte %', p_account_ref
                USING ERRCODE = 'lock_not_available';
        END IF;
        IF p_reading_seq <= account.processed_seq OR NOT EXISTS (
                SELECT 1 FROM tia.durable_readings WHERE account_ref = p_account_ref AND reading_seq = p_reading_seq)
        THEN
            RAISE EXCEPTION 'lecture % hors d''ordre : % déjà traitée', p_reading_seq, account.processed_seq
                USING ERRCODE = 'check_violation';
        END IF;
        IF jsonb_typeof(p_blocks) <> 'array' THEN
            RAISE EXCEPTION 'blocages illisibles' USING ERRCODE = 'check_violation';
        END IF;
        INSERT INTO tia.durable_blocks (account_ref, kind, first_seq, last_seq, posed_at, reason, committed_seq)
            SELECT p_account_ref, block ->> 'kind', (block ->> 'first_seq')::bigint, (block ->> 'last_seq')::bigint,
                (block ->> 'posed_at')::timestamptz, block ->> 'reason', p_reading_seq
            FROM jsonb_array_elements(p_blocks) AS block;
        INSERT INTO tia.durable_reading_keep (account_ref, reading_seq)
            SELECT p_account_ref, kept FROM unnest(coalesce(p_keep, ARRAY[]::bigint[])) AS kept
            ON CONFLICT DO NOTHING;
        UPDATE tia.durable_reading_accounts
            SET processed_seq = p_reading_seq, state = p_state, processed_at = clock_timestamp()
            WHERE account_ref = p_account_ref;
    END $$"""

PURGE = """CREATE FUNCTION tia.purge_durable_readings(p_account_ref text)
    RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, tia, pg_temp AS $$
    DECLARE
        account tia.durable_reading_accounts%ROWTYPE;
        removed integer;
    BEGIN
        SELECT * INTO account FROM tia.durable_reading_accounts WHERE account_ref = p_account_ref FOR UPDATE;
        IF NOT FOUND THEN
            RETURN 0;
        END IF;
        PERFORM set_config('tia.readings_purge', 'on', true);
        DELETE FROM tia.durable_readings AS reading
            WHERE reading.account_ref = p_account_ref AND reading.reading_seq < account.processed_seq
                AND NOT EXISTS (SELECT 1 FROM tia.durable_reading_keep AS kept
                    WHERE kept.account_ref = reading.account_ref AND kept.reading_seq = reading.reading_seq);
        GET DIAGNOSTICS removed = ROW_COUNT;
        PERFORM set_config('tia.readings_purge', 'off', true);
        RETURN removed;
    END $$"""


def upgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for statement in TABLES:
        op.execute(statement)
    op.execute(READINGS_GUARD)
    op.execute(
        "CREATE TRIGGER durable_readings_append_only BEFORE UPDATE OR DELETE ON tia.durable_readings "
        "FOR EACH ROW EXECUTE FUNCTION tia.durable_readings_append_only()"
    )
    op.execute(
        "CREATE TRIGGER durable_readings_no_truncate BEFORE TRUNCATE ON tia.durable_readings "
        "FOR EACH STATEMENT EXECUTE FUNCTION tia.durable_readings_append_only()"
    )
    op.execute(ENVIRONMENT_GUARD)
    op.execute(
        "CREATE TRIGGER durable_readings_environment BEFORE INSERT ON tia.durable_readings "
        "FOR EACH ROW EXECUTE FUNCTION tia.durable_readings_environment()"
    )
    for table in ("durable_reading_keep", "durable_blocks"):
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON tia.{table} "
            "FOR EACH ROW EXECUTE FUNCTION tia.forbid_change()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON tia.{table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION tia.forbid_change()"
        )
    op.execute(
        "CREATE TRIGGER durable_reading_accounts_no_delete BEFORE DELETE ON tia.durable_reading_accounts "
        "FOR EACH ROW EXECUTE FUNCTION tia.forbid_change()"
    )
    op.execute(
        "CREATE TRIGGER durable_reading_accounts_no_truncate BEFORE TRUNCATE ON tia.durable_reading_accounts "
        "FOR EACH STATEMENT EXECUTE FUNCTION tia.forbid_change()"
    )
    for statement in (PUBLISH, CLAIM, COMMIT, PURGE):
        op.execute(statement)
    for signature, grantees in r.READINGS_FUNCTION_GRANTS.items():
        op.execute(f"REVOKE EXECUTE ON FUNCTION tia.{signature} FROM PUBLIC")
        for role in grantees:
            op.execute(f"GRANT EXECUTE ON FUNCTION tia.{signature} TO {role}")
    for table, privileges in r.READINGS_TABLE_GRANTS.items():
        for privilege, grantees in privileges.items():
            op.execute(f"GRANT {privilege} ON tia.{table} TO {', '.join(grantees)}")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for signature in r.READINGS_FUNCTION_GRANTS:
        op.execute(f"DROP FUNCTION tia.{signature}")
    for table in ("durable_blocks", "durable_reading_keep", "durable_readings", "durable_reading_accounts"):
        op.execute(f"DROP TABLE tia.{table}")
    op.execute("DROP FUNCTION tia.durable_readings_append_only()")
    op.execute("DROP FUNCTION tia.durable_readings_environment()")
    op.execute("RESET ROLE")
