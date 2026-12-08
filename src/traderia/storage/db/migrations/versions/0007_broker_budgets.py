"""Budgets de requêtes du courtier partagés et bail du connecteur (chantier 1 ; proposition et décisions de la
coordination du 2026-12-07 : ``docs/reports/2026-12-07-chantier-1-proposition-0004.md``).

- ``tia.broker_budget_reservations`` : une ligne par clé et par appel autorisé, en ajout seul ; heure de la BASE
  (``clock_timestamp``), seule référence commune : une horloge de poste reculée ne rend aucun budget.
- ``tia.broker_budget_ceilings`` : plafonds par clé (ou par famille de clés, dernier segment ``*``), écrits par
  ``tia_ops`` depuis ``config/compliance.yaml`` au déploiement, par la seule fonction ``SECURITY DEFINER``
  ``set_broker_budget_ceiling`` (aucun droit ``INSERT`` ni ``UPDATE`` direct : la table n'est pas une table mutable
  des services, ``roles.MUTABLE``). Chaque changement laisse une ligne dans ``tia.broker_budget_ceiling_history``
  (ajout seul pour tous, aucune exception) : clé, ancien et nouveau plafond et fenêtre, ``session_user``, heure de la
  base et empreinte ``config_sha256`` de ``config/compliance.yaml``. L'appelant ne passe que des clés : un connecteur
  bogué ne peut pas relever un plafond. Une clé sans plafond est refusée (échec fermé).
- ``tia.connector_leases`` : un processus de connecteur par terminal (et par compte), avec un jeton de génération
  (fencing) incrémenté à chaque reprise. ``reserve_broker_budget`` refuse toute réservation dont le couple
  (processus, génération) n'est pas celui du bail courant ou dont le battement n'est pas frais : un processus figé puis
  réveillé après une reprise ne réserve plus rien, donc n'appelle plus le terminal.
- Purge : seule exception à l'ajout seul, par une fonction ``SECURITY DEFINER`` réservée à ``tia_ops``, qui ne retire
  que les lignes plus vieilles que la rétention (14 jours calendaires par défaut côté appelant, jamais moins de 24 h).
  Aucun ``DELETE`` direct, pour aucun rôle de service : ils n'ont pas le droit ``DELETE``, et le déclencheur
  n'admet une suppression que sous le réglage local de la purge ET sous le rôle propriétaire (celui de la fonction
  ``SECURITY DEFINER``). Risque résiduel, assumé : le propriétaire ``tia_owner`` (sans connexion, niveau
  administrateur) pourrait poser ce réglage et supprimer directement ; seul un administrateur peut endosser ce rôle.
- Entrées bornées : au plus 16 clés par réservation (verrous pris bornés), longueurs des références bornées
  comme dans le bail. Fonctions : ``search_path`` figé ``pg_catalog, tia, pg_temp``, toute relation qualifiée,
  ``EXECUTE`` retiré à ``PUBLIC`` et accordé rôle par rôle (``roles.BUDGET_FUNCTION_ROLES``).
- Verrous consultatifs : espace de noms ``broker:`` (``roles.ADVISORY_NAMESPACES``), distinct de ceux des autres
  chantiers.

Aucune réserve locale pour les commandes qui réduisent le risque : « budget indisponible = aucun appel » (décision du
propriétaire, mode dégradé étudié aux jalons 1.6 et 1.7).

Revision ID: 0007
Revises: 0006 (numéro définitif : ordre d'arrivée sur main, docs/chantiers/COORDINATION.md § 4)
"""

from __future__ import annotations

from alembic import op

from traderia.storage.db import roles as r

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

KEY_PATTERN = r"^(system|vps|terminal|account|symbol|session):[A-Za-z0-9:._*-]{1,120}$"
LEASE_STALE_SECONDS = 30
MIN_RETENTION_SECONDS = 86_400
MAX_KEYS = 16
SHA256_PATTERN = r"^[0-9a-f]{64}$"

TABLES = (
    f"""CREATE TABLE tia.broker_budget_ceilings (
    budget_key text PRIMARY KEY CHECK (budget_key ~ '{KEY_PATTERN}'),
    ceiling integer NOT NULL CHECK (ceiling > 0),
    window_seconds integer NOT NULL CHECK (window_seconds BETWEEN 1 AND 3600),
    config_sha256 text NOT NULL CHECK (config_sha256 ~ '{SHA256_PATTERN}'),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
)""",
    f"""CREATE TABLE tia.broker_budget_ceiling_history (
    history_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    budget_key text NOT NULL CHECK (budget_key ~ '{KEY_PATTERN}'),
    old_ceiling integer,
    old_window_seconds integer,
    new_ceiling integer NOT NULL,
    new_window_seconds integer NOT NULL,
    config_sha256 text NOT NULL CHECK (config_sha256 ~ '{SHA256_PATTERN}'),
    set_by text NOT NULL,
    set_at timestamptz NOT NULL DEFAULT clock_timestamp()
)""",
    """CREATE TABLE tia.connector_leases (
    terminal_ref text PRIMARY KEY CHECK (length(terminal_ref) BETWEEN 1 AND 64),
    account_ref text NOT NULL UNIQUE CHECK (length(account_ref) BETWEEN 1 AND 40),
    process_id uuid NOT NULL,
    generation bigint NOT NULL CHECK (generation > 0),
    acquired_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    heartbeat_at timestamptz NOT NULL DEFAULT clock_timestamp()
)""",
    f"""CREATE TABLE tia.broker_budget_reservations (
    reservation_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    budget_key text NOT NULL CHECK (budget_key ~ '{KEY_PATTERN}' AND position('*' IN budget_key) = 0),
    vps_ref text NOT NULL CHECK (length(vps_ref) BETWEEN 1 AND 64),
    terminal_ref text NOT NULL CHECK (length(terminal_ref) BETWEEN 1 AND 64),
    account_ref text NOT NULL CHECK (length(account_ref) BETWEEN 1 AND 40),
    process_id uuid NOT NULL,
    generation bigint NOT NULL,
    reserved_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    connector_wall_at timestamptz NOT NULL
)""",
    "CREATE INDEX broker_budget_reservations_window ON tia.broker_budget_reservations (budget_key, reserved_at)",
    "CREATE INDEX broker_budget_reservations_age ON tia.broker_budget_reservations (reserved_at)",
)

# Ajout seul : modification et suppression refusées, sauf la purge (réglage local à sa transaction).
APPEND_ONLY_GUARD = """CREATE FUNCTION tia.broker_budget_reservations_append_only() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, tia, pg_temp AS $$
    BEGIN
        IF TG_OP = 'DELETE' AND current_setting('tia.budget_purge', true) = 'on'
                AND current_user = '{OWNER_ROLE}' THEN
            RETURN OLD;
        END IF;
        RAISE EXCEPTION 'tia.broker_budget_reservations : ajout seul (% refusé)', TG_OP
            USING ERRCODE = 'insufficient_privilege';
    END $$""".replace("{OWNER_ROLE}", r.OWNER_ROLE)

HISTORY_GUARD = """CREATE FUNCTION tia.broker_budget_ceiling_history_append_only() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, tia, pg_temp AS $$
    BEGIN
        RAISE EXCEPTION 'tia.broker_budget_ceiling_history : ajout seul (% refusé)', TG_OP
            USING ERRCODE = 'insufficient_privilege';
    END $$"""

ACQUIRE = """CREATE FUNCTION tia.acquire_connector_lease(p_terminal_ref text, p_account_ref text, p_process_id uuid)
    RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, tia, pg_temp AS $$
    DECLARE
        lease tia.connector_leases%ROWTYPE;
        now_ts timestamptz := clock_timestamp();
    BEGIN
        SELECT * INTO lease FROM tia.connector_leases WHERE terminal_ref = p_terminal_ref FOR UPDATE;
        IF NOT FOUND THEN
            INSERT INTO tia.connector_leases (terminal_ref, account_ref, process_id, generation, acquired_at,
                heartbeat_at) VALUES (p_terminal_ref, p_account_ref, p_process_id, 1, now_ts, now_ts);
            RETURN 1;
        END IF;
        IF lease.account_ref <> p_account_ref THEN
            RAISE EXCEPTION 'terminal % lié à un autre compte', p_terminal_ref USING ERRCODE = 'check_violation';
        END IF;
        IF lease.process_id = p_process_id THEN
            UPDATE tia.connector_leases SET heartbeat_at = now_ts WHERE terminal_ref = p_terminal_ref;
            RETURN lease.generation;
        END IF;
        IF lease.heartbeat_at > now_ts - make_interval(secs => {LEASE_STALE_SECONDS}) THEN
            RAISE EXCEPTION 'bail du terminal % tenu par un autre processus', p_terminal_ref
                USING ERRCODE = 'lock_not_available';
        END IF;
        UPDATE tia.connector_leases
            SET process_id = p_process_id, generation = lease.generation + 1, acquired_at = now_ts,
                heartbeat_at = now_ts
            WHERE terminal_ref = p_terminal_ref;
        RETURN lease.generation + 1;
    END $$""".replace("{LEASE_STALE_SECONDS}", str(LEASE_STALE_SECONDS)).replace(
    "{MIN_RETENTION_SECONDS}", str(MIN_RETENTION_SECONDS)
)

HEARTBEAT = """CREATE FUNCTION tia.heartbeat_connector_lease(p_terminal_ref text, p_process_id uuid,
    p_generation bigint) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, tia, pg_temp AS $$
    BEGIN
        UPDATE tia.connector_leases SET heartbeat_at = clock_timestamp()
            WHERE terminal_ref = p_terminal_ref AND process_id = p_process_id AND generation = p_generation;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'bail du terminal % perdu', p_terminal_ref USING ERRCODE = 'lock_not_available';
        END IF;
    END $$"""

RELEASE = """CREATE FUNCTION tia.release_connector_lease(p_terminal_ref text, p_process_id uuid, p_generation bigint)
    RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, tia, pg_temp AS $$
    BEGIN
        UPDATE tia.connector_leases SET heartbeat_at = '-infinity'
            WHERE terminal_ref = p_terminal_ref AND process_id = p_process_id AND generation = p_generation;
    END $$"""

RESERVE = """CREATE FUNCTION tia.reserve_broker_budget(p_keys text[], p_vps_ref text, p_terminal_ref text,
    p_account_ref text, p_process_id uuid, p_generation bigint, p_connector_wall_at timestamptz)
    RETURNS double precision LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, tia, pg_temp AS $$
    DECLARE
        lease tia.connector_leases%ROWTYPE;
        now_ts timestamptz := clock_timestamp();
        k text;
        limits tia.broker_budget_ceilings%ROWTYPE;
        used bigint;
        expiring timestamptz;
        wait double precision := 0;
    BEGIN
        IF p_keys IS NULL OR cardinality(p_keys) = 0 THEN
            RAISE EXCEPTION 'aucune clé de budget' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        IF cardinality(p_keys) > {MAX_KEYS} THEN
            RAISE EXCEPTION 'trop de clés de budget (au plus {MAX_KEYS})' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        SELECT * INTO lease FROM tia.connector_leases WHERE terminal_ref = p_terminal_ref FOR SHARE;
        IF NOT FOUND OR lease.process_id <> p_process_id OR lease.generation <> p_generation
                OR lease.account_ref <> p_account_ref THEN
            RAISE EXCEPTION 'réservation refusée : bail du terminal % non détenu', p_terminal_ref
                USING ERRCODE = 'lock_not_available';
        END IF;
        IF lease.heartbeat_at <= now_ts - make_interval(secs => {LEASE_STALE_SECONDS}) THEN
            RAISE EXCEPTION 'réservation refusée : battement du bail périmé' USING ERRCODE = 'lock_not_available';
        END IF;
        FOR k IN SELECT DISTINCT unnest(p_keys) ORDER BY 1 LOOP  -- ordre trié : aucun interblocage
            PERFORM pg_advisory_xact_lock(hashtextextended('broker:' || k, 0));
        END LOOP;
        FOR k IN SELECT DISTINCT unnest(p_keys) ORDER BY 1 LOOP
            SELECT * INTO limits FROM tia.broker_budget_ceilings
                WHERE budget_key IN (k, regexp_replace(k, ':[^:]+$', ':*'))
                ORDER BY (budget_key = k) DESC LIMIT 1;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'aucun plafond pour la clé %', k USING ERRCODE = 'check_violation';
            END IF;
            SELECT count(*) INTO used FROM tia.broker_budget_reservations
                WHERE budget_key = k AND reserved_at > now_ts - make_interval(secs => limits.window_seconds);
            IF used >= limits.ceiling THEN
                SELECT reserved_at INTO expiring FROM tia.broker_budget_reservations
                    WHERE budget_key = k AND reserved_at > now_ts - make_interval(secs => limits.window_seconds)
                    ORDER BY reserved_at OFFSET (used - limits.ceiling) LIMIT 1;
                wait := greatest(wait, extract(epoch FROM
                    expiring + make_interval(secs => limits.window_seconds) - now_ts)::double precision);
            END IF;
        END LOOP;
        IF wait > 0 THEN
            RETURN wait;
        END IF;
        INSERT INTO tia.broker_budget_reservations (budget_key, vps_ref, terminal_ref, account_ref, process_id,
            generation, reserved_at, connector_wall_at)
            SELECT DISTINCT unnest(p_keys), p_vps_ref, p_terminal_ref, p_account_ref, p_process_id, p_generation,
                now_ts, p_connector_wall_at;
        RETURN 0;
    END $$""".replace("{LEASE_STALE_SECONDS}", str(LEASE_STALE_SECONDS)).replace("{MAX_KEYS}", str(MAX_KEYS))

PURGE = """CREATE FUNCTION tia.purge_broker_budget_reservations(p_retention_seconds integer) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, tia, pg_temp AS $$
    DECLARE
        removed bigint;
    BEGIN
        IF p_retention_seconds IS NULL OR p_retention_seconds < {MIN_RETENTION_SECONDS} THEN
            RAISE EXCEPTION 'rétention inférieure à 24 h refusée' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        PERFORM set_config('tia.budget_purge', 'on', true);
        DELETE FROM tia.broker_budget_reservations
            WHERE reserved_at < clock_timestamp() - make_interval(secs => p_retention_seconds);
        GET DIAGNOSTICS removed = ROW_COUNT;
        PERFORM set_config('tia.budget_purge', 'off', true);
        RETURN removed;
    END $$""".replace("{LEASE_STALE_SECONDS}", str(LEASE_STALE_SECONDS)).replace(
    "{MIN_RETENTION_SECONDS}", str(MIN_RETENTION_SECONDS)
)

SET_CEILING = """CREATE FUNCTION tia.set_broker_budget_ceiling(p_key text, p_ceiling integer, p_window_seconds integer,
    p_config_sha256 text) RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, tia, pg_temp AS $$
    DECLARE
        current tia.broker_budget_ceilings%ROWTYPE;
    BEGIN
        PERFORM pg_advisory_xact_lock(hashtextextended('broker:ceiling:' || p_key, 0));
        SELECT * INTO current FROM tia.broker_budget_ceilings WHERE budget_key = p_key FOR UPDATE;
        IF FOUND AND current.ceiling = p_ceiling AND current.window_seconds = p_window_seconds
                AND current.config_sha256 = p_config_sha256 THEN
            RETURN false;  -- aucun changement : aucune ligne d'historique
        END IF;
        INSERT INTO tia.broker_budget_ceilings (budget_key, ceiling, window_seconds, config_sha256)
            VALUES (p_key, p_ceiling, p_window_seconds, p_config_sha256)
            ON CONFLICT (budget_key) DO UPDATE SET ceiling = EXCLUDED.ceiling,
                window_seconds = EXCLUDED.window_seconds, config_sha256 = EXCLUDED.config_sha256,
                updated_at = clock_timestamp();
        INSERT INTO tia.broker_budget_ceiling_history (budget_key, old_ceiling, old_window_seconds, new_ceiling,
                new_window_seconds, config_sha256, set_by)
            VALUES (p_key, current.ceiling, current.window_seconds, p_ceiling, p_window_seconds, p_config_sha256,
                session_user);
        RETURN true;
    END $$"""

SIGNATURES = {
    "acquire_connector_lease": "text, text, uuid",
    "heartbeat_connector_lease": "text, uuid, bigint",
    "release_connector_lease": "text, uuid, bigint",
    "reserve_broker_budget": "text[], text, text, text, uuid, bigint, timestamptz",
    "purge_broker_budget_reservations": "integer",
    "set_broker_budget_ceiling": "text, integer, integer, text",
}


def upgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for statement in TABLES:
        op.execute(statement)
    op.execute(APPEND_ONLY_GUARD)
    op.execute(
        "CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON tia.broker_budget_reservations "
        "FOR EACH ROW EXECUTE FUNCTION tia.broker_budget_reservations_append_only()"
    )
    op.execute(
        "CREATE TRIGGER append_only_truncate BEFORE TRUNCATE ON tia.broker_budget_reservations "
        "FOR EACH STATEMENT EXECUTE FUNCTION tia.broker_budget_reservations_append_only()"
    )
    op.execute(HISTORY_GUARD)
    op.execute(
        "CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON tia.broker_budget_ceiling_history "
        "FOR EACH ROW EXECUTE FUNCTION tia.broker_budget_ceiling_history_append_only()"
    )
    op.execute(
        "CREATE TRIGGER append_only_truncate BEFORE TRUNCATE ON tia.broker_budget_ceiling_history "
        "FOR EACH STATEMENT EXECUTE FUNCTION tia.broker_budget_ceiling_history_append_only()"
    )
    for statement in (ACQUIRE, HEARTBEAT, RELEASE, RESERVE, PURGE, SET_CEILING):
        op.execute(statement)
    for name, arguments in SIGNATURES.items():
        op.execute(f"REVOKE EXECUTE ON FUNCTION tia.{name}({arguments}) FROM PUBLIC")
        for role in r.BUDGET_FUNCTION_ROLES[name]:
            op.execute(f"GRANT EXECUTE ON FUNCTION tia.{name}({arguments}) TO {role}")
    for table, privileges in r.BUDGET_TABLE_GRANTS.items():
        for privilege, grantees in privileges.items():
            op.execute(f"GRANT {privilege} ON tia.{table} TO {', '.join(grantees)}")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for name, arguments in SIGNATURES.items():
        op.execute(f"DROP FUNCTION tia.{name}({arguments})")
    op.execute("DROP TABLE tia.broker_budget_reservations")
    op.execute("DROP FUNCTION tia.broker_budget_reservations_append_only()")
    op.execute("DROP TABLE tia.broker_budget_ceiling_history")
    op.execute("DROP FUNCTION tia.broker_budget_ceiling_history_append_only()")
    op.execute("DROP TABLE tia.connector_leases")
    op.execute("DROP TABLE tia.broker_budget_ceilings")
    op.execute("RESET ROLE")
