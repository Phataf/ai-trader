"""Registre des autorisations de dépense d'IA et identité de l'installation (chantier 3, ADR 0041 révisée, étape N7-2 ;
numéro provisoire, fixé par la coordination à l'atterrissage : tête + 1).

DDL annoncée à la coordination et acceptée le 2026-12-15, pour des bases jetables et la CI seulement ; le propriétaire
la voit avant toute PR. Jamais exécutée sur ``traderia_dev`` ni sur une base persistante.

- ``tia.deployment_identity`` : historique en ajout seul ; la dernière ligne est l'identité courante, avec l'identifiant
  système du serveur et l'OID de la base au moment de sa création. Une base restaurée ou copiée ne concorde plus : il
  faut une nouvelle identité (``tia.ai_spend_create_identity``), puis une nouvelle autorisation signée pour elle.
- ``tia.ai_spend_register`` : autorisations et révocations, en ajout seul. Le document signé (``raw``, sans secret) est
  vérifié en Python avant l'inscription ; la base revérifie les règles de structure, sous un verrou de table qui
  sérialise les inscriptions : séquence strictement croissante par clé et installation, première autorisation de
  7 jours au plus, échéance à 30 jours au plus de la réception, clé ou document révoqués refusés, horloge jamais
  antérieure à la dernière inscription, autorisation pour l'installation courante seulement.
- Droits : aucun accès direct en écriture ; ``EXECUTE`` des deux fonctions au seul rôle d'administration
  (``roles.SPEND_WRITER``) ; ``SELECT`` à ``roles.SPEND_READERS``. ``REVOKE ALL ... FROM PUBLIC`` explicite sur les
  tables, la séquence et les fonctions, puis une garde qui annule la migration si un autre rôle garde un droit.

Hypothèse nommée **H-SPEND-1** : ``pg_control_system()`` est exécutable sans superutilisateur (documentation de
PostgreSQL 16 : aucune restriction annoncée, ``EXECUTE`` à ``PUBLIC`` par défaut). Prouvée par un test qui lit
l'identifiant sous ``tia_models`` et par la fonction d'identité, qui s'exécute sous ``tia_owner``. Si elle tombe : aucun
wrapper ni ``GRANT`` sur ``pg_control_system``, arrêt et variante soumise à la coordination.

Descente refusée si une ligne existe, sans valeur ni nombre dans le message.

Revision ID: 0012
Revises: 0011
"""

from __future__ import annotations

from alembic import op

from traderia.storage.db import roles as r

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

SEARCH_PATH = r.SPEND_FUNCTION_SEARCH_PATH
TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")


def _names(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


CREATE_IDENTITY = """
CREATE TABLE tia.deployment_identity (
    rank bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    deployment_id uuid NOT NULL UNIQUE,
    server_id text NOT NULL CONSTRAINT identity_server_id CHECK (server_id ~ '^[0-9]{1,20}$'),
    database_oid oid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
)"""

CREATE_REGISTER = f"""
CREATE TABLE tia.ai_spend_register (
    rank bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind text NOT NULL CONSTRAINT spend_kind CHECK (kind IN ('AUTHORIZATION', 'REVOCATION')),
    key_id text NOT NULL CONSTRAINT spend_key_id CHECK (key_id ~ '{r.SPEND_KEY_RE}'),
    document_id uuid NOT NULL UNIQUE,
    raw bytea NOT NULL CONSTRAINT spend_raw_size CHECK (octet_length(raw) BETWEEN 1 AND {r.SPEND_RAW_MAX_BYTES}),
    raw_sha256 text NOT NULL CONSTRAINT spend_raw_sha256 CHECK (raw_sha256 = encode(sha256(raw), 'hex')),
    recorded_at timestamptz NOT NULL,
    deployment_id uuid,
    sequence integer CONSTRAINT spend_sequence CHECK (sequence >= 1),
    issued_at timestamptz,
    valid_until timestamptz,
    revoked_document_id uuid,
    revoked_key_id text CONSTRAINT spend_revoked_key CHECK (revoked_key_id ~ '^aispend-'),
    CONSTRAINT spend_kind_fields CHECK (
        (kind = 'AUTHORIZATION' AND key_id LIKE 'aispend-%' AND deployment_id IS NOT NULL AND sequence IS NOT NULL
            AND issued_at IS NOT NULL AND valid_until > issued_at
            AND revoked_document_id IS NULL AND revoked_key_id IS NULL)
        OR (kind = 'REVOCATION' AND key_id LIKE 'owner-%' AND deployment_id IS NULL AND sequence IS NULL
            AND issued_at IS NULL AND valid_until IS NULL
            AND (revoked_document_id IS NULL) <> (revoked_key_id IS NULL))
    ),
    CONSTRAINT spend_sequence_once UNIQUE (key_id, deployment_id, sequence)
)"""

# Fonctions SECURITY DEFINER, propriété de ``tia_owner`` (jamais d'un superutilisateur). Messages : la règle, jamais une
# valeur.
CREATE_IDENTITY_FUNCTION = f"""
CREATE FUNCTION tia.ai_spend_create_identity(p_deployment_id uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = {SEARCH_PATH} AS $$
BEGIN
    LOCK TABLE tia.deployment_identity IN SHARE ROW EXCLUSIVE MODE;
    INSERT INTO tia.deployment_identity (deployment_id, server_id, database_oid)
    SELECT p_deployment_id, s.system_identifier::text, d.oid
    FROM pg_control_system() AS s, pg_database AS d
    WHERE d.datname = current_database();
END $$"""  # noqa: S608 - constantes de roles

CREATE_INSCRIBE_FUNCTION = f"""
CREATE FUNCTION tia.ai_spend_inscribe(
    p_kind text, p_key_id text, p_document_id uuid, p_raw bytea, p_recorded_at timestamptz,
    p_deployment_id uuid, p_sequence integer, p_issued_at timestamptz, p_valid_until timestamptz,
    p_revoked_document_id uuid, p_revoked_key_id text
) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = {SEARCH_PATH} AS $$
DECLARE
    v_rank bigint;
    v_current uuid;
BEGIN
    LOCK TABLE tia.ai_spend_register IN SHARE ROW EXCLUSIVE MODE;
    IF p_recorded_at IS NULL OR p_recorded_at < (SELECT max(recorded_at) FROM tia.ai_spend_register) THEN
        RAISE EXCEPTION 'inscription refusée : horloge antérieure à la dernière inscription'
            USING ERRCODE = 'check_violation';
    END IF;
    IF EXISTS (SELECT 1 FROM tia.ai_spend_register WHERE document_id = p_document_id) THEN
        RAISE EXCEPTION 'inscription refusée : document déjà inscrit' USING ERRCODE = 'unique_violation';
    END IF;
    IF p_kind = 'AUTHORIZATION' THEN
        SELECT deployment_id INTO v_current FROM tia.deployment_identity ORDER BY rank DESC LIMIT 1;
        IF v_current IS NULL OR p_deployment_id IS DISTINCT FROM v_current THEN
            RAISE EXCEPTION 'inscription refusée : autorisation pour une autre installation que la courante'
                USING ERRCODE = 'check_violation';
        END IF;
        IF EXISTS (
            SELECT 1 FROM tia.ai_spend_register
            WHERE kind = 'REVOCATION' AND (revoked_document_id = p_document_id OR revoked_key_id = p_key_id)
        ) THEN
            RAISE EXCEPTION 'inscription refusée : clé ou document révoqué' USING ERRCODE = 'check_violation';
        END IF;
        IF EXISTS (
            SELECT 1 FROM tia.ai_spend_register
            WHERE kind = 'AUTHORIZATION' AND key_id = p_key_id AND deployment_id = p_deployment_id
        ) THEN
            IF p_sequence <= (
                SELECT max(sequence) FROM tia.ai_spend_register
                WHERE kind = 'AUTHORIZATION' AND key_id = p_key_id AND deployment_id = p_deployment_id
            ) THEN
                RAISE EXCEPTION 'inscription refusée : séquence déjà inscrite ou plus basse'
                    USING ERRCODE = 'check_violation';
            END IF;
        ELSIF p_valid_until - p_issued_at > interval '{r.SPEND_FIRST_VALIDITY_DAYS} days' THEN
            RAISE EXCEPTION 'inscription refusée : première autorisation de plus de {r.SPEND_FIRST_VALIDITY_DAYS} jours'
                USING ERRCODE = 'check_violation';
        END IF;
        IF p_valid_until - p_recorded_at > interval '{r.SPEND_MAX_VALIDITY_DAYS} days' THEN
            RAISE EXCEPTION 'inscription refusée : échéance à plus de {r.SPEND_MAX_VALIDITY_DAYS} jours de la réception'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    INSERT INTO tia.ai_spend_register (
        kind, key_id, document_id, raw, raw_sha256, recorded_at, deployment_id, sequence, issued_at, valid_until,
        revoked_document_id, revoked_key_id
    ) VALUES (
        p_kind, p_key_id, p_document_id, p_raw, encode(sha256(p_raw), 'hex'), p_recorded_at, p_deployment_id,
        p_sequence, p_issued_at, p_valid_until, p_revoked_document_id, p_revoked_key_id
    ) RETURNING rank INTO v_rank;
    RETURN v_rank;
END $$"""  # noqa: S608 - constantes de roles


def _guard() -> str:
    """Annule la migration si un rôle autre que le propriétaire des objets et les superutilisateurs garde un droit hors
    de la matrice, directement, par ``PUBLIC`` ou par appartenance. Le message nomme le rôle, le droit et l'objet."""
    readers = _names(r.SPEND_READERS)
    relations = _names(tuple(f"tia.{t}" for t in r.SPEND_TABLES))
    sequences = _names(tuple(f"tia.{t}_rank_seq" for t in r.SPEND_TABLES))
    checks = []
    for signature, allowed in r.SPEND_FUNCTION_GRANTS.items():
        checks.append(
            f"SELECT format('%s EXECUTE tia.%s', o.rolname, '{signature}') FROM others o "  # noqa: S608 - roles
            f"WHERE has_function_privilege(o.oid, 'tia.{signature}', 'EXECUTE') "
            f"AND o.rolname NOT IN ({_names(allowed)})"
        )
        checks.append(
            f"SELECT 'PUBLIC EXECUTE tia.{signature}' FROM pg_proc p "  # noqa: S608 - constantes de roles
            f"WHERE p.oid = 'tia.{signature}'::regprocedure "
            "AND (p.proacl IS NULL OR EXISTS (SELECT 1 FROM aclexplode(p.proacl) a WHERE a.grantee = 0))"
        )
    privileges = _names(TABLE_PRIVILEGES)
    return f"""
DO $$ DECLARE deviations text; BEGIN
    WITH others AS (
        SELECT oid, rolname FROM pg_roles
        WHERE NOT rolsuper AND rolname <> '{r.OWNER_ROLE}' AND rolname NOT LIKE 'pg\\_%'
    ), found AS (
        SELECT format('%s %s %s', o.rolname, p.priv, t.rel) AS d
        FROM others o CROSS JOIN unnest(ARRAY[{relations}]) AS t(rel) CROSS JOIN unnest(ARRAY[{privileges}]) AS p(priv)
        WHERE has_table_privilege(o.oid, t.rel, p.priv) AND NOT (p.priv = 'SELECT' AND o.rolname IN ({readers}))
        UNION ALL
        SELECT format('%s %s %s', o.rolname, p.priv, s.seq)
        FROM others o CROSS JOIN unnest(ARRAY[{sequences}]) AS s(seq) CROSS JOIN unnest(ARRAY['USAGE', 'SELECT',
            'UPDATE']) AS p(priv)
        WHERE has_sequence_privilege(o.oid, s.seq, p.priv)
        UNION ALL
        SELECT 'PUBLIC ' || c.relname FROM pg_class c
        WHERE c.oid IN (SELECT unnest(ARRAY[{relations}, {sequences}])::regclass)
            AND EXISTS (SELECT 1 FROM aclexplode(c.relacl) a WHERE a.grantee = 0)
        UNION ALL
        {" UNION ALL ".join(checks)}
    )
    SELECT string_agg(d, ', ' ORDER BY d) INTO deviations FROM found;
    IF deviations IS NOT NULL THEN
        RAISE EXCEPTION 'droits du registre de dépense différents de la matrice : %', deviations
            USING ERRCODE = 'insufficient_privilege';
    END IF;
END $$"""  # noqa: S608 - constantes de roles


def _refuse_rows(revision_label: str) -> str:
    checks = " ".join(
        f"IF EXISTS (SELECT 1 FROM tia.{table}) THEN RAISE EXCEPTION "  # noqa: S608 - constantes du module
        f"'descente de la migration {revision_label} refusée : la table tia.{table} contient des lignes' "
        "USING ERRCODE = 'object_not_in_prerequisite_state'; END IF;"
        for table in r.SPEND_TABLES
    )
    return f"DO $$ BEGIN {checks} END $$"


def upgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute(CREATE_IDENTITY)
    op.execute(CREATE_REGISTER)
    for table in r.SPEND_TABLES:
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON tia.{table} "
            "FOR EACH ROW EXECUTE FUNCTION tia.forbid_change()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON tia.{table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION tia.forbid_change()"
        )
    op.execute(CREATE_IDENTITY_FUNCTION)
    op.execute(CREATE_INSCRIBE_FUNCTION)
    for table in r.SPEND_TABLES:
        op.execute(f"REVOKE ALL ON tia.{table} FROM PUBLIC")
        op.execute(f"REVOKE ALL ON SEQUENCE tia.{table}_rank_seq FROM PUBLIC")
        op.execute(f"GRANT SELECT ON tia.{table} TO {', '.join(r.SPEND_READERS)}")
    for signature, roles in r.SPEND_FUNCTION_GRANTS.items():
        op.execute(f"REVOKE ALL ON FUNCTION tia.{signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION tia.{signature} TO {', '.join(roles)}")
    op.execute(_guard())
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute(f"LOCK TABLE {', '.join(f'tia.{t}' for t in r.SPEND_TABLES)} IN SHARE MODE")
    op.execute(_refuse_rows(revision))
    for signature in r.SPEND_FUNCTION_GRANTS:
        op.execute(f"DROP FUNCTION tia.{signature}")
    for table in reversed(r.SPEND_TABLES):
        op.execute(f"DROP TABLE tia.{table}")
    op.execute("RESET ROLE")
