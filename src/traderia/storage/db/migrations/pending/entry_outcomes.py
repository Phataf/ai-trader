"""Preuve d'audit des intentions d'entrée : aucune ouverture sans audit, aucun refus sans trace.

**En attente** : Alembic ne lit que ``versions/``. Le numéro et ``down_revision`` se donnent à l'arrivée ; le fichier
passe alors dans ``versions/``. Pour la CI et DEV-SIM seulement, jamais pour la base du propriétaire.

- ``tia.entry_outcomes`` : une issue par intention d'entrée, en ajout seul, avec le rang et l'empreinte de l'événement
  d'audit qui la prouve.
- ``tia.record_entry_outcome`` : seule voie d'écriture. Elle vérifie que l'événement existe, parle de cette intention,
  de ce compte et de cette issue. Elle verrouille la ligne de l'intention : une ouverture en cours d'écriture la fait
  attendre, puis se voit. Une issue ne change jamais ; la même, réécrite, ne fait rien.
- ``tia.move_command`` : deux conditions de plus pour une entrée qui part. Sa propre issue ``ISSUED`` est en base, et
  aucune intention du compte n'est échue sans issue ni commande. Une sortie ne lit aucune des deux. Le corps est celui
  de la migration précédente, à ces deux conditions près (``tests/unit/test_entry_outcomes_migration.py``). Elles
  viennent en dernier : après la recherche d'un passage déjà écrit, et après tout autre refus.

``audit_hash`` est l'empreinte de l'événement (``body ->> 'hash'``), que l'audit calcule sur son contenu.

Descente refusée si une ligne existe ; sinon elle remet le corps précédent, à l'identique.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

from alembic import op

from traderia.storage.db import roles as r

revision = "entry_outcomes"
down_revision = "a_donner_a_l_arrivee"
branch_labels = None
depends_on = None

FORMER = "0018_command_journal.py"  # dernière migration qui écrit ``tia.move_command`` ; à relire à l'arrivée
SEARCH_PATH = r.COMMAND_JOURNAL_FUNCTION_SEARCH_PATH
TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")


def _former_move() -> str:
    path = Path(__file__).resolve().parents[1] / "versions" / FORMER
    spec = importlib.util.spec_from_file_location("migration_precedente", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"migration précédente illisible : {FORMER}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return _once(str(module.MOVE), "CREATE FUNCTION tia.move_command(", "CREATE OR REPLACE FUNCTION tia.move_command(")


def _once(body: str, found: str, given: str) -> str:
    """Remplace un passage présent **une seule fois** : un corps qui a changé arrête la migration."""
    if body.count(found) != 1:
        raise RuntimeError("corps de tia.move_command inattendu")
    return body.replace(found, given)


def _refuse(codes: str, message: str) -> str:
    return f"RAISE EXCEPTION '{message}' USING ERRCODE = '{codes}'"


def _move(refusal: str, message: str) -> str:
    return _refuse(r.COMMAND_JOURNAL_REFUSALS[refusal], message)


def _outcome(refusal: str, message: str) -> str:
    return _refuse(r.ENTRY_OUTCOME_REFUSALS[refusal], message)


TABLE = """CREATE TABLE tia.entry_outcomes (
        intent_id uuid PRIMARY KEY REFERENCES tia.trade_intents (intent_id),
        account_ref text NOT NULL CHECK (length(account_ref) BETWEEN 1 AND 40),
        outcome text NOT NULL CHECK (outcome IN ('ISSUED', 'REFUSED', 'NOT_JUDGED', 'LOST')),
        command_id uuid UNIQUE REFERENCES tia.order_commands (command_id),
        audit_stream text NOT NULL,
        audit_seq bigint NOT NULL,
        audit_hash char(64) NOT NULL CHECK (audit_hash ~ '^[0-9a-f]{64}$'),
        recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        UNIQUE (audit_stream, audit_seq),
        FOREIGN KEY (audit_stream, audit_seq) REFERENCES tia.audit_events (stream, seq),
        CHECK ((outcome = 'ISSUED') = (command_id IS NOT NULL))
    )"""
INDEX = "CREATE INDEX trade_intents_account_expiry ON tia.trade_intents (account_ref, expires_at)"

_ACTIONS = " ".join(f"WHEN '{outcome}' THEN '{action}'" for outcome, action in r.ENTRY_OUTCOME_ACTIONS.items())

RECORD = f"""CREATE FUNCTION tia.record_entry_outcome(p_intent_id uuid, p_outcome text, p_command_id uuid,
    p_stream text, p_seq bigint, p_hash text)
    RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = {SEARCH_PATH} AS $$
    DECLARE
        wanted record;
        known record;
        own_command uuid;
        proof jsonb;
    BEGIN
        IF current_setting('transaction_isolation') <> 'read committed' THEN
            RAISE EXCEPTION 'tia.record_entry_outcome : READ COMMITTED exigé'
                USING ERRCODE = 'invalid_transaction_state';
        END IF;
        PERFORM set_config('synchronous_commit', 'on', true);

        -- Écrire une ouverture verrouille cette ligne par sa clé étrangère : l'une attend l'autre, puis la voit.
        SELECT i.account_ref, i.expires_at INTO wanted FROM tia.trade_intents AS i
            WHERE i.intent_id = p_intent_id FOR UPDATE;
        IF NOT FOUND THEN
            {_outcome("UNKNOWN_INTENT", "intention absente de la base")};
        END IF;

        SELECT x.outcome, x.command_id INTO known FROM tia.entry_outcomes AS x WHERE x.intent_id = p_intent_id;
        IF FOUND THEN
            IF known.outcome = p_outcome AND known.command_id IS NOT DISTINCT FROM p_command_id THEN
                RETURN false;
            END IF;
            {_outcome("OUTCOME_FIXED", "une autre issue est déjà écrite")};
        END IF;

        SELECT o.command_id INTO own_command FROM tia.order_commands AS o WHERE o.intent_id = p_intent_id;
        IF p_outcome = 'ISSUED' THEN
            IF own_command IS NULL OR own_command IS DISTINCT FROM p_command_id THEN
                {_outcome("COMMAND_MISMATCH", "commande absente, ou d''une autre intention")};
            END IF;
        ELSIF own_command IS NOT NULL THEN
            {_outcome("COMMAND_EXISTS", "une ouverture est signée pour cette intention")};
        ELSIF p_command_id IS NOT NULL THEN
            {_outcome("COMMAND_MISMATCH", "commande nommée sans ouverture")};
        END IF;

        SELECT e.body INTO proof FROM tia.audit_events AS e
            WHERE e.stream = p_stream AND e.seq = p_seq AND e.stream = '{r.ENTRY_OUTCOME_AUDIT_STREAM}';
        IF proof IS NULL
                OR (proof ->> 'hash') IS DISTINCT FROM p_hash
                OR (proof ->> 'action') IS DISTINCT FROM (CASE p_outcome {_ACTIONS} END)
                OR (proof ->> 'subject_id') IS DISTINCT FROM p_intent_id::text
                OR (proof #>> '{{payload,account_ref}}') IS DISTINCT FROM wanted.account_ref
                OR (p_outcome = 'ISSUED'
                    AND (proof #>> '{{payload,command_id}}') IS DISTINCT FROM p_command_id::text) THEN
            {_outcome("EVIDENCE_REFUSED", "l''événement d''audit ne prouve pas cette issue")};
        END IF;

        IF p_outcome = 'LOST' AND wanted.expires_at > clock_timestamp() THEN
            {_outcome("NOT_YET_EXPIRED", "intention non échue")};
        END IF;
        IF p_outcome = 'REFUSED' AND (proof #>> '{{payload,reason}}') = 'assembly' AND NOT (
            EXISTS (SELECT 1 FROM tia.risk_decisions AS d WHERE d.intent_id = p_intent_id
                AND d.decision_id::text = proof #>> '{{payload,risk_decision_id}}')
            AND EXISTS (SELECT 1 FROM tia.compliance_decisions AS d WHERE d.intent_id = p_intent_id
                AND d.decision_id::text = proof #>> '{{payload,compliance_decision_id}}')
        ) THEN
            {_outcome("DECISIONS_MISSING", "décisions du refus absentes de la base")};
        END IF;

        INSERT INTO tia.entry_outcomes (intent_id, account_ref, outcome, command_id, audit_stream, audit_seq,
                audit_hash)
            VALUES (p_intent_id, wanted.account_ref, p_outcome, p_command_id, p_stream, p_seq, p_hash);
        RETURN true;
    END $$"""  # noqa: S608 - constantes de roles

CONDITIONS = f"""
        IF entry_leaves AND NOT EXISTS (
                SELECT 1 FROM tia.entry_outcomes AS x WHERE x.command_id = p_command_id) THEN
            {_move("OPENING_NOT_AUDITED", "ouverture sans audit ni issue")};
        END IF;
        IF entry_leaves AND EXISTS (
                SELECT 1 FROM tia.trade_intents AS i
                WHERE i.account_ref = wanted.account_ref AND i.expires_at <= p_noted_at
                    AND NOT EXISTS (SELECT 1 FROM tia.entry_outcomes AS x WHERE x.intent_id = i.intent_id)
                    AND NOT EXISTS (SELECT 1 FROM tia.order_commands AS o WHERE o.intent_id = i.intent_id)) THEN
            {_move("INTENT_WITHOUT_OUTCOME", "une intention du compte est échue sans issue")};
        END IF;
"""  # noqa: S608 - constantes de roles

FORMER_MOVE = _former_move()
_WRITING = "\n        BEGIN\n            INSERT INTO tia.command_transitions AS t"
MOVE = _once(FORMER_MOVE, _WRITING, CONDITIONS + _WRITING)

REFUSE_DOWNGRADE = """DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM tia.entry_outcomes) THEN
            RAISE EXCEPTION 'descente refusée : des issues d''intentions sont écrites'
                USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
    END $$"""


def _texts(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _rights_guard() -> str:
    """Annule la montée si un rôle a un droit effectif hors de la liste, ou si un lecteur prévu ne lit pas."""
    readers = _texts(r.ENTRY_OUTCOME_READERS)
    return f"""DO $$ DECLARE deviations text; BEGIN
    WITH others AS (
        SELECT oid, rolname::text AS name FROM pg_roles
        WHERE NOT rolsuper AND rolname <> '{r.OWNER_ROLE}' AND rolname NOT LIKE 'pg\\_%'
    ), found AS (
        SELECT format('%s %s', o.name, p.priv) AS d
        FROM others AS o CROSS JOIN unnest(ARRAY[{_texts(TABLE_PRIVILEGES)}]) AS p(priv)
        WHERE has_table_privilege(o.oid, 'tia.entry_outcomes', p.priv)
            <> (p.priv = 'SELECT' AND o.name IN ({readers}))
        UNION ALL
        SELECT format('%s EXECUTE', o.name) FROM others AS o
        WHERE has_function_privilege(o.oid, 'tia.{r.ENTRY_OUTCOME_FUNCTION}', 'EXECUTE') <> (o.name = 'tia_control')
    )
    SELECT string_agg(d, ', ' ORDER BY d) INTO deviations FROM found;
    IF deviations IS NOT NULL THEN
        RAISE EXCEPTION 'droits de tia.entry_outcomes différents de la liste : %', deviations
            USING ERRCODE = 'insufficient_privilege';
    END IF;
END $$"""  # noqa: S608 - constantes de roles


def upgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute(TABLE)
    op.execute(INDEX)
    op.execute(
        "CREATE TRIGGER entry_outcomes_append_only BEFORE UPDATE OR DELETE ON tia.entry_outcomes "
        "FOR EACH ROW EXECUTE FUNCTION tia.forbid_change()"
    )
    op.execute(
        "CREATE TRIGGER entry_outcomes_no_truncate BEFORE TRUNCATE ON tia.entry_outcomes "
        "FOR EACH STATEMENT EXECUTE FUNCTION tia.forbid_change()"
    )
    op.execute(RECORD)
    op.execute(MOVE)
    op.execute(f"REVOKE ALL ON FUNCTION tia.{r.ENTRY_OUTCOME_FUNCTION} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION tia.{r.ENTRY_OUTCOME_FUNCTION} TO tia_control")
    op.execute("REVOKE ALL ON tia.entry_outcomes FROM PUBLIC")
    op.execute(f"GRANT SELECT ON tia.entry_outcomes TO {', '.join(r.ENTRY_OUTCOME_READERS)}")
    op.execute(_rights_guard())
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute("LOCK TABLE tia.entry_outcomes IN SHARE MODE")
    op.execute(REFUSE_DOWNGRADE)
    op.execute(FORMER_MOVE)
    op.execute(f"DROP FUNCTION tia.{r.ENTRY_OUTCOME_FUNCTION}")
    op.execute("DROP TABLE tia.entry_outcomes")
    op.execute("DROP INDEX tia.trade_intents_account_expiry")
    op.execute("RESET ROLE")
