"""Budgets d'IA persistants et journal des appels de modèles (chantier 3, ADR 0037 ; DDL approuvée par la coordination
le 2026-12-07 : ``docs/reports/2026-12-07-chantier-3-ddl-budgets-ia.md``).

Aucun plafond n'est dépassé, ni par des appels concurrents, ni par un second processus, ni par un redémarrage :

- **plafonds** : historique en ajout seul ; le jeu effectif est le dernier jeu complet, écrit par ``tia_ops`` au
  déploiement avec l'empreinte de la politique et de l'autorisation du propriétaire ; une clé absente est refusée ;
  les plafonds des expériences du laboratoire sont lus dans ``lab.experiments.model_budget_usd`` (colonne dérivée,
  accord écrit du chantier 2), sur toute leur vie ;
- **bail** de la passerelle avec jeton de génération : un processus figé puis réveillé ne réserve plus rien ; la
  reprise impute en entier (``UNCERTAIN``, raison ``RESTART``) toute réservation non régularisée d'une génération
  antérieure ; chaque prise laisse une ligne dans ``model_gateway_lease_events`` ;
- **réservations** écrites avant l'appel, sous verrous consultatifs triés (espace ``model:``), à l'horloge de la base,
  tout ou rien sur l'ensemble des clés ; **régularisations** uniques ; la régularisation tardive d'un processus évincé
  est une **observation** séparée qui ne modifie jamais la ligne ``RESTART`` : l'engagé d'une réservation vaut
  ``greatest(régularisé, ou réservé si non régularisé ; coût tardif observé)`` ;
- **journal des appels** : métadonnées de ``ModelCallRecord``, aucun contenu ; hors de la garde d'environnement
  (``roles.ENVIRONMENT_EXEMPT``) ;
- ``tia.costs`` reçoit ``lab_experiment_id`` et ``model_call_id`` (``CostEntry`` v1, figé, les porte déjà).

Toutes les fonctions sont ``SECURITY DEFINER``, propriété de ``tia_owner``, à ``search_path`` figé
(``pg_catalog, tia, pg_temp``), relations qualifiées, ``EXECUTE`` retiré à ``PUBLIC`` puis accordé rôle par rôle
(``roles.MODEL_FUNCTION_GRANTS``), entrées bornées. Le rôle ``tia_models`` est créé ici, hors de ``SERVICE_ROLES``.

Revision ID: 0007
Revises: 0006 (numéro de travail : renuméroté au rebase selon l'ordre d'arrivée sur main, COORDINATION.md § 4)
"""

from __future__ import annotations

from alembic import op

from traderia.storage.db import roles as r

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

ROLE = r.MODEL_SERVICE_ROLE
MAX = r.MODEL_AMOUNT_MAX_USD
AMOUNT = f"numeric NOT NULL CHECK ({{col}} >= 0 AND {{col}} <= {MAX})"
BILLING = "billing text NOT NULL CHECK (billing IN ('BILLED', 'NOT_BILLED', 'UNCERTAIN'))"
DEFINER = f"SECURITY DEFINER SET search_path = {r.MODEL_FUNCTION_SEARCH_PATH}"


def _amount(col: str) -> str:
    return f"{col} " + AMOUNT.format(col=col)


TABLES: tuple[str, ...] = (
    f"""CREATE TABLE tia.model_gateway_leases (
        gateway_ref text PRIMARY KEY CHECK (gateway_ref ~ '{r.MODEL_GATEWAY_REF_RE}'),
        process_id uuid NOT NULL,
        generation bigint NOT NULL CHECK (generation >= 1),
        acquired_at timestamptz NOT NULL,
        heartbeat_at timestamptz NOT NULL,
        CHECK (heartbeat_at >= acquired_at)
    )""",
    f"""CREATE TABLE tia.model_budget_caps (
        budget_key text NOT NULL CHECK (budget_key ~ '{r.MODEL_CAP_KEY_RE}'),
        {_amount("cap_usd")},
        policy_version integer NOT NULL CHECK (policy_version >= 1),
        policy_sha256 char(64) NOT NULL CHECK (policy_sha256 ~ '^[0-9a-f]{{64}}$'),
        authorization_sha256 char(64) NOT NULL CHECK (authorization_sha256 ~ '^[0-9a-f]{{64}}$'),
        set_by text NOT NULL CHECK (length(set_by) BETWEEN 1 AND 63),
        set_at timestamptz NOT NULL,
        PRIMARY KEY (budget_key, set_at)
    )""",
    "CREATE INDEX model_budget_caps_set_at ON tia.model_budget_caps (set_at)",
    """CREATE TABLE tia.model_gateway_lease_events (
        gateway_ref text NOT NULL REFERENCES tia.model_gateway_leases (gateway_ref),
        generation bigint NOT NULL CHECK (generation >= 1),
        process_id uuid NOT NULL,
        acquired_at timestamptz NOT NULL,
        previous_heartbeat_at timestamptz,
        PRIMARY KEY (gateway_ref, generation)
    )""",
    f"""CREATE TABLE tia.model_budget_reservations (
        reservation_id uuid PRIMARY KEY,
        call_id uuid NOT NULL UNIQUE,
        request_id uuid NOT NULL,
        gateway_ref text NOT NULL,
        process_id uuid NOT NULL,
        generation bigint NOT NULL,
        budget_keys text[] NOT NULL CHECK (cardinality(budget_keys) BETWEEN 1 AND {r.MODEL_MAX_KEYS}),
        {_amount("amount_usd")},
        reserved_at timestamptz NOT NULL,
        reserved_day date GENERATED ALWAYS AS ((reserved_at AT TIME ZONE 'UTC')::date) STORED,
        gateway_wall_at timestamptz NOT NULL,
        FOREIGN KEY (gateway_ref, generation) REFERENCES tia.model_gateway_lease_events (gateway_ref, generation)
    )""",
    "CREATE INDEX model_budget_reservations_keys ON tia.model_budget_reservations USING gin (budget_keys)",
    "CREATE INDEX model_budget_reservations_day ON tia.model_budget_reservations (reserved_day)",
    "CREATE INDEX model_budget_reservations_lease ON tia.model_budget_reservations (gateway_ref, generation)",
    f"""CREATE TABLE tia.model_budget_settlements (
        reservation_id uuid PRIMARY KEY REFERENCES tia.model_budget_reservations (reservation_id),
        {BILLING},
        {_amount("actual_usd")},
        reason text NOT NULL CHECK (reason IN ('CALL', 'RESTART')),
        generation bigint NOT NULL,
        settled_at timestamptz NOT NULL,
        CHECK (billing <> 'NOT_BILLED' OR actual_usd = 0),
        CHECK (reason <> 'RESTART' OR billing = 'UNCERTAIN')
    )""",
    f"""CREATE TABLE tia.model_budget_late_settlements (
        reservation_id uuid PRIMARY KEY REFERENCES tia.model_budget_settlements (reservation_id),
        process_id uuid NOT NULL,
        generation bigint NOT NULL,
        {BILLING},
        {_amount("actual_usd")},
        observed_at timestamptz NOT NULL,
        CHECK (billing <> 'NOT_BILLED' OR actual_usd = 0)
    )""",
    f"""CREATE TABLE tia.model_calls (
        call_id uuid PRIMARY KEY,
        request_id uuid NOT NULL,
        attempt integer NOT NULL CHECK (attempt BETWEEN 1 AND 100),
        role text NOT NULL CHECK (role ~ '^[A-Z_]{{2,40}}$'),
        model_ref text CHECK (length(model_ref) <= 120),
        status text NOT NULL CHECK (length(status) BETWEEN 1 AND 40),
        {BILLING},
        experiment_id text CHECK (experiment_id ~ '^[a-z0-9][a-z0-9-]{{0,62}}$'),
        lab_experiment_id uuid,
        shadow boolean NOT NULL,
        started_at timestamptz NOT NULL,
        finished_at timestamptz NOT NULL,
        {_amount("reserved_usd")},
        {_amount("cost_usd")},
        data_origin text NOT NULL CHECK (data_origin IN ('EXTERNAL_HISTORICAL', 'XM_DEMO', 'SIMULATED')),
        payload text NOT NULL CHECK (length(payload) <= {r.MODEL_CALL_PAYLOAD_MAX}),
        payload_sha256 char(64) NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{{64}}$'),
        recorded_at timestamptz NOT NULL,
        CHECK (finished_at >= started_at),
        CHECK (experiment_id IS NULL OR lab_experiment_id IS NULL),
        CHECK (billing <> 'NOT_BILLED' OR cost_usd = 0),
        CHECK (billing <> 'UNCERTAIN' OR cost_usd = reserved_usd)
    )""",
    "CREATE INDEX model_calls_started ON tia.model_calls (started_at)",
)

COSTS_UP = (
    "ALTER TABLE tia.costs ADD COLUMN lab_experiment_id uuid, ADD COLUMN model_call_id uuid, "
    "ADD CONSTRAINT costs_model_call_unique UNIQUE (model_call_id), "
    "ADD CONSTRAINT costs_lab_scope CHECK ((scope = 'LAB_EXPERIMENT') = (lab_experiment_id IS NOT NULL)), "
    "ADD CONSTRAINT costs_model_call_category CHECK (model_call_id IS NULL OR category = 'AI_MODEL')"
)
COSTS_DOWN = (
    "ALTER TABLE tia.costs DROP CONSTRAINT costs_model_call_category, DROP CONSTRAINT costs_lab_scope, "
    "DROP CONSTRAINT costs_model_call_unique, DROP COLUMN model_call_id, DROP COLUMN lab_experiment_id"
)
# Accord écrit du chantier 2 : numeric non borné (jamais d'arrondi vers le haut du plafond signé) ; NULL ou 0 = refus.
LAB_UP = (
    "ALTER TABLE lab.experiments ADD COLUMN model_budget_usd numeric "
    "GENERATED ALWAYS AS ((payload::jsonb ->> 'model_budget_usd')::numeric) STORED, "
    "ADD CONSTRAINT experiments_model_budget_non_negative CHECK (model_budget_usd IS NULL OR model_budget_usd >= 0)"
)
LAB_DOWN = (
    "ALTER TABLE lab.experiments DROP CONSTRAINT experiments_model_budget_non_negative, DROP COLUMN model_budget_usd"
)

# --- fonctions -------------------------------------------------------------------------------------------------------

# Horodatage par le serveur : recorded_at n'est jamais fourni par l'appelant (revue d).
STAMP_CALL = f"""CREATE FUNCTION tia.stamp_model_call() RETURNS trigger LANGUAGE plpgsql
    SET search_path = {r.MODEL_FUNCTION_SEARCH_PATH} AS $$
    BEGIN
        NEW.recorded_at := clock_timestamp();
        RETURN NEW;
    END $$"""

COMMITTED_ON = f"""CREATE FUNCTION tia.model_budget_committed_on(p_key text, p_day date) RETURNS numeric
    LANGUAGE sql VOLATILE {DEFINER} AS $$
    SELECT coalesce(sum(greatest(coalesce(s.actual_usd, v.amount_usd), coalesce(l.actual_usd, 0))), 0)
    FROM tia.model_budget_reservations AS v
    LEFT JOIN tia.model_budget_settlements AS s ON s.reservation_id = v.reservation_id
    LEFT JOIN tia.model_budget_late_settlements AS l ON l.reservation_id = v.reservation_id
    WHERE v.budget_keys @> ARRAY[p_key] AND (p_key LIKE 'lab:%' OR v.reserved_day = p_day)
$$"""  # noqa: S608 - constantes de roles

CAP = f"""CREATE FUNCTION tia.model_budget_cap(p_key text) RETURNS numeric
    LANGUAGE plpgsql VOLATILE {DEFINER} AS $$
    BEGIN
        IF p_key LIKE 'lab:%' THEN
            RETURN (SELECT e.model_budget_usd FROM lab.experiments AS e
                    WHERE e.experiment_id = substr(p_key, 5)::uuid);
        END IF;
        RETURN (SELECT c.cap_usd FROM tia.model_budget_caps AS c
                WHERE c.budget_key = p_key
                  AND c.set_at = (SELECT max(m.set_at) FROM tia.model_budget_caps AS m));
    END $$"""  # noqa: S608 - constantes de roles

RECORD_CAPS = f"""CREATE FUNCTION tia.record_model_budget_caps(
        p_policy_version integer, p_policy_sha256 text, p_authorization_sha256 text, p_keys text[], p_caps numeric[])
    RETURNS timestamptz LANGUAGE plpgsql {DEFINER} AS $$
    DECLARE
        v_at timestamptz;
        v_last timestamptz;
        i integer;
    BEGIN
        IF p_keys IS NULL OR p_caps IS NULL OR cardinality(p_keys) <> cardinality(p_caps)
           OR cardinality(p_keys) NOT BETWEEN 2 AND {r.MODEL_MAX_CAP_KEYS}
           OR (SELECT count(DISTINCT k) FROM unnest(p_keys) AS k) <> cardinality(p_keys)
           OR NOT ('global' = ANY (p_keys) AND 'shadow' = ANY (p_keys)) THEN
            RAISE EXCEPTION 'jeu de plafonds incomplet ou mal formé' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        FOR i IN 1 .. cardinality(p_keys) LOOP
            IF p_keys[i] IS NULL OR p_keys[i] !~ '{r.MODEL_CAP_KEY_RE}'
               OR p_caps[i] IS NULL OR p_caps[i] < 0 OR p_caps[i] > {MAX} THEN
                RAISE EXCEPTION 'plafond hors bornes : %', left(coalesce(p_keys[i], '?'), 80)
                    USING ERRCODE = 'invalid_parameter_value';
            END IF;
        END LOOP;
        PERFORM pg_advisory_xact_lock(hashtextextended('model:caps', 0));
        v_at := clock_timestamp();
        SELECT max(c.set_at) INTO v_last FROM tia.model_budget_caps AS c;
        IF v_last IS NOT NULL AND v_at <= v_last THEN
            RAISE EXCEPTION 'horloge de la base antérieure au dernier jeu de plafonds'
                USING ERRCODE = 'invalid_parameter_value';
        END IF;
        INSERT INTO tia.model_budget_caps
            (budget_key, cap_usd, policy_version, policy_sha256, authorization_sha256, set_by, set_at)
        SELECT k, c, p_policy_version, p_policy_sha256, p_authorization_sha256, session_user, v_at
        FROM unnest(p_keys, p_caps) AS u(k, c);
        RETURN v_at;
    END $$"""  # noqa: S608 - constantes de roles

ACQUIRE = f"""CREATE FUNCTION tia.acquire_model_gateway_lease(p_gateway_ref text, p_process_id uuid)
    RETURNS bigint LANGUAGE plpgsql {DEFINER} AS $$
    DECLARE
        v_lease tia.model_gateway_leases%ROWTYPE;
        v_now timestamptz;
        v_generation bigint;
    BEGIN
        IF p_gateway_ref IS NULL OR p_gateway_ref !~ '{r.MODEL_GATEWAY_REF_RE}' OR p_process_id IS NULL THEN
            RAISE EXCEPTION 'bail : identifiants hors bornes' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        SELECT * INTO v_lease FROM tia.model_gateway_leases AS g WHERE g.gateway_ref = p_gateway_ref FOR UPDATE;
        v_now := clock_timestamp();
        IF NOT FOUND THEN
            INSERT INTO tia.model_gateway_leases (gateway_ref, process_id, generation, acquired_at, heartbeat_at)
                VALUES (p_gateway_ref, p_process_id, 1, v_now, v_now);
            INSERT INTO tia.model_gateway_lease_events
                (gateway_ref, generation, process_id, acquired_at, previous_heartbeat_at)
                VALUES (p_gateway_ref, 1, p_process_id, v_now, NULL);
            RETURN 1;
        END IF;
        IF v_lease.process_id = p_process_id THEN
            RAISE EXCEPTION 'bail déjà détenu par ce processus' USING ERRCODE = 'lock_not_available';
        END IF;
        IF v_lease.heartbeat_at > v_now - interval '{r.MODEL_LEASE_STALE_SECONDS} seconds' THEN
            RAISE EXCEPTION 'bail détenu par un autre processus' USING ERRCODE = 'lock_not_available';
        END IF;
        v_generation := v_lease.generation + 1;
        UPDATE tia.model_gateway_leases AS g
            SET process_id = p_process_id, generation = v_generation, acquired_at = v_now, heartbeat_at = v_now
            WHERE g.gateway_ref = p_gateway_ref;
        INSERT INTO tia.model_gateway_lease_events
            (gateway_ref, generation, process_id, acquired_at, previous_heartbeat_at)
            VALUES (p_gateway_ref, v_generation, p_process_id, v_now, v_lease.heartbeat_at);
        -- réservation non régularisée d'une génération antérieure : imputée en entier (revue de la coordination)
        INSERT INTO tia.model_budget_settlements
            (reservation_id, billing, actual_usd, reason, generation, settled_at)
        SELECT v.reservation_id, 'UNCERTAIN', v.amount_usd, 'RESTART', v_generation, v_now
        FROM tia.model_budget_reservations AS v
        LEFT JOIN tia.model_budget_settlements AS s ON s.reservation_id = v.reservation_id
        WHERE v.gateway_ref = p_gateway_ref AND v.generation < v_generation AND s.reservation_id IS NULL;
        RETURN v_generation;
    END $$"""  # noqa: S608 - constantes de roles

HEARTBEAT = f"""CREATE FUNCTION tia.heartbeat_model_gateway_lease(
        p_gateway_ref text, p_process_id uuid, p_generation bigint)
    RETURNS void LANGUAGE plpgsql {DEFINER} AS $$
    BEGIN
        UPDATE tia.model_gateway_leases AS g SET heartbeat_at = clock_timestamp()
            WHERE g.gateway_ref = p_gateway_ref AND g.process_id = p_process_id AND g.generation = p_generation;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'bail perdu' USING ERRCODE = 'lock_not_available';
        END IF;
    END $$"""  # noqa: S608 - constantes de roles

# Verrous des clés, toujours dans l'ordre trié (aucun interblocage entre réservations et régularisations).
LOCK_KEYS = """FOREACH v_key IN ARRAY v_keys LOOP
            PERFORM pg_advisory_xact_lock(hashtextextended('model:' || v_key, 0));
        END LOOP;"""

RESERVE = f"""CREATE FUNCTION tia.reserve_model_budget(
        p_gateway_ref text, p_process_id uuid, p_generation bigint, p_reservation_id uuid, p_call_id uuid,
        p_request_id uuid, p_keys text[], p_amount numeric, p_gateway_wall_at timestamptz)
    RETURNS TABLE (out_reason text, out_key text, out_cap numeric, out_committed numeric, out_alerts text[],
                   out_alert_caps numeric[], out_alert_committed numeric[])
    LANGUAGE plpgsql {DEFINER} SET lock_timeout = '5s' AS $$
    DECLARE
        v_keys text[];
        v_key text;
        v_now timestamptz;
        v_day date;
        v_cap numeric;
        v_committed numeric;
        v_alerts text[] := ARRAY[]::text[];
        v_alert_caps numeric[] := ARRAY[]::numeric[];
        v_alert_committed numeric[] := ARRAY[]::numeric[];
    BEGIN
        IF current_setting('transaction_isolation') <> 'read committed' THEN
            RAISE EXCEPTION 'réservation : niveau d''isolement read committed exigé'
                USING ERRCODE = 'invalid_transaction_state';
        END IF;
        IF p_keys IS NULL OR cardinality(p_keys) NOT BETWEEN 1 AND {r.MODEL_MAX_KEYS}
           OR p_amount IS NULL OR p_amount < 0 OR p_amount > {MAX}
           OR p_reservation_id IS NULL OR p_call_id IS NULL OR p_request_id IS NULL OR p_gateway_wall_at IS NULL THEN
            RAISE EXCEPTION 'réservation hors bornes' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        v_keys := ARRAY(SELECT DISTINCT k FROM unnest(p_keys) AS k ORDER BY k);
        IF cardinality(v_keys) <> cardinality(p_keys) THEN
            RAISE EXCEPTION 'réservation : clé en double' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        FOREACH v_key IN ARRAY v_keys LOOP
            IF v_key IS NULL OR v_key !~ '{r.MODEL_BUDGET_KEY_RE}' THEN
                RAISE EXCEPTION 'réservation : clé hors bornes' USING ERRCODE = 'invalid_parameter_value';
            END IF;
        END LOOP;
        -- barrière du bail : génération courante et battement frais ; la reprise (FOR UPDATE) attend cette ligne
        PERFORM 1 FROM tia.model_gateway_leases AS g
            WHERE g.gateway_ref = p_gateway_ref AND g.process_id = p_process_id AND g.generation = p_generation
              AND g.heartbeat_at > clock_timestamp() - interval '{r.MODEL_LEASE_STALE_SECONDS} seconds'
            FOR SHARE;
        IF NOT FOUND THEN
            RETURN QUERY SELECT 'FENCED'::text, NULL::text, NULL::numeric, NULL::numeric, ARRAY[]::text[],
                NULL::numeric[], NULL::numeric[];
            RETURN;
        END IF;
        {LOCK_KEYS}
        v_now := clock_timestamp();
        v_day := (v_now AT TIME ZONE 'UTC')::date;
        FOREACH v_key IN ARRAY v_keys LOOP
            v_cap := tia.model_budget_cap(v_key);
            v_committed := tia.model_budget_committed_on(v_key, v_day);
            IF v_cap IS NULL THEN
                RETURN QUERY SELECT 'NO_CAP'::text, v_key, NULL::numeric, v_committed,
                    ARRAY[]::text[], NULL::numeric[], NULL::numeric[];
                RETURN;
            END IF;
            IF v_cap = 0 AND (v_key = 'shadow' OR v_key LIKE 'lab:%') THEN
                RETURN QUERY SELECT 'CAP_ZERO'::text, v_key, v_cap, v_committed,
                    ARRAY[]::text[], NULL::numeric[], NULL::numeric[];
                RETURN;
            END IF;
            IF v_committed + p_amount > v_cap THEN
                RETURN QUERY SELECT 'CAP_EXCEEDED'::text, v_key, v_cap, v_committed,
                    ARRAY[]::text[], NULL::numeric[], NULL::numeric[];
                RETURN;
            END IF;
            IF v_cap > 0 AND v_committed < v_cap * {r.MODEL_ALERT_FRACTION}
               AND v_committed + p_amount >= v_cap * {r.MODEL_ALERT_FRACTION} THEN
                v_alerts := v_alerts || v_key;
                v_alert_caps := v_alert_caps || v_cap;
                v_alert_committed := v_alert_committed || (v_committed + p_amount);
            END IF;
        END LOOP;
        INSERT INTO tia.model_budget_reservations
            (reservation_id, call_id, request_id, gateway_ref, process_id, generation, budget_keys, amount_usd,
             reserved_at, gateway_wall_at)
            VALUES (p_reservation_id, p_call_id, p_request_id, p_gateway_ref, p_process_id, p_generation, v_keys,
                    p_amount, v_now, p_gateway_wall_at);
        RETURN QUERY SELECT NULL::text, NULL::text, NULL::numeric, NULL::numeric, v_alerts, v_alert_caps,
            v_alert_committed;
    END $$"""  # noqa: S608 - constantes de roles

SETTLE = f"""CREATE FUNCTION tia.settle_model_budget(
        p_gateway_ref text, p_process_id uuid, p_generation bigint, p_reservation_id uuid,
        p_billing text, p_actual numeric)
    RETURNS text LANGUAGE plpgsql {DEFINER} SET lock_timeout = '5s' AS $$
    DECLARE
        v_res tia.model_budget_reservations%ROWTYPE;
        v_keys text[];
        v_key text;
        v_now timestamptz;
        v_held boolean;
    BEGIN
        IF p_billing IS NULL OR p_billing NOT IN ('BILLED', 'NOT_BILLED', 'UNCERTAIN')
           OR p_actual IS NULL OR p_actual < 0 OR p_actual > {MAX}
           OR (p_billing = 'NOT_BILLED' AND p_actual <> 0) THEN
            RAISE EXCEPTION 'régularisation hors bornes' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        SELECT * INTO v_res FROM tia.model_budget_reservations AS v WHERE v.reservation_id = p_reservation_id;
        IF NOT FOUND OR v_res.gateway_ref <> p_gateway_ref OR v_res.process_id <> p_process_id
           OR v_res.generation <> p_generation THEN
            RAISE EXCEPTION 'réservation inconnue de ce processus' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        IF p_billing = 'UNCERTAIN' AND p_actual <> v_res.amount_usd THEN
            RAISE EXCEPTION 'facturation incertaine : la réservation entière est imputée'
                USING ERRCODE = 'invalid_parameter_value';
        END IF;
        -- même ordre que la réservation : la ligne du bail (FOR SHARE), puis les clés triées. Dans l'ordre inverse,
        -- une reprise en attente (FOR UPDATE) sur le bail fermerait un cycle réservation -> régularisation -> reprise.
        PERFORM 1 FROM tia.model_gateway_leases AS g
            WHERE g.gateway_ref = p_gateway_ref AND g.process_id = p_process_id AND g.generation = p_generation
            FOR SHARE;
        v_held := FOUND;
        v_keys := v_res.budget_keys;  -- déjà triées à la réservation
        {LOCK_KEYS}
        v_now := clock_timestamp();
        IF v_held THEN
            INSERT INTO tia.model_budget_settlements
                (reservation_id, billing, actual_usd, reason, generation, settled_at)
                VALUES (p_reservation_id, p_billing, p_actual, 'CALL', p_generation, v_now);
            RETURN 'SETTLED';
        END IF;
        -- bail repris : le successeur a imputé la réservation entière (RESTART) ; le coût réel est une observation
        INSERT INTO tia.model_budget_late_settlements
            (reservation_id, process_id, generation, billing, actual_usd, observed_at)
            VALUES (p_reservation_id, p_process_id, p_generation, p_billing, p_actual, v_now);
        RETURN 'FENCED';
    END $$"""  # noqa: S608 - constantes de roles

COMMITTED = f"""CREATE FUNCTION tia.model_budget_committed(p_key text) RETURNS numeric
    LANGUAGE plpgsql VOLATILE {DEFINER} AS $$
    BEGIN
        IF p_key IS NULL OR p_key !~ '{r.MODEL_BUDGET_KEY_RE}' THEN
            RAISE EXCEPTION 'clé hors bornes' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        RETURN tia.model_budget_committed_on(p_key, (clock_timestamp() AT TIME ZONE 'UTC')::date);
    END $$"""

LAB_BUDGET = f"""CREATE FUNCTION tia.lab_model_budget(p_lab_experiment_id uuid)
    RETURNS TABLE (out_cap numeric, out_committed numeric) LANGUAGE plpgsql VOLATILE {DEFINER} AS $$
    BEGIN
        IF p_lab_experiment_id IS NULL THEN
            RAISE EXCEPTION 'expérience absente' USING ERRCODE = 'invalid_parameter_value';
        END IF;
        RETURN QUERY SELECT tia.model_budget_cap('lab:' || p_lab_experiment_id::text),
                            tia.model_budget_committed_on('lab:' || p_lab_experiment_id::text, NULL);
    END $$"""

FUNCTIONS: tuple[str, ...] = (
    COMMITTED_ON,
    CAP,
    RECORD_CAPS,
    ACQUIRE,
    HEARTBEAT,
    RESERVE,
    SETTLE,
    COMMITTED,
    LAB_BUDGET,
)


def _role_setup() -> str:
    timeouts = " ".join(
        f"EXECUTE format('ALTER ROLE {ROLE} IN DATABASE %I SET {name} = ''{value}''', current_database());"
        for name, value in r.MODEL_ROLE_TIMEOUTS.items()
    )
    return (
        f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ROLE}') THEN "  # noqa: S608 - constantes de roles
        f"CREATE ROLE {ROLE} NOLOGIN; END IF; {timeouts} END $$"
    )


def _role_reset() -> str:
    resets = " ".join(
        f"EXECUTE format('ALTER ROLE {ROLE} IN DATABASE %I RESET {name}', current_database());"
        for name in r.MODEL_ROLE_TIMEOUTS
    )
    return f"DO $$ BEGIN {resets} END $$"


def _refuse_if_rows() -> str:
    return (
        "DO $$ DECLARE n bigint; BEGIN "
        "SELECT (SELECT count(*) FROM tia.model_budget_reservations) + (SELECT count(*) FROM tia.model_calls) "
        "+ (SELECT count(*) FROM tia.model_budget_caps) + (SELECT count(*) FROM tia.model_gateway_lease_events) "
        "INTO n; IF n > 0 THEN RAISE EXCEPTION 'descente refusée : % lignes d''historique (réservations, appels, "
        "plafonds avec l''empreinte de l''autorisation, baux) à préserver', n "
        "USING ERRCODE = 'object_not_in_prerequisite_state'; END IF; END $$"
    )


def upgrade() -> None:
    op.execute(_role_setup())
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for ddl in TABLES:
        op.execute(ddl)
    op.execute(COSTS_UP)
    op.execute(LAB_UP)
    op.execute(STAMP_CALL)
    op.execute(
        "CREATE TRIGGER a_stamp BEFORE INSERT ON tia.model_calls FOR EACH ROW EXECUTE FUNCTION tia.stamp_model_call()"
    )
    for table in r.MODEL_APPEND_ONLY:
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON tia.{table} "
            "FOR EACH ROW EXECUTE FUNCTION tia.forbid_change()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON tia.{table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION tia.forbid_change()"
        )
    op.execute(
        "CREATE TRIGGER model_gateway_leases_no_delete BEFORE DELETE ON tia.model_gateway_leases "
        "FOR EACH ROW EXECUTE FUNCTION tia.forbid_change()"
    )
    op.execute(
        "CREATE TRIGGER model_gateway_leases_no_truncate BEFORE TRUNCATE ON tia.model_gateway_leases "
        "FOR EACH STATEMENT EXECUTE FUNCTION tia.forbid_change()"
    )
    for ddl in FUNCTIONS:
        op.execute(ddl)
    for signature, roles in r.MODEL_FUNCTION_GRANTS.items():
        op.execute(f"REVOKE ALL ON FUNCTION tia.{signature} FROM PUBLIC")
        if roles:
            op.execute(f"GRANT EXECUTE ON FUNCTION tia.{signature} TO {', '.join(roles)}")
    op.execute("REVOKE ALL ON FUNCTION tia.stamp_model_call() FROM PUBLIC")
    op.execute(f"GRANT USAGE ON SCHEMA tia TO {ROLE}")
    for table in r.MODEL_TABLES:
        op.execute(f"GRANT SELECT ON tia.{table} TO {', '.join(r.MODEL_READERS)}")
    op.execute(f"GRANT INSERT ON tia.model_calls, tia.costs TO {ROLE}")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute(_refuse_if_rows())
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute(f"REVOKE INSERT ON tia.costs FROM {ROLE}")
    op.execute(f"REVOKE USAGE ON SCHEMA tia FROM {ROLE}")
    for signature in reversed(tuple(r.MODEL_FUNCTION_GRANTS)):
        op.execute(f"DROP FUNCTION tia.{signature}")
    for table in reversed(r.MODEL_APPEND_ONLY):
        op.execute(f"DROP TABLE tia.{table}")
    op.execute("DROP TABLE tia.model_gateway_leases")
    op.execute("DROP FUNCTION tia.stamp_model_call()")
    op.execute(LAB_DOWN)
    op.execute(COSTS_DOWN)
    op.execute("RESET ROLE")
    op.execute(_role_reset())  # le rôle de grappe est conservé, comme pour la 0001
