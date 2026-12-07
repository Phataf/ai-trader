"""Type d'environnement de la base et déclencheurs de provenance (ADR 0034 § 3).

Chaque base porte un type d'environnement inscrit une fois, à cette migration, et jamais modifiable :

- ``OPERATIONAL`` : base des services ; seules des lignes XM (``XM_DEMO`` ; ``XM_REAL`` reste refusé par la ``0001``)
  entrent dans les tables gardées ;
- ``SIMULATION`` : tests, rejeux, essais de l'agent et du contrôle ; seules des lignes ``SIMULATED`` y entrent.

Tables gardées : toutes les tables ``tia`` dont les lignes portent une provenance, en colonne ou dans le contenu
signé du contrat (``payload``) : intentions de trading, comptes rendus, transactions, trades, registre comptable,
photographies de compte, caractéristiques des symboles, clôtures de cycle, résultats des mandats en ombre, résultats
et campagnes d'expériences. ``EXTERNAL_HISTORICAL`` n'y entre dans aucun des deux types. Une ligne sans provenance
lisible est refusée (échec fermé).

Hors de la garde, par construction :

- les tables dont le contrat ne porte aucune provenance (intentions de gestion, décisions, commandes, arrêt
  d'urgence, alertes…) : la barrière est le refus de démarrer d'un service dont le port ne correspond pas au type de
  la base (``traderia.core.provenance.environment_refusal``, lu par ``traderia.storage.db.environment``) ;
- les coûts (``tia.costs``) : un appel de modèle sur des entrées simulées coûte de l'argent réel ;
- le schéma ``lab``, qui mêle légitimement les provenances sous ses propres règles (ADR 0035).

Le type est fourni par l'appelant (``traderia db migrate --environment-kind``, ou
``migrate.upgrade(..., environment_kind=...)``) ; sans lui, la migration échoue sans rien laisser.

Revision ID: 0003
Revises: 0002
"""

from __future__ import annotations

from alembic import context, op

from traderia.storage.db import roles as r

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

KINDS = ("OPERATIONAL", "SIMULATION")

ENVIRONMENT_TABLE = f"""CREATE TABLE tia.environment (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    kind text NOT NULL CHECK (kind IN ({", ".join(f"'{k}'" for k in KINDS)})),
    declared_at timestamptz NOT NULL DEFAULT clock_timestamp()
)"""

KIND_FUNCTION = """CREATE FUNCTION tia.environment_kind() RETURNS text LANGUAGE sql STABLE
    SET search_path = pg_catalog, tia AS $$ SELECT kind FROM tia.environment $$"""

# Provenance lue en colonne si la table en a une, sinon dans le contenu du contrat ; NULL = illisible (refus).
GUARD_FUNCTION = """CREATE FUNCTION tia.guard_environment_origin() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, tia AS $$
    DECLARE
        environment text := tia.environment_kind();
        origin text := coalesce(to_jsonb(NEW) ->> 'data_origin', NEW.payload::jsonb ->> 'data_origin');
    BEGIN
        IF environment IS NULL THEN
            RAISE EXCEPTION 'base sans type d''environnement : écriture refusée dans %', TG_TABLE_NAME
                USING ERRCODE = 'check_violation';
        END IF;
        IF origin IS NULL THEN
            RAISE EXCEPTION 'provenance illisible : écriture refusée dans % (base %)', TG_TABLE_NAME, environment
                USING ERRCODE = 'check_violation';
        END IF;
        IF environment = 'OPERATIONAL' AND origin NOT IN ('XM_DEMO', 'XM_REAL') THEN
            RAISE EXCEPTION 'provenance % refusée dans % : base OPERATIONAL (XM seulement)', origin, TG_TABLE_NAME
                USING ERRCODE = 'check_violation';
        END IF;
        IF environment = 'SIMULATION' AND origin <> 'SIMULATED' THEN
            RAISE EXCEPTION 'provenance % refusée dans % : base SIMULATION (SIMULATED seulement)', origin,
                TG_TABLE_NAME USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""

FORBID_SECOND_ROW = """CREATE FUNCTION tia.environment_is_declared_once() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'type d''environnement déjà inscrit : il ne se modifie jamais'
            USING ERRCODE = 'insufficient_privilege';
    END $$"""


def _kind() -> str:
    kind = context.config.attributes.get("environment_kind")
    value = getattr(kind, "value", kind)
    if value not in KINDS:
        raise RuntimeError(
            "migration 0003 : type d'environnement requis (OPERATIONAL ou SIMULATION), fourni par "
            "« traderia db migrate --environment-kind » ; il est inscrit une fois et ne se modifie jamais"
        )
    return str(value)


def upgrade() -> None:
    kind = _kind()
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute(ENVIRONMENT_TABLE)
    op.execute(f"INSERT INTO tia.environment (kind) VALUES ('{kind}')")  # noqa: S608 - valeur contrôlée ci-dessus
    op.execute(FORBID_SECOND_ROW)
    op.execute(
        "CREATE TRIGGER environment_once BEFORE INSERT OR UPDATE OR DELETE ON tia.environment "
        "FOR EACH ROW EXECUTE FUNCTION tia.environment_is_declared_once()"
    )
    op.execute(
        "CREATE TRIGGER environment_no_truncate BEFORE TRUNCATE ON tia.environment "
        "FOR EACH STATEMENT EXECUTE FUNCTION tia.environment_is_declared_once()"
    )
    op.execute(KIND_FUNCTION)
    op.execute(GUARD_FUNCTION)
    for table in r.ENVIRONMENT_GUARDED:
        op.execute(
            f"CREATE TRIGGER a0_environment_origin BEFORE INSERT ON tia.{table} "
            "FOR EACH ROW EXECUTE FUNCTION tia.guard_environment_origin()"
        )
    services = ", ".join(r.SERVICE_ROLES)
    op.execute(f"GRANT SELECT ON tia.environment TO {services}")
    op.execute(f"GRANT EXECUTE ON FUNCTION tia.environment_kind() TO {services}")
    op.execute("REVOKE EXECUTE ON FUNCTION tia.environment_kind() FROM PUBLIC")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for table in r.ENVIRONMENT_GUARDED:
        op.execute(f"DROP TRIGGER a0_environment_origin ON tia.{table}")
    op.execute("DROP FUNCTION tia.guard_environment_origin()")
    op.execute("DROP FUNCTION tia.environment_kind()")
    op.execute("DROP TABLE tia.environment")
    op.execute("DROP FUNCTION tia.environment_is_declared_once()")
    op.execute("RESET ROLE")
