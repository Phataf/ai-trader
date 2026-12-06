"""Schéma initial du jalon 1.2 : ordres et transactions, registre comptable, registres de documents, budget global,
audit, exploitation, cycles, expériences, files, schéma du laboratoire ; rôles en moindre privilège (AC1-06).

Le DDL est figé dans cette migration ; tout changement ultérieur passe par une nouvelle migration. Conventions :

- chaque contrat est stocké en JSON exact (``payload``, texte) avec son empreinte ``payload_sha256`` et ses colonnes de
  recherche, de clé et d'intégrité ; la base ne réinterprète jamais un montant (texte JSON, pas ``jsonb``) ;
- les flux chaînés (registre des documents, budget global, audit, journal des points de contrôle) ont la forme
  ``(stream, seq, prev_hash, hash, body_json)`` du journal chaîné du jalon 1.1 ;
- second verrou du mode réel : les tables d'ordres et de comptes n'acceptent que ``mode = 'DEMO'`` et aucune ligne
  ``data_origin = 'XM_REAL'`` ; le déverrouillage exigerait une migration explicite (ADR 0006, 0026).

Revision ID: 0001
Revises:
"""

from __future__ import annotations

from collections.abc import Iterable

from alembic import op

from traderia.storage.db import roles as r

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

TS = "timestamptz"
PAYLOAD = "payload text NOT NULL, payload_sha256 char(64) NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$')"
RECORDED = f"recorded_at {TS} NOT NULL DEFAULT now()"
DEMO = "mode text NOT NULL CHECK (mode = 'DEMO')"
ORIGIN = "data_origin text NOT NULL CHECK (data_origin IN ('EXTERNAL_HISTORICAL', 'XM_DEMO', 'SIMULATED'))"
HASH = "char(64) NOT NULL CHECK ({col} ~ '^[0-9a-f]{{64}}$')"


def _chain_table(name: str) -> str:
    return f"""
    CREATE TABLE tia.{name} (
        stream text NOT NULL CHECK (stream ~ '^[a-z0-9][a-z0-9:._-]{{2,80}}$'),
        seq bigint NOT NULL CHECK (seq >= 0),
        prev_hash {HASH.format(col="prev_hash")},
        hash {HASH.format(col="hash")},
        body_json text NOT NULL,
        body jsonb GENERATED ALWAYS AS (body_json::jsonb) STORED,
        {RECORDED},
        PRIMARY KEY (stream, seq),
        UNIQUE (stream, hash),
        CHECK ((seq = 0) = (prev_hash = repeat('0', 64)))
    )"""


TABLES: tuple[str, ...] = (
    # --- intentions, décisions, commandes -------------------------------------------------------------------------
    """CREATE TABLE tia.intents (
        intent_id uuid PRIMARY KEY,
        kind text NOT NULL CHECK (kind IN ('trade', 'management')),
        UNIQUE (intent_id, kind)
    )""",
    f"""CREATE TABLE tia.trade_intents (
        intent_id uuid PRIMARY KEY,
        kind text NOT NULL DEFAULT 'trade' CHECK (kind = 'trade'),
        account_ref text NOT NULL, {DEMO}, symbol text NOT NULL,
        created_at {TS} NOT NULL, expires_at {TS} NOT NULL, {ORIGIN}, {PAYLOAD}, {RECORDED},
        FOREIGN KEY (intent_id, kind) REFERENCES tia.intents (intent_id, kind),
        CHECK (expires_at > created_at)
    )""",
    f"""CREATE TABLE tia.management_intents (
        intent_id uuid PRIMARY KEY,
        kind text NOT NULL DEFAULT 'management' CHECK (kind = 'management'),
        account_ref text NOT NULL, {DEMO}, symbol text NOT NULL, action text NOT NULL,
        created_at {TS} NOT NULL, expires_at {TS} NOT NULL, {PAYLOAD}, {RECORDED},
        FOREIGN KEY (intent_id, kind) REFERENCES tia.intents (intent_id, kind)
    )""",
    f"""CREATE TABLE tia.risk_decisions (
        decision_id uuid PRIMARY KEY,
        intent_id uuid NOT NULL REFERENCES tia.intents (intent_id),
        status text NOT NULL, mandate_id text NOT NULL, mandate_version integer NOT NULL CHECK (mandate_version >= 1),
        decided_at {TS} NOT NULL, {PAYLOAD}, {RECORDED}
    )""",
    f"""CREATE TABLE tia.compliance_decisions (
        decision_id uuid PRIMARY KEY,
        intent_id uuid NOT NULL REFERENCES tia.intents (intent_id),
        status text NOT NULL, decided_at {TS} NOT NULL, {PAYLOAD}, {RECORDED}
    )""",
    """CREATE TABLE tia.commands (
        command_id uuid PRIMARY KEY,
        kind text NOT NULL CHECK (kind IN ('order', 'management')),
        comment text NOT NULL UNIQUE,
        UNIQUE (command_id, kind)
    )""",
    f"""CREATE TABLE tia.order_commands (
        command_id uuid PRIMARY KEY,
        kind text NOT NULL DEFAULT 'order' CHECK (kind = 'order'),
        intent_id uuid NOT NULL UNIQUE REFERENCES tia.trade_intents (intent_id),
        risk_decision_id uuid NOT NULL REFERENCES tia.risk_decisions (decision_id),
        compliance_decision_id uuid NOT NULL REFERENCES tia.compliance_decisions (decision_id),
        account_ref text NOT NULL, {DEMO}, symbol text NOT NULL, comment text NOT NULL,
        created_at {TS} NOT NULL, expires_at {TS} NOT NULL, key_id text NOT NULL, {PAYLOAD}, {RECORDED},
        FOREIGN KEY (command_id, kind) REFERENCES tia.commands (command_id, kind),
        CHECK (expires_at > created_at AND expires_at <= created_at + interval '5 minutes')
    )""",
    f"""CREATE TABLE tia.management_commands (
        command_id uuid PRIMARY KEY,
        kind text NOT NULL DEFAULT 'management' CHECK (kind = 'management'),
        reason text NOT NULL, action text NOT NULL,
        management_intent_id uuid UNIQUE REFERENCES tia.management_intents (intent_id),
        risk_decision_id uuid REFERENCES tia.risk_decisions (decision_id),
        compliance_decision_id uuid REFERENCES tia.compliance_decisions (decision_id),
        kill_switch_command_id uuid REFERENCES tia.kill_switch_commands (command_id),
        account_ref text NOT NULL, {DEMO}, symbol text NOT NULL, comment text NOT NULL,
        created_at {TS} NOT NULL, expires_at {TS} NOT NULL, key_id text NOT NULL, {PAYLOAD}, {RECORDED},
        FOREIGN KEY (command_id, kind) REFERENCES tia.commands (command_id, kind)
    )""",
    f"""CREATE TABLE tia.execution_reports (
        report_id uuid PRIMARY KEY,
        command_id uuid NOT NULL REFERENCES tia.commands (command_id),
        status text NOT NULL, account_ref text NOT NULL, {DEMO},
        order_ticket bigint, deal_ticket bigint, position_ticket bigint,
        reported_at {TS} NOT NULL, {ORIGIN}, {PAYLOAD}, {RECORDED}
    )""",
    f"""CREATE TABLE tia.deals (
        record_id uuid PRIMARY KEY,
        account_ref text NOT NULL, login bigint NOT NULL, server text NOT NULL, deal_ticket bigint NOT NULL,
        position_ticket bigint, origin text NOT NULL, command_id uuid REFERENCES tia.commands (command_id),
        {DEMO}, executed_at {TS} NOT NULL, {ORIGIN}, {PAYLOAD}, {RECORDED},
        UNIQUE (login, server, deal_ticket)
    )""",
    f"""CREATE TABLE tia.trades (
        trade_id uuid NOT NULL, revision integer NOT NULL CHECK (revision >= 0),
        account_ref text NOT NULL, {DEMO}, mandate_id text NOT NULL, position_ticket bigint NOT NULL,
        status text NOT NULL, opened_at {TS} NOT NULL, closed_at {TS}, {ORIGIN}, {PAYLOAD}, {RECORDED},
        PRIMARY KEY (trade_id, revision),
        UNIQUE (account_ref, position_ticket, revision)
    )""",
    # --- registre comptable et cycles -------------------------------------------------------------------------------
    f"""CREATE TABLE tia.ledger_entries (
        entry_id uuid PRIMARY KEY,
        account_ref text NOT NULL, mandate_id text NOT NULL, seq bigint NOT NULL CHECK (seq >= 0),
        prev_hash {HASH.format(col="prev_hash")}, hash {HASH.format(col="hash")},
        kind text NOT NULL, amount numeric NOT NULL, cycle_id text NOT NULL,
        corrects_entry_id uuid REFERENCES tia.ledger_entries (entry_id),
        effective_at {TS} NOT NULL, entry_recorded_at {TS} NOT NULL, {ORIGIN}, {PAYLOAD}, {RECORDED},
        UNIQUE (account_ref, mandate_id, seq),
        UNIQUE (account_ref, mandate_id, hash),
        CHECK (effective_at <= entry_recorded_at)
    )""",
    f"""CREATE TABLE tia.ledger_states (
        account_ref text NOT NULL, mandate_id text NOT NULL, as_of {TS} NOT NULL,
        ledger_head_seq bigint NOT NULL, {PAYLOAD}, {RECORDED},
        PRIMARY KEY (account_ref, mandate_id, as_of)
    )""",
    f"""CREATE TABLE tia.cycles (
        account_ref text NOT NULL, mandate_id text NOT NULL, cycle_id text NOT NULL,
        kind text NOT NULL, started_at {TS} NOT NULL, {RECORDED},
        PRIMARY KEY (account_ref, mandate_id, cycle_id)
    )""",
    f"""CREATE TABLE tia.cycle_closures (
        closure_id uuid PRIMARY KEY,
        account_ref text NOT NULL, mandate_id text NOT NULL, cycle_id text NOT NULL,
        ended_at {TS} NOT NULL, last_entry_seq bigint NOT NULL, ledger_head_hash char(64) NOT NULL,
        {PAYLOAD}, {RECORDED},
        UNIQUE (account_ref, mandate_id, cycle_id),
        FOREIGN KEY (account_ref, mandate_id, cycle_id) REFERENCES tia.cycles (account_ref, mandate_id, cycle_id)
    )""",
    f"""CREATE TABLE tia.target_events (
        event_id uuid PRIMARY KEY, account_ref text NOT NULL, mandate_id text NOT NULL, cycle_id text NOT NULL,
        at {TS} NOT NULL, {PAYLOAD}, {RECORDED}
    )""",
    f"""CREATE TABLE tia.shadow_results (
        period_id text NOT NULL, mandate_id text NOT NULL, account_ref text NOT NULL, {ORIGIN}, {PAYLOAD}, {RECORDED},
        PRIMARY KEY (period_id, mandate_id, account_ref)
    )""",
    # --- contrôle -----------------------------------------------------------------------------------------------------
    f"""CREATE TABLE tia.kill_switch_commands (
        command_id uuid PRIMARY KEY, level text NOT NULL, origin text NOT NULL, issued_at {TS} NOT NULL,
        {PAYLOAD}, {RECORDED}
    )""",
    f"""CREATE TABLE tia.kill_switch_states (
        state_seq bigserial PRIMARY KEY, level text NOT NULL, since {TS} NOT NULL, {PAYLOAD}, {RECORDED}
    )""",
    f"""CREATE TABLE tia.certificates (
        certificate_id uuid PRIMARY KEY, strategy_id text NOT NULL, issued_at {TS} NOT NULL, expires_at {TS} NOT NULL,
        {PAYLOAD}, {RECORDED}
    )""",
    f"""CREATE TABLE tia.evaluation_windows (
        payload_key char(64) PRIMARY KEY, {PAYLOAD}, {RECORDED}, CHECK (payload_key = payload_sha256)
    )""",
    _chain_table("document_registry"),
    _chain_table("loss_budget_journal"),
    _chain_table("audit_events"),
    _chain_table("checkpoint_log"),
    # Preuve de migration d'un journal fichier du 1.1 (ADR 0033) : une seule par flux, jamais modifiée ; écrite par
    # l'administrateur pendant l'import, lue par les services au démarrage (aucun repli vers le fichier).
    f"""CREATE TABLE tia.chain_migrations (
        target_table text NOT NULL CHECK (target_table IN ('document_registry', 'loss_budget_journal', 'audit_events')),
        stream text NOT NULL,
        source_name text NOT NULL,
        source_sha256 {HASH.format(col="source_sha256")},
        records bigint NOT NULL CHECK (records >= 0),
        head_seq bigint, head_hash char(64) CHECK (head_hash ~ '^[0-9a-f]{{64}}$'),
        tombstone_seq bigint NOT NULL, tombstone_hash {HASH.format(col="tombstone_hash")},
        migrated_at {TS} NOT NULL, {RECORDED},
        PRIMARY KEY (target_table, stream),
        CHECK ((records = 0) = (head_seq IS NULL) AND (head_seq IS NULL) = (head_hash IS NULL)),
        CHECK (tombstone_seq = records AND (head_seq IS NULL OR head_seq = records - 1))
    )""",
    f"""CREATE TABLE tia.alerts (
        alert_id uuid PRIMARY KEY, dedup_key text NOT NULL, severity text NOT NULL, code text NOT NULL,
        raised_at {TS} NOT NULL, {PAYLOAD}, {RECORDED}
    )""",
    "CREATE INDEX alerts_dedup ON tia.alerts (dedup_key, raised_at DESC)",
    # --- compte et marché (métadonnées ; les séries vont en Parquet) ------------------------------------------------
    f"""CREATE TABLE tia.account_snapshots (
        snapshot_id uuid PRIMARY KEY, account_ref text NOT NULL, {DEMO}, captured_at {TS} NOT NULL,
        {ORIGIN}, {PAYLOAD}, {RECORDED}
    )""",
    "CREATE INDEX account_snapshots_latest ON tia.account_snapshots (account_ref, captured_at DESC)",
    f"""CREATE TABLE tia.symbol_specs (
        account_ref text NOT NULL, symbol text NOT NULL, captured_at {TS} NOT NULL, {PAYLOAD}, {RECORDED},
        PRIMARY KEY (account_ref, symbol, captured_at)
    )""",
    f"""CREATE TABLE tia.server_clock (
        account_ref text NOT NULL, measured_at_utc {TS} NOT NULL, offset_seconds integer NOT NULL, {RECORDED},
        PRIMARY KEY (account_ref, measured_at_utc)
    )""",
    f"""CREATE TABLE tia.calendar_events (
        value_id bigint NOT NULL, captured_at {TS} NOT NULL, event_time_utc {TS} NOT NULL, currency text NOT NULL,
        importance text NOT NULL, {PAYLOAD}, {RECORDED},
        PRIMARY KEY (value_id, captured_at)
    )""",
    f"""CREATE TABLE tia.margin_cache (
        account_ref text NOT NULL, symbol text NOT NULL, side text NOT NULL, computed_at {TS} NOT NULL,
        margin_per_lot numeric NOT NULL CHECK (margin_per_lot >= 0), price numeric NOT NULL CHECK (price > 0),
        {RECORDED},
        PRIMARY KEY (account_ref, symbol, side, computed_at)
    )""",
    # --- expériences A, B, C et coûts ---------------------------------------------------------------------------------
    f"""CREATE TABLE tia.experiment_campaigns (
        campaign_id text NOT NULL, version integer NOT NULL CHECK (version >= 1), mode text NOT NULL,
        starts_at {TS} NOT NULL, ends_at {TS}, {ORIGIN}, {PAYLOAD}, {RECORDED},
        PRIMARY KEY (campaign_id, version)
    )""",
    f"""CREATE TABLE tia.experiment_participants (
        campaign_id text NOT NULL, version integer NOT NULL, participant_id text NOT NULL, approach text NOT NULL,
        account_ref text NOT NULL, mandate_id text NOT NULL, mandate_version integer NOT NULL, {RECORDED},
        PRIMARY KEY (campaign_id, version, participant_id),
        UNIQUE (campaign_id, version, account_ref),
        UNIQUE (campaign_id, version, mandate_id),
        FOREIGN KEY (campaign_id, version) REFERENCES tia.experiment_campaigns (campaign_id, version)
    )""",
    f"""CREATE TABLE tia.experiment_results (
        experiment_id text NOT NULL, campaign_id text NOT NULL, account_ref text NOT NULL, mandate_id text NOT NULL,
        {ORIGIN}, {PAYLOAD}, {RECORDED},
        PRIMARY KEY (experiment_id, campaign_id, payload_sha256)
    )""",
    f"""CREATE TABLE tia.costs (
        cost_id uuid PRIMARY KEY, scope text NOT NULL, experiment_id text, category text NOT NULL,
        period_start {TS} NOT NULL, period_end {TS} NOT NULL, amount_usd numeric NOT NULL, {PAYLOAD}, {RECORDED},
        CHECK ((scope = 'EXPERIMENT') = (experiment_id IS NOT NULL)),
        CHECK (period_end >= period_start)
    )""",
    f"""CREATE TABLE tia.portfolio_reports (
        report_id uuid PRIMARY KEY, generated_at {TS} NOT NULL, period_start {TS} NOT NULL, period_end {TS} NOT NULL,
        {PAYLOAD}, {RECORDED}
    )""",
    # --- exploitation : files et état des services --------------------------------------------------------------------
    """CREATE TABLE tia.queue_acl (
        queue text NOT NULL, role text NOT NULL, can_produce boolean NOT NULL, can_consume boolean NOT NULL,
        PRIMARY KEY (queue, role)
    )""",
    f"""CREATE TABLE tia.queue_messages (
        message_id bigserial PRIMARY KEY,
        queue text NOT NULL CHECK (queue ~ '^[a-z][a-z0-9._-]{{2,60}}$'),
        dedup_key text NOT NULL CHECK (length(dedup_key) BETWEEN 1 AND 200),
        body_json text NOT NULL,
        producer text NOT NULL DEFAULT current_user,
        status text NOT NULL DEFAULT 'ready' CHECK (status IN ('ready', 'claimed', 'done', 'dead')),
        attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        max_attempts integer NOT NULL DEFAULT 5 CHECK (max_attempts BETWEEN 1 AND 100),
        available_at {TS} NOT NULL DEFAULT now(),
        claimed_by text, lease_until {TS}, done_at {TS}, last_error text,
        created_at {TS} NOT NULL DEFAULT now(),
        UNIQUE (queue, dedup_key),
        CHECK ((status = 'claimed') = (lease_until IS NOT NULL))
    )""",
    "CREATE INDEX queue_ready ON tia.queue_messages (queue, available_at, message_id) WHERE status = 'ready'",
    "CREATE INDEX queue_claimed ON tia.queue_messages (queue, lease_until) WHERE status = 'claimed'",
    f"""CREATE TABLE tia.service_states (
        service text PRIMARY KEY, status text NOT NULL, heartbeat_at {TS} NOT NULL, detail text NOT NULL DEFAULT '',
        version bigint NOT NULL DEFAULT 0
    )""",
)

LAB_DDL: tuple[str, ...] = tuple(
    f"""CREATE TABLE lab.{name} (
        item_id text PRIMARY KEY, {ORIGIN}, {PAYLOAD}, {RECORDED}
    )"""
    for name in r.LAB_TABLES
)


def _roles() -> Iterable[str]:
    yield r.OWNER_ROLE
    yield from r.SERVICE_ROLES


def upgrade() -> None:
    for role in _roles():  # rôles de grappe : créés s'ils manquent, jamais supprimés par une migration de base
        op.execute(
            f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN "  # noqa: S608 - constantes du module roles
            f"CREATE ROLE {role} NOLOGIN; END IF; END $$"
        )
    op.execute(f"GRANT {r.OWNER_ROLE} TO current_user")
    op.execute(f"CREATE SCHEMA tia AUTHORIZATION {r.OWNER_ROLE}")
    op.execute(f"CREATE SCHEMA lab AUTHORIZATION {r.OWNER_ROLE}")
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute("REVOKE ALL ON SCHEMA tia, lab FROM PUBLIC")
    # ordre : kill_switch_commands avant management_commands (clé étrangère)
    first = [ddl for ddl in TABLES if ddl.startswith("CREATE TABLE tia.kill_switch_commands ")]
    for ddl in first + [ddl for ddl in TABLES if ddl not in first]:
        op.execute(ddl)
    for ddl in LAB_DDL:
        op.execute(ddl)
    op.execute(
        """CREATE FUNCTION tia.forbid_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'table % en ajout seul : % refusé', TG_TABLE_NAME, TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END $$"""
    )
    for table in r.APPEND_ONLY:
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON tia.{table} "
            "FOR EACH ROW EXECUTE FUNCTION tia.forbid_change()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON tia.{table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION tia.forbid_change()"
        )
    # --- droits -------------------------------------------------------------------------------------------------------
    services = ", ".join(r.SERVICE_ROLES)
    op.execute(f"GRANT USAGE ON SCHEMA tia TO {services}")
    op.execute("GRANT USAGE ON SCHEMA lab TO tia_lab, tia_ops, tia_ui, tia_agent")
    for table in r.ALL_TABLES:
        op.execute(f"GRANT SELECT ON tia.{table} TO {', '.join(r.select_roles(table))}")
    for table, writers in r.INSERT_GRANTS.items():
        op.execute(f"GRANT INSERT ON tia.{table} TO {', '.join(writers)}")
    for table, columns in r.UPDATE_COLUMNS.items():
        op.execute(f"GRANT UPDATE ({', '.join(columns)}) ON tia.{table} TO {', '.join(r.INSERT_GRANTS[table])}")
    queue_writers = ", ".join(r.INSERT_GRANTS["queue_messages"])
    op.execute(f"GRANT USAGE ON SEQUENCE tia.queue_messages_message_id_seq TO {queue_writers}")
    op.execute("GRANT USAGE ON SEQUENCE tia.kill_switch_states_state_seq_seq TO tia_control")
    for table in r.LAB_TABLES:
        op.execute(f"GRANT SELECT, INSERT ON lab.{table} TO tia_lab")
        op.execute(f"GRANT SELECT ON lab.{table} TO tia_ops, tia_ui, tia_agent")
    # --- files : qui produit, qui consomme (sécurité au niveau des lignes) -----------------------------------------
    for queue, (producers, consumers) in r.QUEUES.items():
        for role in sorted(set(producers) | set(consumers)):
            op.execute(
                "INSERT INTO tia.queue_acl (queue, role, can_produce, can_consume) VALUES "  # noqa: S608 - constantes du module roles
                f"('{queue}', '{role}', {role in producers}, {role in consumers})"
            )
    op.execute("ALTER TABLE tia.queue_messages ENABLE ROW LEVEL SECURITY")
    acl = "SELECT 1 FROM tia.queue_acl a WHERE a.queue = queue_messages.queue AND a.role = current_user"
    op.execute(
        "CREATE POLICY produce ON tia.queue_messages FOR INSERT "
        "WITH CHECK (producer = current_user AND status = 'ready' AND attempts = 0 "
        f"AND EXISTS ({acl} AND a.can_produce))"
    )
    op.execute(
        f"CREATE POLICY see ON tia.queue_messages FOR SELECT USING "
        f"(EXISTS ({acl} AND (a.can_consume OR a.can_produce)))"
    )
    op.execute(
        f"CREATE POLICY consume ON tia.queue_messages FOR UPDATE USING (EXISTS ({acl} AND a.can_consume)) "
        f"WITH CHECK (EXISTS ({acl} AND a.can_consume))"
    )
    op.execute("ALTER TABLE tia.service_states ENABLE ROW LEVEL SECURITY")
    op.execute("CREATE POLICY own_row ON tia.service_states FOR ALL USING (service = current_user) "
               "WITH CHECK (service = current_user)")  # fmt: skip
    op.execute("CREATE POLICY read_all ON tia.service_states FOR SELECT USING (true)")
    op.execute("RESET ROLE")


def downgrade() -> None:
    # Les déclencheurs refusent TRUNCATE et DELETE, pas DROP : la descente supprime les schémas, jamais les rôles.
    op.execute("DROP SCHEMA lab CASCADE")
    op.execute("DROP SCHEMA tia CASCADE")
