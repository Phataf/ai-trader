"""Règles de validation du laboratoire appliquées par la base (jalon 2.4, incrément 7).

Trois règles, jumelles des contrôles Python, qui ne dépendent plus du seul chemin d'écriture de ``PgLabRegistry`` :

- **Preuves** (``lab.check_cited_evidence``, déclencheur de contrainte différé ``y_cited_evidence``) : une révision de
  connaissance ``MARKET`` ``SUPPORTED`` et un état de régime ``VALIDATED`` reposent, pour chaque expérience citée, sur
  un résultat **debout** ``SUPPORTED`` de prudence d'exécution vérifiée. Debout : ni ``INVALIDATED``, ni cité par un
  résultat ``INVALIDATED`` (définition de ``conclusions.evidence_refusals``, testée cas par cas). Vérifiée : écrite et
  égale à ``VERIFIED`` ou ``NOT_APPLICABLE`` ; absente, nulle ou autre = non vérifiée, des deux côtés (resserrement du
  jalon 2.4 : ni le contrat ni la contrainte de la 0006 n'imposent la clé). Une preuve ajoutée après coup est
  impossible : ``lab.check_cited_experiment`` (0002) n'accepte qu'une expérience citée par le contenu de la révision,
  ``links_complete`` impose toutes ses liaisons dans la transaction de la révision, la table est en ajout seul et sa
  clé primaire refuse un doublon. Chaque expérience
  citée est verrouillée (``hashtext('lab.experiment:' || id)``, le verrou de ``lab.check_result``) dans l'ordre de
  ses identifiants : une invalidation concurrente attend ou est vue. Ordre de déclenchement voulu, à la validation :
  ``links_complete`` (0002 : liaisons complètes), puis ``y_cited_evidence``, puis ``z_mark_visible`` (0006) ; une ligne
  refusée n'atteint jamais la barrière de visibilité et une ligne acceptée est marquée visible comme avant.
- **Familles fermées** (``lab.lock_family``, déclencheurs ``a_family``) : une nouvelle expérience est refusée dès qu'une
  exposition ``CONFIRMATION`` existe dans sa famille. Les deux chemins (enregistrement d'une expérience, exposition
  ``CONFIRMATION``) prennent le verrou consultatif de transaction ``hashtextextended('lab.family:' || famille, 0)``
  (clé bigint, espace de noms ``lab.family:``, ``roles.ADVISORY_NAMESPACES``) avant de lire : deux transactions
  concurrentes sont sérialisées, la seconde voit la première. Le verrou par expérience ``lab.experiment:`` est celui de
  la 0002 : clé int4 ``hashtext('lab.experiment:' || id)``, enregistrée aussi dans ``ADVISORY_NAMESPACES``.
- **Horodatage de l'enregistrement** : ``registered_at`` entre ``recorded_at - 5 min`` et ``recorded_at + 1 min``
  (``recorded_at`` est posé par le serveur avant la contrainte). Une date antidatée ne choisit plus une version plus
  ancienne des seuils ou de la grammaire de futilité. Montée refusée si une ligne existante viole la règle.

``lab.has_standing_support`` : ``EXECUTE`` retiré à ``PUBLIC``, accordé au seul ``tia_lab`` (les déclencheurs
s'exécutent avec les droits de l'écrivain, ``tia_lab``). Toutes les fonctions sont ``SECURITY INVOKER`` (seul
``tia_lab`` écrit ces tables et lit tout le schéma ``lab``), ``search_path`` figé, relations qualifiées. Aucune
table, aucun rôle nouveau ; seul droit : ``EXECUTE`` de cette fonction. Détail :
``docs/lab/registre-schema-0010.md``.

Revision ID: 0010
Revises: 0007 (provisoire : après la 0008 du chantier 3 et la 0009 du chantier 4, tête au moment de l'intégration)
"""

from __future__ import annotations

from alembic import op

from traderia.storage.db import roles as r

revision = "0010"
down_revision = "0007"
branch_labels = None
depends_on = None

REGISTRATION_SKEW_BEFORE = "5 minutes"
REGISTRATION_SKEW_AFTER = "1 minute"
FAMILY_NAMESPACE = "lab.family:"
EVIDENCE_TABLES = ("knowledge_revisions", "regime_states")
SEARCH_PATH = "SET search_path = pg_catalog, lab, pg_temp"
STANDING_SUPPORT_ROLES = ("tia_lab",)  # écrivain des connaissances et des régimes, seul appelant (déclencheur)

STANDING_SUPPORT = f"""CREATE FUNCTION lab.has_standing_support(experiment uuid) RETURNS boolean LANGUAGE sql STABLE
    {SEARCH_PATH} AS $$
    SELECT EXISTS (
        SELECT 1 FROM lab.results AS r
        WHERE r.experiment_id = experiment
          AND r.status <> 'INVALIDATED'
          AND r.decision = 'SUPPORTED'
          AND (r.payload::jsonb -> 'metrics' ->> 'execution_prudence') IN ('VERIFIED', 'NOT_APPLICABLE')
          AND NOT EXISTS (
              SELECT 1 FROM lab.results AS i WHERE i.status = 'INVALIDATED' AND i.supersedes_result_id = r.result_id
          )
    ) $$"""  # noqa: S608 - constantes du module

CITED_EVIDENCE = f"""CREATE FUNCTION lab.check_cited_evidence() RETURNS trigger LANGUAGE plpgsql
    {SEARCH_PATH} AS $$
    DECLARE
        cited uuid[];
        experiment uuid;
    BEGIN
        IF TG_TABLE_NAME = 'knowledge_revisions' THEN
            IF NOT (NEW.status = 'SUPPORTED' AND NEW.claim = 'MARKET') THEN
                RETURN NULL;
            END IF;
            SELECT coalesce(array_agg(e.experiment_id ORDER BY e.experiment_id), '{{}}') INTO cited
                FROM lab.knowledge_evidence AS e WHERE e.knowledge_id = NEW.knowledge_id AND e.revision = NEW.revision;
        ELSE
            IF NOT (NEW.validation = 'VALIDATED' AND NEW.experiment_id IS NOT NULL) THEN
                RETURN NULL;
            END IF;
            cited := ARRAY[NEW.experiment_id];
        END IF;
        PERFORM lab.require_read_committed();
        FOREACH experiment IN ARRAY cited LOOP
            PERFORM pg_advisory_xact_lock(hashtext('lab.experiment:' || experiment));
        END LOOP;
        FOREACH experiment IN ARRAY cited LOOP
            IF NOT lab.has_standing_support(experiment) THEN
                RAISE EXCEPTION 'lab.% : expérience % sans résultat non invalidé SUPPORTED de prudence vérifiée',
                    TG_TABLE_NAME, experiment USING ERRCODE = 'check_violation';
            END IF;
        END LOOP;
        RETURN NULL;
    END $$"""  # noqa: S608 - constantes du module

LOCK_FAMILY = f"""CREATE FUNCTION lab.lock_family() RETURNS trigger LANGUAGE plpgsql
    {SEARCH_PATH} AS $$
    DECLARE
        family_name text;
    BEGIN
        IF TG_TABLE_NAME = 'experiments' THEN
            family_name := NEW.family;
        ELSIF NEW.role = 'CONFIRMATION' AND NEW.experiment_id IS NOT NULL THEN
            SELECT x.family INTO family_name FROM lab.experiments AS x WHERE x.experiment_id = NEW.experiment_id;
        END IF;
        IF family_name IS NULL THEN
            RETURN NEW;
        END IF;
        PERFORM lab.require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtextextended('{FAMILY_NAMESPACE}' || family_name, 0));
        IF TG_TABLE_NAME = 'experiments' AND EXISTS (
            SELECT 1 FROM lab.data_exposures AS d JOIN lab.experiments AS x ON x.experiment_id = d.experiment_id
            WHERE x.family = family_name AND d.role = 'CONFIRMATION'
        ) THEN
            RAISE EXCEPTION 'famille % fermée : une confirmation y a été ouverte', family_name
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""  # noqa: S608 - constantes du module

REGISTRATION_CHECK = (
    "ALTER TABLE lab.experiments ADD CONSTRAINT registered_at_near_recorded_at CHECK ("
    f"registered_at >= recorded_at - interval '{REGISTRATION_SKEW_BEFORE}' "
    f"AND registered_at <= recorded_at + interval '{REGISTRATION_SKEW_AFTER}')"
)

REFUSE_BAD_REGISTRATIONS = (
    "DO $$ DECLARE n bigint; BEGIN "  # noqa: S608 - constantes du module
    "SELECT count(*) INTO n FROM lab.experiments WHERE "
    f"registered_at < recorded_at - interval '{REGISTRATION_SKEW_BEFORE}' "
    f"OR registered_at > recorded_at + interval '{REGISTRATION_SKEW_AFTER}'; "
    "IF n > 0 THEN RAISE EXCEPTION 'migration 0010 : % expériences ont un registered_at éloigné de recorded_at ; "
    "reprise distincte requise', n USING ERRCODE = 'object_not_in_prerequisite_state'; END IF; "
    "END $$"
)


def upgrade() -> None:
    op.execute(REFUSE_BAD_REGISTRATIONS)
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for ddl in (STANDING_SUPPORT, CITED_EVIDENCE, LOCK_FAMILY):
        op.execute(ddl)
    op.execute("REVOKE EXECUTE ON FUNCTION lab.has_standing_support(uuid) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION lab.has_standing_support(uuid) TO {', '.join(STANDING_SUPPORT_ROLES)}")
    for table in EVIDENCE_TABLES:
        op.execute(
            f"CREATE CONSTRAINT TRIGGER y_cited_evidence AFTER INSERT ON lab.{table} DEFERRABLE INITIALLY DEFERRED "
            "FOR EACH ROW EXECUTE FUNCTION lab.check_cited_evidence()"
        )
    op.execute(
        "CREATE TRIGGER a_family BEFORE INSERT ON lab.experiments FOR EACH ROW EXECUTE FUNCTION lab.lock_family()"
    )
    op.execute(
        "CREATE TRIGGER a_family BEFORE INSERT ON lab.data_exposures FOR EACH ROW EXECUTE FUNCTION lab.lock_family()"
    )
    op.execute(REGISTRATION_CHECK)
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute("ALTER TABLE lab.experiments DROP CONSTRAINT registered_at_near_recorded_at")
    op.execute("DROP TRIGGER a_family ON lab.data_exposures")
    op.execute("DROP TRIGGER a_family ON lab.experiments")
    for table in EVIDENCE_TABLES:
        op.execute(f"DROP TRIGGER y_cited_evidence ON lab.{table}")
    op.execute("DROP FUNCTION lab.lock_family()")
    op.execute("DROP FUNCTION lab.check_cited_evidence()")
    op.execute("DROP FUNCTION lab.has_standing_support(uuid)")
    op.execute("RESET ROLE")
