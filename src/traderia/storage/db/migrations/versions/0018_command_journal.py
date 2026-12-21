"""Journal durable des commandes (jalon 1.7.3, chantier 1) : l'état de chaque commande survit à un redémarrage.

Testée **seulement** sur les bases jetables autorisées ; jamais appliquée à une base persistante.

- ``tia.command_transitions`` : une ligne par changement d'état, en ajout seul. La clé ``(command_id, seq)`` ne laisse
  passer qu'un écrivain par état ; la clé étrangère de la table vers elle-même refuse un trou et un faux état de départ.
- ``tia.command_journal_heads`` : le dernier numéro de chaque commande, écrit avec la ligne, dans la même transaction.
  Une suite ``1..n`` ne montre pas, seule, que sa fin manque : la tête le montre. Une commande dont les lignes ont
  disparu ne se lit donc jamais ``PENDING``.
- ``tia.move_command`` : seule voie d'écriture. Elle compare l'état lu et écrit en une instruction, sous le bail du
  compte.
  - **Écriture retentée** : ``transition_id`` identifie le passage voulu. Le même identifiant rend le même numéro sans
    rien ajouter ; avec un autre contenu, il est refusé.
  - **Bail** : seul le détenteur courant écrit. Vers ``SENDING``, son battement doit aussi être frais.
  - **Échéance** : rien ne part à ``expires_at`` ; rien n'expire avant.
  - **Journal incertain** : un ordre d'entrée ne part pas tant qu'une autre commande du compte est en cours d'envoi,
    d'issue inconnue ou abîmée, ni tant qu'une autre entrée du compte est échue sans que sa fin soit écrite. Le
    contrôle refuse déjà de signer dans ce cas ; l'envoi ne relit pas le contrôle, il relit cette règle. Un verrou par
    compte range les entrées simultanées. Une sortie ne lit pas cette règle et ne prend pas ce verrou : une sortie qui
    part au même instant, pas encore validée, n'est donc pas vue par l'entrée.
  - **Heures** : celles du connecteur. Une heure reculée refuse une entrée ; elle ne retient jamais une sortie, ni une
    issue : l'heure est remontée et la ligne le dit (``clock_stepped_back``). Aucune règle ne lit ``recorded_at``.
- ``tia.command_states`` : le dernier état de chaque commande, sans contenu signé. L'état est absent (``NULL``) si la
  tête et la dernière ligne ne disent pas la même chose. Elle lit les tables de commandes : elle est donc réservée aux
  deux lecteurs de l'identité des comptes (0014).
- Droits : ``EXECUTE`` à ``tia_exec`` seul ; lecture selon ``roles.COMMAND_JOURNAL_READERS`` ; aucun droit direct
  d'écriture. Les droits effectifs sont comparés à la fin de la montée.

**Limite du bail.** La fonction vérifie que l'appelant connaît le détenteur courant, pas qu'il l'est. La protection
vient de ce que seul le connecteur détient ``tia_exec``.

**Délais.** L'appelant fixe ``lock_timeout`` et ``statement_timeout``. Ils bornent son attente, jamais la durée pendant
laquelle une autre transaction détient un verrou.

Descente refusée si une ligne existe, sans valeur dans le message.

Revision ID: 0018
Revises: 0017
"""

from __future__ import annotations

from alembic import op

from traderia.storage.db import roles as r

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

SEARCH_PATH = r.COMMAND_JOURNAL_FUNCTION_SEARCH_PATH
LEASE_STALE_SECONDS = r.COMMAND_JOURNAL_LEASE_STALE_SECONDS
TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")


def _texts(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


COUPLES = _texts(tuple(f"{before}>{after}" for before, after in r.COMMAND_TRANSITIONS))

TABLES = (
    f"""CREATE TABLE tia.command_transitions (
    command_id uuid NOT NULL REFERENCES tia.commands (command_id),
    seq integer NOT NULL CHECK (seq >= 1),
    prev_seq integer GENERATED ALWAYS AS (NULLIF(seq, 1) - 1) STORED,
    transition_id uuid NOT NULL UNIQUE,
    account_ref text NOT NULL CHECK (length(account_ref) BETWEEN 1 AND 40),
    before_status text NOT NULL,
    after_status text NOT NULL,
    reason text NOT NULL CHECK (length(reason) BETWEEN 1 AND 500),
    noted_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    window_start bigint,
    tickets_before bigint[],
    process_id uuid NOT NULL,
    generation bigint NOT NULL CHECK (generation > 0),
    data_origin text NOT NULL CHECK (data_origin IN ('XM_DEMO', 'SIMULATED')),
    clock_stepped_back boolean NOT NULL DEFAULT false,
    PRIMARY KEY (command_id, seq),
    UNIQUE (command_id, seq, after_status),
    CONSTRAINT command_transitions_chain FOREIGN KEY (command_id, prev_seq, before_status)
        REFERENCES tia.command_transitions (command_id, seq, after_status),
    CONSTRAINT command_transitions_first CHECK ((seq = 1) = (before_status = 'PENDING')),
    CONSTRAINT command_transitions_couples CHECK ((before_status || '>' || after_status) IN ({COUPLES})),
    CONSTRAINT command_transitions_window CHECK (
        after_status = 'SENDING' OR (window_start IS NULL AND tickets_before IS NULL))
)""",
    "CREATE INDEX command_transitions_first_of_account ON tia.command_transitions (account_ref) WHERE seq = 1",
    """CREATE TABLE tia.command_journal_heads (
    command_id uuid PRIMARY KEY REFERENCES tia.commands (command_id),
    account_ref text NOT NULL CHECK (length(account_ref) BETWEEN 1 AND 40),
    last_seq integer NOT NULL CHECK (last_seq >= 1)
)""",
    "CREATE INDEX command_journal_heads_account ON tia.command_journal_heads (account_ref)",
)

# Même règle que la garde de la 0003, sur la colonne de la table (qui n'a pas de ``payload``).
ENVIRONMENT_GUARD = """CREATE FUNCTION tia.command_transitions_environment() RETURNS trigger LANGUAGE plpgsql
    SET search_path = {SEARCH_PATH} AS $$
    DECLARE
        environment text := tia.environment_kind();
    BEGIN
        IF environment IS NULL
                OR (environment = 'OPERATIONAL' AND NEW.data_origin <> 'XM_DEMO')
                OR (environment = 'SIMULATION' AND NEW.data_origin <> 'SIMULATED') THEN
            RAISE EXCEPTION 'provenance % refusée dans tia.command_transitions (base %)', NEW.data_origin,
                coalesce(environment, 'sans type') USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$""".replace("{SEARCH_PATH}", SEARCH_PATH)

# Une tête n'avance que d'un cran, vers une ligne qui existe.
HEAD_GUARD = """CREATE FUNCTION tia.command_journal_heads_follow() RETURNS trigger LANGUAGE plpgsql
    SET search_path = {SEARCH_PATH} AS $$
    BEGIN
        IF (TG_OP = 'INSERT' AND NEW.last_seq <> 1)
                OR (TG_OP = 'UPDATE' AND (NEW.last_seq <> OLD.last_seq + 1 OR NEW.command_id <> OLD.command_id
                    OR NEW.account_ref <> OLD.account_ref))
                OR NOT EXISTS (SELECT 1 FROM tia.command_transitions AS t WHERE t.command_id = NEW.command_id
                    AND t.seq = NEW.last_seq AND t.account_ref = NEW.account_ref) THEN
            RAISE EXCEPTION 'tia.command_journal_heads : la tête suit la dernière ligne écrite (% refusé)', TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END $$""".replace("{SEARCH_PATH}", SEARCH_PATH)


def _refuse(refusal: str, message: str) -> str:
    return f"RAISE EXCEPTION '{message}' USING ERRCODE = '{r.COMMAND_JOURNAL_REFUSALS[refusal]}'"


MOVE = f"""CREATE FUNCTION tia.move_command(p_transition_id uuid, p_command_id uuid, p_before text, p_after text,
    p_reason text, p_noted_at timestamptz, p_window_start bigint, p_tickets_before bigint[], p_process_id uuid,
    p_generation bigint)
    RETURNS TABLE (moved_seq integer, moved_recorded_at timestamptz)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = {SEARCH_PATH} AS $$
    DECLARE
        wanted record;
        lease tia.connector_leases%ROWTYPE;
        seen record;
        known tia.command_transitions%ROWTYPE;
        entry_leaves boolean;
        why text := left(coalesce(nullif(btrim(p_reason), ''), 'motif absent'), 500);
        noted timestamptz := p_noted_at;
        earliest timestamptz;
    BEGIN
        IF current_setting('transaction_isolation') <> 'read committed' THEN
            RAISE EXCEPTION 'tia.move_command : READ COMMITTED exigé' USING ERRCODE = 'invalid_transaction_state';
        END IF;
        PERFORM set_config('synchronous_commit', 'on', true);

        SELECT c.kind, c.account_ref, c.created_at, c.expires_at INTO wanted FROM (
            SELECT o.command_id, o.kind, o.account_ref, o.created_at, o.expires_at FROM tia.order_commands AS o
            UNION ALL
            SELECT m.command_id, m.kind, m.account_ref, m.created_at, m.expires_at FROM tia.management_commands AS m
        ) AS c WHERE c.command_id = p_command_id;
        IF NOT FOUND THEN
            {_refuse("UNKNOWN_COMMAND", "commande absente de la base")};
        END IF;

        -- Les entrées d'un compte partent une par une. Le verrou se prend avant le bail : une entrée qui attend son
        -- tour ne retient ni une sortie, ni le battement du bail.
        entry_leaves := wanted.kind = 'order' AND p_after = 'SENDING';
        IF entry_leaves THEN
            PERFORM pg_advisory_xact_lock(hashtextextended('command:entry:' || wanted.account_ref, 0));
        END IF;

        SELECT * INTO lease FROM tia.connector_leases AS l WHERE l.account_ref = wanted.account_ref FOR SHARE;
        IF NOT FOUND OR lease.process_id IS DISTINCT FROM p_process_id
                OR lease.generation IS DISTINCT FROM p_generation THEN
            {_refuse("LEASE_NOT_HELD", "bail du compte non détenu par l''appelant")};
        END IF;
        IF p_after = 'SENDING'
                AND lease.heartbeat_at <= clock_timestamp() - make_interval(secs => {LEASE_STALE_SECONDS}) THEN
            {_refuse("LEASE_STALE", "battement du bail périmé")};
        END IF;

        -- Une seule instruction, donc un seul instantané : si l'appel d'origine vient de valider, le passage et l'état
        -- se voient ensemble ; s'il n'a pas fini, l'insertion l'attend et le retrouve.
        SELECT k AS known_move, p.seq AS last_seq, p.after_status, p.noted_at, h.last_seq AS head_seq INTO seen
            FROM (SELECT 1) AS one
            LEFT JOIN tia.command_transitions AS k ON k.transition_id = p_transition_id
            LEFT JOIN tia.command_transitions AS p ON p.command_id = p_command_id
                AND p.seq = (SELECT max(t.seq) FROM tia.command_transitions AS t WHERE t.command_id = p_command_id)
            LEFT JOIN tia.command_journal_heads AS h ON h.command_id = p_command_id;
        known := seen.known_move;
        IF known.transition_id IS NOT NULL THEN
            IF tia.command_transition_repeats(known, p_command_id, p_before, p_after, why, p_noted_at) THEN
                RETURN QUERY SELECT known.seq, known.recorded_at;
                RETURN;
            END IF;
            {_refuse("TRANSITION_REUSED", "identifiant de passage déjà écrit avec un autre contenu")};
        END IF;

        IF seen.last_seq IS DISTINCT FROM seen.head_seq THEN
            {_refuse("STATE_CHANGED", "état de la commande changé depuis sa lecture, ou suite abîmée")};
        END IF;
        IF coalesce(seen.after_status, 'PENDING') IS DISTINCT FROM p_before THEN
            {_refuse("STATE_CHANGED", "état de la commande changé")};
        END IF;

        IF entry_leaves AND (
            EXISTS (
                SELECT 1 FROM tia.command_journal_heads AS h
                LEFT JOIN tia.command_transitions AS t ON t.command_id = h.command_id AND t.seq = h.last_seq
                WHERE h.account_ref = wanted.account_ref AND h.command_id <> p_command_id
                    AND (t.command_id IS NULL OR t.after_status IN ('SENDING', 'UNKNOWN')))
            OR EXISTS (
                SELECT 1 FROM tia.command_transitions AS t
                WHERE t.account_ref = wanted.account_ref AND t.seq = 1 AND t.command_id <> p_command_id
                    AND NOT EXISTS (SELECT 1 FROM tia.command_journal_heads AS h WHERE h.command_id = t.command_id))
            OR EXISTS (
                SELECT 1 FROM tia.order_commands AS o
                WHERE o.account_ref = wanted.account_ref AND o.command_id <> p_command_id
                    AND o.expires_at <= p_noted_at
                    AND NOT EXISTS (SELECT 1 FROM tia.command_journal_heads AS h WHERE h.command_id = o.command_id))
        ) THEN
            {_refuse("JOURNAL_UNCERTAIN", "une autre commande du compte est sans issue certaine ou échue")};
        END IF;

        IF p_before = 'PENDING' AND p_after = 'SENDING' AND p_noted_at >= wanted.expires_at THEN
            {_refuse("EXPIRED", "commande échue")};
        END IF;
        IF p_after = 'EXPIRED' AND p_noted_at < wanted.expires_at THEN
            {_refuse("NOT_YET_EXPIRED", "commande non échue")};
        END IF;
        earliest := coalesce(seen.noted_at, wanted.created_at);
        IF p_noted_at < earliest THEN
            IF entry_leaves THEN
                {_refuse("CLOCK_BEFORE_COMMAND", "heure antérieure à la création de la commande")};
            END IF;
            noted := earliest;
        END IF;

        BEGIN
            INSERT INTO tia.command_transitions AS t (command_id, seq, transition_id, account_ref, before_status,
                    after_status, reason, noted_at, window_start, tickets_before, process_id, generation, data_origin,
                    clock_stepped_back)
                VALUES (p_command_id, coalesce(seen.last_seq, 0) + 1, p_transition_id, wanted.account_ref, p_before,
                    p_after, why, noted, p_window_start, p_tickets_before, p_process_id, p_generation,
                    CASE tia.environment_kind() WHEN 'SIMULATION' THEN 'SIMULATED'
                        WHEN 'OPERATIONAL' THEN 'XM_DEMO' END,
                    noted > p_noted_at)
                RETURNING t.* INTO known;
            IF seen.head_seq IS NULL THEN
                INSERT INTO tia.command_journal_heads (command_id, account_ref, last_seq)
                    VALUES (p_command_id, wanted.account_ref, known.seq);
            ELSE
                UPDATE tia.command_journal_heads AS h SET last_seq = known.seq WHERE h.command_id = p_command_id;
            END IF;
        EXCEPTION WHEN unique_violation THEN
            -- Une autre transaction vient de valider ce passage ou un autre : l'instruction suivante la voit.
            SELECT * INTO known FROM tia.command_transitions AS t WHERE t.transition_id = p_transition_id;
            IF NOT FOUND THEN
                {_refuse("STATE_CHANGED", "état de la commande changé")};
            END IF;
            IF NOT tia.command_transition_repeats(known, p_command_id, p_before, p_after, why, p_noted_at) THEN
                {_refuse("TRANSITION_REUSED", "identifiant de passage déjà écrit avec un autre contenu")};
            END IF;
        END;
        RETURN QUERY SELECT known.seq, known.recorded_at;
    END $$"""  # noqa: S608 - constantes de roles

# Même passage voulu. L'heure écrite peut avoir été remontée : l'heure reçue est alors plus ancienne.
REPEATS = """CREATE FUNCTION tia.command_transition_repeats(known tia.command_transitions, p_command_id uuid,
    p_before text, p_after text, p_reason text, p_noted_at timestamptz)
    RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path = {SEARCH_PATH} AS $$
    SELECT coalesce(known.command_id = p_command_id AND known.before_status = p_before
        AND known.after_status = p_after AND known.reason = p_reason
        AND CASE WHEN known.clock_stepped_back THEN p_noted_at < known.noted_at
                 ELSE p_noted_at = known.noted_at END, false)
    $$""".replace("{SEARCH_PATH}", SEARCH_PATH)

VIEW = f"""CREATE VIEW tia.{r.COMMAND_STATES_VIEW} WITH (security_barrier = true) AS
    SELECT c.command_id, c.kind, c.account_ref,
           coalesce(t.data_origin, (SELECT CASE e.kind WHEN 'SIMULATION' THEN 'SIMULATED' ELSE 'XM_DEMO' END
                                    FROM tia.environment AS e)) AS data_origin,
           c.created_at, c.expires_at,
           coalesce(t.seq, 0) AS seq,
           CASE WHEN t.seq IS NOT DISTINCT FROM h.last_seq THEN coalesce(t.after_status, 'PENDING') END AS status,
           t.reason, t.noted_at,
           coalesce(t.clock_stepped_back, false) AS clock_stepped_back
    FROM (
        SELECT command_id, kind, account_ref, created_at, expires_at FROM tia.order_commands
        UNION ALL
        SELECT command_id, kind, account_ref, created_at, expires_at FROM tia.management_commands
    ) AS c
    LEFT JOIN tia.command_journal_heads AS h ON h.command_id = c.command_id
    LEFT JOIN LATERAL (
        SELECT s.* FROM tia.command_transitions AS s WHERE s.command_id = c.command_id ORDER BY s.seq DESC LIMIT 1
    ) AS t ON true"""  # noqa: S608 - constantes de roles

REFUSE_DOWNGRADE = """DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM tia.command_transitions) OR EXISTS (SELECT 1 FROM tia.command_journal_heads) THEN
            RAISE EXCEPTION 'descente refusée : le journal des commandes contient des lignes'
                USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
    END $$"""


def _rights_guard() -> str:
    """Annule la montée si un rôle a un droit effectif (direct, par ``PUBLIC`` ou par appartenance) hors de la liste,
    ou si un lecteur prévu ne lit pas. Le message nomme le rôle, le droit et l'objet."""
    allowed = ", ".join(
        f"('{relation}', '{role}')" for relation, roles in r.COMMAND_JOURNAL_READERS.items() for role in roles
    )
    relations = _texts(tuple(r.COMMAND_JOURNAL_READERS))
    callers = _texts(tuple(role for roles in r.COMMAND_JOURNAL_FUNCTION_GRANTS.values() for role in roles))
    (signature,) = r.COMMAND_JOURNAL_FUNCTION_GRANTS
    return f"""DO $$ DECLARE deviations text; BEGIN
    WITH others AS (
        SELECT oid, rolname::text AS name FROM pg_roles
        WHERE NOT rolsuper AND rolname <> '{r.OWNER_ROLE}' AND rolname NOT LIKE 'pg\\_%'
    ), allowed (relation, role) AS (VALUES {allowed}
    ), found AS (
        SELECT format('%s %s %s', o.name, p.priv, t.rel) AS d
        FROM others AS o CROSS JOIN unnest(ARRAY[{relations}]) AS t(rel)
            CROSS JOIN unnest(ARRAY[{_texts(TABLE_PRIVILEGES)}]) AS p(priv)
        WHERE has_table_privilege(o.oid, 'tia.' || t.rel, p.priv) <> (p.priv = 'SELECT' AND EXISTS (
            SELECT 1 FROM allowed AS a WHERE a.relation = t.rel AND a.role = o.name))
        UNION ALL
        SELECT 'PUBLIC ' || c.relname FROM pg_class AS c
        WHERE c.oid IN (SELECT ('tia.' || rel)::regclass FROM unnest(ARRAY[{relations}]) AS t(rel))
            AND EXISTS (SELECT 1 FROM aclexplode(c.relacl) AS a WHERE a.grantee = 0)
        UNION ALL
        SELECT format('%s EXECUTE move_command', o.name) FROM others AS o
        WHERE has_function_privilege(o.oid, 'tia.{signature}', 'EXECUTE') <> (o.name IN ({callers}))
        UNION ALL
        SELECT 'PUBLIC EXECUTE ' || p.proname FROM pg_proc AS p
        WHERE p.pronamespace = 'tia'::regnamespace AND p.proname = ANY (ARRAY[{_texts(r.COMMAND_JOURNAL_FUNCTIONS)}])
            AND (p.proacl IS NULL OR EXISTS (SELECT 1 FROM aclexplode(p.proacl) AS a WHERE a.grantee = 0))
    )
    SELECT string_agg(d, ', ' ORDER BY d) INTO deviations FROM found;
    IF deviations IS NOT NULL THEN
        RAISE EXCEPTION 'droits du journal des commandes différents de la liste : %', deviations
            USING ERRCODE = 'insufficient_privilege';
    END IF;
END $$"""  # noqa: S608 - constantes de roles


def upgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for statement in TABLES:
        op.execute(statement)
    op.execute(ENVIRONMENT_GUARD)
    op.execute(HEAD_GUARD)
    op.execute(
        "CREATE TRIGGER command_transitions_environment BEFORE INSERT ON tia.command_transitions "
        "FOR EACH ROW EXECUTE FUNCTION tia.command_transitions_environment()"
    )
    op.execute(
        "CREATE TRIGGER command_transitions_append_only BEFORE UPDATE OR DELETE ON tia.command_transitions "
        "FOR EACH ROW EXECUTE FUNCTION tia.forbid_change()"
    )
    op.execute(
        "CREATE TRIGGER command_journal_heads_follow BEFORE INSERT OR UPDATE ON tia.command_journal_heads "
        "FOR EACH ROW EXECUTE FUNCTION tia.command_journal_heads_follow()"
    )
    op.execute(
        "CREATE TRIGGER command_journal_heads_no_delete BEFORE DELETE ON tia.command_journal_heads "
        "FOR EACH ROW EXECUTE FUNCTION tia.forbid_change()"
    )
    for table in ("command_transitions", "command_journal_heads"):
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON tia.{table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION tia.forbid_change()"
        )
    op.execute(REPEATS)
    op.execute(MOVE)
    op.execute(VIEW)
    for signature in r.COMMAND_JOURNAL_INTERNAL_FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION tia.{signature} FROM PUBLIC")
    for signature, grantees in r.COMMAND_JOURNAL_FUNCTION_GRANTS.items():
        op.execute(f"REVOKE ALL ON FUNCTION tia.{signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION tia.{signature} TO {', '.join(grantees)}")
    for relation, readers in r.COMMAND_JOURNAL_READERS.items():
        op.execute(f"REVOKE ALL ON tia.{relation} FROM PUBLIC")
        op.execute(f"GRANT SELECT ON tia.{relation} TO {', '.join(readers)}")
    op.execute(_rights_guard())
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute("LOCK TABLE tia.command_transitions, tia.command_journal_heads IN SHARE MODE")
    op.execute(REFUSE_DOWNGRADE)
    op.execute(f"DROP VIEW tia.{r.COMMAND_STATES_VIEW}")
    for signature in r.COMMAND_JOURNAL_FUNCTION_GRANTS:
        op.execute(f"DROP FUNCTION tia.{signature}")
    for signature in r.COMMAND_JOURNAL_INTERNAL_FUNCTIONS[:1]:  # elle prend une ligne de la table en paramètre
        op.execute(f"DROP FUNCTION tia.{signature}")
    op.execute("DROP TABLE tia.command_journal_heads")
    op.execute("DROP TABLE tia.command_transitions")
    for signature in r.COMMAND_JOURNAL_INTERNAL_FUNCTIONS[1:]:  # déclencheurs, partis avec leurs tables
        op.execute(f"DROP FUNCTION tia.{signature}")
    op.execute("RESET ROLE")
