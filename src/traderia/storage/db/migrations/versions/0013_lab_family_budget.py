"""Budget de variantes par famille, appliqué par la base (jalon 2.5).

Une variante est un couple (``strategy_id``, version). Une famille compte l'union des versions de ``lab.strategies`` et
des versions citées par ``lab.experiments``, tous statuts confondus. Aucune transaction ne valide une 25e variante
(décision du propriétaire du 2026-12-08, rendue atomique le 2026-12-12), par la bibliothèque comme par un
enregistrement manuel. Conception acceptée par la coordination : ``docs/lab/budget-variantes-garde.md``.

- ``lab.check_family_budget``, déclencheurs ``a_family_budget`` (``BEFORE INSERT``, une fois par ligne) sur les deux
  tables. Verrou consultatif de transaction de la famille, **le même** que la fermeture des familles (0010), puis compte
  dans une nouvelle instruction : sous ``READ COMMITTED``, imposé, la seconde transaction voit la ligne validée par la
  première. ``VOLATILE`` (défaut) est nécessaire : les lignes précédentes d'un même ``INSERT`` sont comptées.
- Une stratégie garde une seule famille dans ``lab.strategies`` (verrou ``lab.lineage:``, pris avant celui de la
  famille). Ses **expériences** peuvent ouvrir une autre famille, comme la 0010 l'exige après une confirmation.
- Références : une version sans stratégie est refusée ; une expérience ``STRATEGY_KINDS`` cite les deux. Une stratégie
  sans version reste admise pour les autres natures, comme par le contrat, et n'est pas comptée.
- ``strategies_family_slug`` : le motif de ``lab.experiments.family`` (0002), sur ``lab.strategies``.

Montée refusée, sans corriger aucune ligne, si une ligne existante viole une de ces règles ; les deux tables sont
verrouillées en écriture avant ce contrôle. Aucune table, aucun rôle, aucune donnée. Fonction ``SECURITY INVOKER``, sans
``EXECUTE`` pour ``PUBLIC``.

Revision ID ``0013`` et parent ``0012`` (droits de ``tia_ui``), fixés à l'intégration, au rang 2 de la coordination.
"""

from __future__ import annotations

from alembic import op

from traderia.storage.db import roles as r

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

MAX_VARIANTS = 24
"""``traderia.lab.library.budget.OWNER_MAX_VARIANTS`` ; le fichier de configuration peut fixer moins, jamais plus."""
STRATEGY_KINDS = ("STRATEGY_BACKTEST", "STRATEGY_FORWARD")
FAMILY_NAMESPACE = "lab.family:"
LINEAGE_NAMESPACE = "lab.lineage:"
FAMILY_PATTERN = r"^[a-z0-9][a-z0-9_.\-]+$"
FAMILY_LENGTH = (2, 64)
TABLES = ("strategies", "experiments")

_KINDS = ", ".join(f"'{kind}'" for kind in STRATEGY_KINDS)
_SLUG = f"family ~ '{FAMILY_PATTERN}' AND length(family) BETWEEN {FAMILY_LENGTH[0]} AND {FAMILY_LENGTH[1]}"

CHECK_FAMILY_BUDGET = f"""CREATE FUNCTION lab.check_family_budget() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, lab, pg_temp AS $$
    DECLARE
        variant text;
        total bigint;
    BEGIN
        IF TG_TABLE_NAME = 'strategies' THEN
            variant := NEW.version;
        ELSE
            variant := NEW.strategy_version;
            IF (variant IS NOT NULL AND NEW.strategy_id IS NULL)
               OR (NEW.kind IN ({_KINDS}) AND (NEW.strategy_id IS NULL OR variant IS NULL)) THEN
                RAISE EXCEPTION 'expérience % : référence de stratégie incomplète', NEW.experiment_id
                    USING ERRCODE = 'check_violation';
            END IF;
            IF variant IS NULL THEN
                RETURN NEW;  -- aucune version citée : aucune variante
            END IF;
        END IF;
        PERFORM lab.require_read_committed();
        IF TG_TABLE_NAME = 'strategies' THEN  -- toujours avant le verrou de famille
            PERFORM pg_advisory_xact_lock(hashtextextended('{LINEAGE_NAMESPACE}' || NEW.strategy_id, 0));
        END IF;
        PERFORM pg_advisory_xact_lock(hashtextextended('{FAMILY_NAMESPACE}' || NEW.family, 0));
        IF TG_TABLE_NAME = 'strategies' AND EXISTS (
            SELECT 1 FROM lab.strategies AS s WHERE s.strategy_id = NEW.strategy_id AND s.family <> NEW.family
        ) THEN
            RAISE EXCEPTION 'stratégie % : toutes ses versions restent dans une seule famille', NEW.strategy_id
                USING ERRCODE = 'check_violation';
        END IF;
        SELECT count(*) INTO total FROM (
            SELECT s.strategy_id, s.version FROM lab.strategies AS s WHERE s.family = NEW.family
            UNION
            SELECT e.strategy_id, e.strategy_version FROM lab.experiments AS e
                WHERE e.family = NEW.family AND e.strategy_id IS NOT NULL AND e.strategy_version IS NOT NULL
            UNION
            SELECT NEW.strategy_id, variant
        ) AS variants;
        IF total > {MAX_VARIANTS} THEN
            RAISE EXCEPTION 'famille % : % variantes, {MAX_VARIANTS} au plus', NEW.family, total
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""  # noqa: S608 - constantes du module

# Motif de refus, puis nombre d'objets existants en défaut.
EXISTING_VIOLATIONS: dict[str, str] = {
    f"% familles comptent plus de {MAX_VARIANTS} variantes": f"""SELECT count(*) FROM (
        SELECT v.family FROM (
            SELECT s.family, s.strategy_id, s.version FROM lab.strategies AS s
            UNION
            SELECT e.family, e.strategy_id, e.strategy_version FROM lab.experiments AS e
                WHERE e.strategy_id IS NOT NULL AND e.strategy_version IS NOT NULL
        ) AS v GROUP BY v.family HAVING count(*) > {MAX_VARIANTS}) AS x""",  # noqa: S608
    "% stratégies ont plusieurs familles": """SELECT count(*) FROM (
        SELECT strategy_id FROM lab.strategies GROUP BY strategy_id HAVING count(DISTINCT family) > 1) AS x""",
    "% versions ont un nom de famille hors motif": f"SELECT count(*) FROM lab.strategies WHERE NOT ({_SLUG})",  # noqa: S608
    "% expériences ont une référence de stratégie incomplète": f"""SELECT count(*) FROM lab.experiments
        WHERE (strategy_version IS NOT NULL AND strategy_id IS NULL)
           OR (kind IN ({_KINDS}) AND (strategy_id IS NULL OR strategy_version IS NULL))""",  # noqa: S608
}


def _refuse_if_any(reason: str, count: str) -> str:
    return (
        f"DO $$ DECLARE n bigint; BEGIN {count} INTO n; "
        f"IF n > 0 THEN RAISE EXCEPTION 'migration {revision} : {reason} ; reprise distincte requise', n "
        "USING ERRCODE = 'object_not_in_prerequisite_state'; END IF; END $$"
    )


def upgrade() -> None:
    op.execute(f"LOCK TABLE {', '.join(f'lab.{table}' for table in TABLES)} IN SHARE ROW EXCLUSIVE MODE")
    for reason, count in EXISTING_VIOLATIONS.items():
        op.execute(_refuse_if_any(reason, count))
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute(CHECK_FAMILY_BUDGET)
    op.execute("REVOKE EXECUTE ON FUNCTION lab.check_family_budget() FROM PUBLIC")
    op.execute(f"ALTER TABLE lab.strategies ADD CONSTRAINT strategies_family_slug CHECK ({_SLUG})")
    for table in TABLES:
        op.execute(
            f"CREATE TRIGGER a_family_budget BEFORE INSERT ON lab.{table} "
            "FOR EACH ROW EXECUTE FUNCTION lab.check_family_budget()"
        )
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for table in reversed(TABLES):
        op.execute(f"DROP TRIGGER a_family_budget ON lab.{table}")
    op.execute("DROP FUNCTION lab.check_family_budget()")
    op.execute("ALTER TABLE lab.strategies DROP CONSTRAINT strategies_family_slug")
    op.execute("RESET ROLE")
