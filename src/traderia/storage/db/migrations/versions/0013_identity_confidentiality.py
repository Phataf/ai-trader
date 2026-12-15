"""Confidentialité des cinq tables qui portent l'identité du compte (V17-g, chantier 4 ; conception
``docs/ui/conception-confidentialite-comptes.md`` v2, SHA-256 ``0834a909…``).

- **Lecture réservée** à ``tia_control`` et ``tia_exec`` (``roles.IDENTITY_READERS``) sur ``account_snapshots``,
  ``deals``, ``order_commands``, ``management_commands`` et ``symbol_specs`` (``roles.UI_IDENTITY_TABLES``, dans cet
  ordre). ``tia_strategy``, ``tia_agent``, ``tia_ops`` et ``tia_lab`` la perdent, table et colonnes
  (``roles.IDENTITY_REVOKED_ROLES``). L'insertion ne change pas : une clé étrangère se vérifie avec les droits du
  propriétaire. La montée ne refuse jamais à cause de lignes présentes.
- **Garde finale** sur les droits **effectifs** (``PUBLIC`` et appartenances comprises), table et colonne,
  ``payload`` et ``payload_sha256`` compris, pour tous les rôles de service et ``PUBLIC``, dans les deux sens (un
  lecteur prévu qui ne lit plus est aussi un écart). Elle refuse aussi les contournements : une vue qui lit l'une des
  cinq tables, même à travers une autre vue, ouverte à un autre rôle que les deux lecteurs (sauf
  ``account_snapshot_latest`` pour ``tia_ui``), et une fonction ``SECURITY DEFINER`` qui en nomme une et qu'un autre
  rôle peut exécuter. Un accès inattendu n'est jamais retiré en silence : le moindre écart annule toute la migration.
  Le message nomme le rôle et l'objet, jamais une valeur.
- **Limite** : une fonction ``SECURITY DEFINER`` est reconnue au nom de la table dans son texte ; un nom construit à
  l'exécution (``format``, ``EXECUTE``) lui échappe. Aucune n'existe aujourd'hui ; ``test_pg_schema`` exige déjà que
  toute fonction de ce type soit fermée à ``PUBLIC``.
- **Descente** : verrouille les cinq tables (``SHARE``, dans l'ordre commun), puis **refuse** dès que l'une contient
  une ligne (55000) ; le message nomme la table, jamais son contenu. Sur des tables vides, elle rend la lecture aux
  quatre rôles, là où ``select_roles`` la donnait, et rien à ``tia_ui``. Sur une base persistante, accord du
  propriétaire requis.

Revision ID: 0013 (numéro provisoire, hors registre : rang 3 de la file ; la coordination fixe le numéro à
l'atterrissage)
Revises: 0012
"""

from __future__ import annotations

from alembic import op

from traderia.storage.db import roles as r

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def _texts(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


_TABLES = _texts(r.UI_IDENTITY_TABLES)
_READERS = _texts(r.IDENTITY_READERS)
_ROLES = ", ".join(f"('{role}')" for role in (*r.ALL_SERVICE_ROLES, "public"))
_NAMED = "|".join(r.UI_IDENTITY_TABLES)

# ``reach`` suit les règles de réécriture : une vue, ou une vue de vue, qui lit l'une des cinq tables. Une table
# accordée en entier rend toutes ses colonnes lisibles : la colonne n'est signalée que si la table ne l'est pas déjà.
GUARD = f"""DO $$ DECLARE deviations text; BEGIN
    WITH RECURSIVE identity AS (
        SELECT c.oid, c.relname::text AS name
        FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname = 'tia' AND c.relname IN ({_TABLES})
    ),
    roles(name) AS (VALUES {_ROLES}),
    others AS (SELECT name FROM roles WHERE name NOT IN ({_READERS})),
    reach(oid) AS (
        SELECT oid FROM identity
        UNION
        SELECT rw.ev_class FROM reach
            JOIN pg_depend AS d ON d.refclassid = 'pg_class'::regclass AND d.refobjid = reach.oid
                AND d.classid = 'pg_rewrite'::regclass
            JOIN pg_rewrite AS rw ON rw.oid = d.objid
        WHERE rw.ev_class <> reach.oid
    ),
    views AS (
        SELECT c.oid, n.nspname || '.' || c.relname AS relation
        FROM reach JOIN pg_class AS c ON c.oid = reach.oid JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('v', 'm')
    ),
    found(item) AS (
        SELECT 'lecture ' || o.name || ' tia.' || t.name FROM identity AS t CROSS JOIN others AS o
            WHERE has_table_privilege(o.name, t.oid, 'SELECT')
        UNION ALL
        SELECT 'colonne ' || o.name || ' tia.' || t.name || '.' || a.attname
            FROM identity AS t CROSS JOIN others AS o
            JOIN pg_attribute AS a ON a.attrelid = t.oid AND a.attnum > 0 AND NOT a.attisdropped
            WHERE NOT has_table_privilege(o.name, t.oid, 'SELECT')
                AND has_column_privilege(o.name, t.oid, a.attnum, 'SELECT')
        UNION ALL
        SELECT 'lecture manquante ' || reader || ' tia.' || t.name
            FROM identity AS t CROSS JOIN unnest(ARRAY[{_READERS}]) AS reader
            WHERE NOT has_table_privilege(reader, t.oid, 'SELECT')
        UNION ALL
        SELECT 'vue ' || v.relation || ' (' || o.name || ')' FROM views AS v CROSS JOIN others AS o
            WHERE NOT (v.relation = 'tia.{r.UI_SNAPSHOT_VIEW}' AND o.name = '{r.UI_ROLE}')
                AND (has_table_privilege(o.name, v.oid, 'SELECT') OR has_any_column_privilege(o.name, v.oid, 'SELECT'))
        UNION ALL
        SELECT 'fonction ' || p.oid::regprocedure::text || ' (' || o.name || ')'
            FROM pg_proc AS p JOIN pg_namespace AS n ON n.oid = p.pronamespace CROSS JOIN others AS o
            WHERE p.prosecdef AND n.nspname NOT LIKE 'pg\\_%' AND n.nspname <> 'information_schema'
                AND p.prosrc ~ '\\m({_NAMED})\\M'
                AND has_schema_privilege(o.name, n.oid, 'USAGE') AND has_function_privilege(o.name, p.oid, 'EXECUTE')
    )
    SELECT string_agg(item, ', ' ORDER BY item) INTO deviations FROM found;
    IF deviations IS NOT NULL THEN
        RAISE EXCEPTION 'lecture des tables d''identité différente de la conception : %', deviations
            USING ERRCODE = 'insufficient_privilege';
    END IF;
END $$"""  # noqa: S608 - constantes du module roles

# Retire aussi tout droit posé colonne par colonne, comme le demande la conception (un ``REVOKE`` sur la table les
# emporte déjà ; la garde le vérifie de toute façon).
REVOKE_COLUMNS = f"""DO $$ DECLARE t text; role text; col text; BEGIN
    FOREACH t IN ARRAY ARRAY[{_TABLES}] LOOP
        FOREACH role IN ARRAY ARRAY[{_texts(r.IDENTITY_REVOKED_ROLES)}] LOOP
            FOR col IN SELECT a.attname FROM pg_attribute AS a
                WHERE a.attrelid = format('tia.%I', t)::regclass AND a.attnum > 0 AND NOT a.attisdropped LOOP
                EXECUTE format('REVOKE SELECT (%I) ON tia.%I FROM %I', col, t, role);
            END LOOP;
        END LOOP;
    END LOOP;
END $$"""  # noqa: S608 - constantes du module roles


def upgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for table in r.UI_IDENTITY_TABLES:  # ordre commun des migrations qui touchent ces tables
        op.execute(f"REVOKE SELECT ON tia.{table} FROM {', '.join(r.IDENTITY_REVOKED_ROLES)}")  # noqa: S608
    op.execute(REVOKE_COLUMNS)
    op.execute(GUARD)
    op.execute("RESET ROLE")


# Lit chaque table sous le verrou pris juste avant ; ``EXISTS`` s'arrête à la première ligne. Le message nomme la table
# seule : ni valeur, ni nombre de lignes.
REFUSE_IF_IDENTITY_ROWS = f"""DO $$ DECLARE name text; found boolean; BEGIN
    FOREACH name IN ARRAY ARRAY[{_TABLES}] LOOP
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM tia.%I)', name) INTO found;
        IF found THEN
            RAISE EXCEPTION 'descente de la migration {revision} refusée : la table tia.% contient des lignes', name
                USING ERRCODE = 'object_not_in_prerequisite_state';
        END IF;
    END LOOP;
END $$"""  # noqa: S608 - constantes du module roles


def downgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for table in r.UI_IDENTITY_TABLES:  # un verrou à la fois, dans l'ordre commun ; tenu jusqu'à la fin
        op.execute(f"LOCK TABLE tia.{table} IN SHARE MODE")
    op.execute(REFUSE_IF_IDENTITY_ROWS)  # avant tout changement de droits
    for table in r.UI_IDENTITY_TABLES:
        restored = [role for role in r.IDENTITY_REVOKED_ROLES if role in r.select_roles(table)]
        if restored:  # jamais tia_ui : la 0012 ne lui rend pas l'accès brut au numéro ni au serveur
            op.execute(f"GRANT SELECT ON tia.{table} TO {', '.join(restored)}")
    op.execute("RESET ROLE")
