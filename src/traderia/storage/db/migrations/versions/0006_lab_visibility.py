"""Visibilité après validation des connaissances et des régimes du laboratoire (jalon 2.3, option C complétée).

``recorded_at`` (0002) est l'instant d'insertion : une ligne d'une transaction encore ouverte, lente ou annulée porte un
``recorded_at`` passé sans être visible. Cette migration ajoute, pour chaque révision de connaissance et chaque état de
régime, une **marque de visibilité** posée à la validation de sa transaction, et la **barrière de validation** qui
prouve qu'une lecture voit tout ce qui est marqué visible avant son instant :

- ``lab.knowledge_visibility`` et ``lab.regime_visibility`` : une marque par ligne (clé étrangère), en ajout seul, sans
  droit d'insertion ; seule la fonction ``lab.mark_visible`` (``SECURITY DEFINER``, ``search_path`` figé) les écrit,
  depuis un déclencheur de contrainte différé (exécuté à la validation, jamais pour une transaction annulée) ; une
  garde ``BEFORE INSERT`` refuse toute insertion directe et impose ``visible_from = clock_timestamp()`` ;
- barrière : ``mark_visible`` prend d'abord le verrou consultatif partagé ``roles.LAB_COMMIT_FENCE`` puis horodate la
  marque ; un verrou de transaction n'est libéré qu'après que la validation est devenue visible. Une lecture prend ce
  verrou en exclusif dans une transaction courte et relève l'heure ``L`` pendant qu'elle le tient : toute marque
  ``visible_from <= L`` appartient à une transaction déjà visible ; tout écrivain arrivé après horodate au-delà de
  ``L``. Une lecture ne sert donc qu'un instant ``t <= L - VISIBILITY_MARGIN`` (la marge est complémentaire, pas la
  preuve). Attente bornée des deux côtés (``LAB_FENCE_LOCK_TIMEOUT``) : échec fermé ;
- délais du rôle ``tia_lab`` dans cette base (``LAB_ROLE_TIMEOUTS``), restaurés à la descente ;
- contrainte ``CHECK`` sur ``lab.results`` : aucune décision qui conclut (``SUPPORTED``, ``NOT_SUPPORTED``) pour une
  affirmation ``MARKET`` dont la prudence d'exécution n'est pas vérifiée (``metrics.execution_prudence = UNVERIFIED``).

Refusée si une connaissance ou un état de régime existe déjà (ils n'auraient pas de marque). Détail et preuve :
``docs/lab/registre-schema-0006.md``.

Revision ID: 0006
Revises: 0003 (provisoire : la chaîne est renumérotée à l'intégration, docs/chantiers/COORDINATION.md § 4)
"""

from __future__ import annotations

from alembic import op

from traderia.storage.db import roles as r

revision = "0006"
down_revision = "0003"
branch_labels = None
depends_on = None

FENCE_CLASS, FENCE_KEY = r.LAB_COMMIT_FENCE
MARKED = tuple(r.LAB_VISIBILITY_TABLES.values())  # knowledge_revisions, regime_states

TABLES: tuple[str, ...] = (
    """CREATE TABLE lab.knowledge_visibility (
        knowledge_id uuid NOT NULL, revision integer NOT NULL,
        recorded_at timestamptz NOT NULL, visible_from timestamptz NOT NULL,
        PRIMARY KEY (knowledge_id, revision),
        FOREIGN KEY (knowledge_id, revision) REFERENCES lab.knowledge_revisions (knowledge_id, revision),
        CHECK (visible_from >= recorded_at)
    )""",
    """CREATE TABLE lab.regime_visibility (
        state_id uuid PRIMARY KEY REFERENCES lab.regime_states (state_id),
        recorded_at timestamptz NOT NULL, visible_from timestamptz NOT NULL,
        CHECK (visible_from >= recorded_at)
    )""",
)

# Garde des marques : insertion seulement depuis mark_visible (profondeur de déclencheur 2 : la fonction différée est au
# niveau 1, son INSERT déclenche cette garde au niveau 2) ; horodatage par le serveur, jamais par l'appelant.
GUARD_FUNCTION = """CREATE FUNCTION lab.guard_visibility_mark() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, lab AS $$
    BEGIN
        IF pg_trigger_depth() <> 2 THEN
            RAISE EXCEPTION 'marque de visibilité : écrite par lab.mark_visible seulement (%)', TG_TABLE_NAME
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        NEW.visible_from := clock_timestamp();
        IF NEW.visible_from < NEW.recorded_at THEN
            RAISE EXCEPTION 'marque de visibilité antérieure à l''enregistrement (horloge de la base reculée) : %',
                TG_TABLE_NAME USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""

# Déclencheur de contrainte différé : exécuté à la validation (après toutes les instructions de la transaction),
# jamais pour une transaction annulée. Verrou partagé d'abord, horodatage ensuite (ordre exigé par la preuve) ; attente
# bornée : derrière une barrière bloquée, toute la transaction de l'écrivain est annulée, jamais une ligne sans marque.
MARK_FUNCTION = f"""CREATE FUNCTION lab.mark_visible() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = pg_catalog, lab SET lock_timeout = '{r.LAB_FENCE_LOCK_TIMEOUT}' AS $$
    BEGIN
        PERFORM pg_advisory_xact_lock_shared({FENCE_CLASS}, {FENCE_KEY});
        IF TG_TABLE_NAME = 'knowledge_revisions' THEN
            INSERT INTO lab.knowledge_visibility (knowledge_id, revision, recorded_at, visible_from)
                VALUES (NEW.knowledge_id, NEW.revision, NEW.recorded_at, clock_timestamp());
        ELSE
            INSERT INTO lab.regime_visibility (state_id, recorded_at, visible_from)
                VALUES (NEW.state_id, NEW.recorded_at, clock_timestamp());
        END IF;
        RETURN NULL;
    END $$"""  # noqa: S608 - constantes de roles

RESULTS_CHECK = (
    "ALTER TABLE lab.results ADD CONSTRAINT market_conclusion_needs_verified_prudence CHECK (NOT ("
    "claim = 'MARKET' AND decision IN ('SUPPORTED', 'NOT_SUPPORTED') "
    "AND payload::jsonb -> 'metrics' ->> 'execution_prudence' = 'UNVERIFIED'))"
)


def _refuse_if_rows(tables: tuple[str, ...], message: str) -> str:
    count = " + ".join(f"(SELECT count(*) FROM lab.{table})" for table in tables)  # noqa: S608 - constantes de roles
    return (
        "DO $$ DECLARE n bigint; BEGIN "
        f"SELECT {count} INTO n; "
        f"IF n > 0 THEN RAISE EXCEPTION '{message}', n USING ERRCODE = 'object_not_in_prerequisite_state'; END IF; "
        "END $$"
    )


def _role_settings(action: str) -> str:
    """Réglages du rôle tia_lab dans cette base seulement (``IN DATABASE``) : les autres bases de la grappe et les
    autres rôles n'en héritent pas."""
    statements = " ".join(
        f"EXECUTE format('ALTER ROLE tia_lab IN DATABASE %I {change}', current_database());"
        for change in (
            [f"SET {name} = ''{value}''" for name, value in r.LAB_ROLE_TIMEOUTS.items()]
            if action == "SET"
            else [f"RESET {name}" for name in r.LAB_ROLE_TIMEOUTS]
        )
    )
    return f"DO $$ BEGIN {statements} END $$"


def upgrade() -> None:
    op.execute(
        _refuse_if_rows(
            MARKED,
            "migration 0006 : % connaissances ou états de régime existent déjà sans marque de visibilité ; reprise "
            "distincte requise",
        )
    )
    op.execute(_role_settings("SET"))
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for ddl in TABLES:
        op.execute(ddl)
    op.execute(GUARD_FUNCTION)
    op.execute(MARK_FUNCTION)
    op.execute("REVOKE ALL ON FUNCTION lab.mark_visible() FROM PUBLIC")
    for mark, marked in r.LAB_VISIBILITY_TABLES.items():
        op.execute(
            f"CREATE TRIGGER a_guard BEFORE INSERT ON lab.{mark} "
            "FOR EACH ROW EXECUTE FUNCTION lab.guard_visibility_mark()"
        )
        op.execute(
            f"CREATE TRIGGER {mark}_append_only BEFORE UPDATE OR DELETE ON lab.{mark} "
            "FOR EACH ROW EXECUTE FUNCTION tia.forbid_change()"
        )
        op.execute(
            f"CREATE TRIGGER {mark}_no_truncate BEFORE TRUNCATE ON lab.{mark} "
            "FOR EACH STATEMENT EXECUTE FUNCTION tia.forbid_change()"
        )
        op.execute(f"GRANT SELECT ON lab.{mark} TO {', '.join(r.lab_select_roles(marked))}")
        op.execute(
            f"CREATE CONSTRAINT TRIGGER z_mark_visible AFTER INSERT ON lab.{marked} DEFERRABLE INITIALLY DEFERRED "
            "FOR EACH ROW EXECUTE FUNCTION lab.mark_visible()"
        )
    op.execute(RESULTS_CHECK)
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute(
        _refuse_if_rows(
            tuple(r.LAB_VISIBILITY_TABLES),
            "descente de la 0006 refusée : % marques de visibilité existent (lecture à date à préserver)",
        )
    )
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute("ALTER TABLE lab.results DROP CONSTRAINT market_conclusion_needs_verified_prudence")
    for mark, marked in r.LAB_VISIBILITY_TABLES.items():
        op.execute(f"DROP TRIGGER z_mark_visible ON lab.{marked}")
        op.execute(f"DROP TABLE lab.{mark}")
    op.execute("DROP FUNCTION lab.mark_visible()")
    op.execute("DROP FUNCTION lab.guard_visibility_mark()")
    op.execute("RESET ROLE")
    op.execute(_role_settings("RESET"))
