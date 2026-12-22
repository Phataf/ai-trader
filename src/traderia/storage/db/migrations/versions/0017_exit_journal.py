"""Journal des sorties (chantier 1, jalon 1.7.3, lot S4 ; plan S4/S5 v1.2).

Numéro **provisoire** : la tête de ``main`` + 1 au moment de la PR. Testée **seulement** sur les bases jetables de la
CI ; jamais appliquée à une base persistante (décision S4S5 du propriétaire).

- ``tia.exit_journal_head`` : une seule ligne, le dernier numéro donné. Modifiée par la fonction seule.
- ``tia.exit_journal`` : un événement par numéro, **sans trou** : ``tia.exit_journal_append`` prend le verrou de la
  ligne de tête, donne le numéro suivant et insère dans la même transaction (aucune séquence, qui pourrait en perdre).
  ``event_id`` unique : réécrire le même événement rend son numéro sans rien ajouter ; le même identifiant avec un
  autre contenu est refusé. Le compte est en colonne et dans le corps ; la relecture refuse une discordance. Ajout
  seul pour tous (``tia.forbid_change`` sur ``UPDATE``, ``DELETE`` et ``TRUNCATE``).
- Droits : ``EXECUTE`` de la fonction à ``tia_control`` seul (``roles.EXIT_JOURNAL_FUNCTION_GRANTS``), retiré à
  ``PUBLIC`` ; ``SELECT`` des deux tables à ``roles.EXIT_JOURNAL_READERS`` ; aucun autre droit direct.

**Délais.** La fonction ne fixe aucun délai : l'appelant fixe ``lock_timeout`` (attente d'acquisition) et
``statement_timeout`` (une instruction) dans sa transaction. Ils bornent une attente ; ils ne bornent pas la durée
pendant laquelle une transaction détient le verrou de tête.

Descente refusée si un événement existe, sans valeur dans le message.

Revision ID: 0017
Revises: 0016
"""

from __future__ import annotations

from alembic import op

from traderia.storage.db import roles as r

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

SEARCH_PATH = r.EXIT_JOURNAL_FUNCTION_SEARCH_PATH
KINDS = "('ExitOpened', 'ReasonAdded', 'CommandIssued', 'ExitDone')"

TABLES = (
    """CREATE TABLE tia.exit_journal_head (
    id smallint PRIMARY KEY CHECK (id = 1),
    last_seq bigint NOT NULL CHECK (last_seq >= 0)
)""",
    "INSERT INTO tia.exit_journal_head (id, last_seq) VALUES (1, 0)",
    f"""CREATE TABLE tia.exit_journal (
    seq bigint PRIMARY KEY CHECK (seq >= 1),
    event_id uuid NOT NULL UNIQUE,
    account_ref text NOT NULL CHECK (length(account_ref) BETWEEN 1 AND 64),
    kind text NOT NULL CHECK (kind IN {KINDS}),
    body jsonb NOT NULL CHECK (jsonb_typeof(body) = 'object'),
    written_at timestamptz NOT NULL DEFAULT clock_timestamp()
)""",
)

APPEND = """CREATE FUNCTION tia.exit_journal_append(p_event_id uuid, p_account_ref text, p_kind text, p_body jsonb)
    RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = {SEARCH_PATH} AS $$
    DECLARE
        head_seq bigint;
        existing record;
    BEGIN
        SELECT last_seq INTO STRICT head_seq FROM tia.exit_journal_head WHERE id = 1 FOR UPDATE;
        SELECT seq, account_ref, kind, body INTO existing FROM tia.exit_journal WHERE event_id = p_event_id;
        IF FOUND THEN
            IF existing.account_ref = p_account_ref AND existing.kind = p_kind AND existing.body = p_body THEN
                RETURN existing.seq;
            END IF;
            RAISE EXCEPTION 'identifiant d''événement déjà écrit avec un autre contenu'
                USING ERRCODE = 'unique_violation';
        END IF;
        head_seq := head_seq + 1;
        INSERT INTO tia.exit_journal (seq, event_id, account_ref, kind, body)
            VALUES (head_seq, p_event_id, p_account_ref, p_kind, p_body);
        UPDATE tia.exit_journal_head SET last_seq = head_seq WHERE id = 1;
        RETURN head_seq;
    END $$""".replace("{SEARCH_PATH}", SEARCH_PATH)

REFUSE_DOWNGRADE = """DO $$
    BEGIN
        IF EXISTS (SELECT 1 FROM tia.exit_journal) THEN
            RAISE EXCEPTION 'descente refusée : la table tia.exit_journal contient des lignes'
                USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
    END $$"""


def upgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for statement in TABLES:
        op.execute(statement)
    op.execute(
        "CREATE TRIGGER exit_journal_append_only BEFORE UPDATE OR DELETE ON tia.exit_journal "
        "FOR EACH ROW EXECUTE FUNCTION tia.forbid_change()"
    )
    op.execute(
        "CREATE TRIGGER exit_journal_no_truncate BEFORE TRUNCATE ON tia.exit_journal "
        "FOR EACH STATEMENT EXECUTE FUNCTION tia.forbid_change()"
    )
    op.execute(
        "CREATE TRIGGER exit_journal_head_no_delete BEFORE DELETE ON tia.exit_journal_head "
        "FOR EACH ROW EXECUTE FUNCTION tia.forbid_change()"
    )
    op.execute(
        "CREATE TRIGGER exit_journal_head_no_truncate BEFORE TRUNCATE ON tia.exit_journal_head "
        "FOR EACH STATEMENT EXECUTE FUNCTION tia.forbid_change()"
    )
    op.execute(APPEND)
    for signature, grantees in r.EXIT_JOURNAL_FUNCTION_GRANTS.items():
        op.execute(f"REVOKE EXECUTE ON FUNCTION tia.{signature} FROM PUBLIC")
        for role in grantees:
            op.execute(f"GRANT EXECUTE ON FUNCTION tia.{signature} TO {role}")
    for table in r.EXIT_JOURNAL_TABLES:
        op.execute(f"REVOKE ALL ON tia.{table} FROM PUBLIC")
        op.execute(f"GRANT SELECT ON tia.{table} TO {', '.join(r.EXIT_JOURNAL_READERS)}")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute(REFUSE_DOWNGRADE)
    for signature in r.EXIT_JOURNAL_FUNCTION_GRANTS:
        op.execute(f"DROP FUNCTION tia.{signature}")
    op.execute("DROP TABLE tia.exit_journal")
    op.execute("DROP TABLE tia.exit_journal_head")
    op.execute("RESET ROLE")
