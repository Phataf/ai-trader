"""Droits de ``tia_ui`` réduits aux dix objets que l'API lit (chantier 4, décision du propriétaire du 2026-12-12 ;
DDL acceptée par la coordination, docs/ui/proposition-droits-tia-ui.md).

- **Tout est retiré, puis dix objets sont accordés** : sept tables, colonne par colonne (``roles.UI_COLUMN_GRANTS``), et
  trois vues (``roles.UI_VIEW_COLUMNS``). Ni commande, ni intention, ni file brute, ni bail, ni certificat, ni schéma
  ``lab``, ni fonction, ni séquence, ni écriture.
- **Vue ``tia.account_snapshot_latest``** : dernière photographie de chaque compte, réduite aux champs affichables. Le
  numéro de compte, le serveur, le levier et le détail des positions restent dans la table, que ``tia_ui`` ne lit plus.
  Chaque champ est converti en nombre, booléen ou instant, ou pris dans une liste fermée ; une valeur inattendue devient
  NULL. ``pg_input_is_valid`` (PostgreSQL 16) évite qu'une charge illisible rende tous les comptes indisponibles.
  Vue aux droits de ``tia_owner`` (``security_invoker`` absent), avec ``security_barrier`` ; aucun ``now()``.
- **Vue ``tia.document_registry_redacted``** : mêmes colonnes que le registre. Un corps inattendu (type de document, clé
  ou texte libre inconnus, même insérés en SQL par un administrateur) est rendu NULL : l'API ne peut plus recalculer
  cette empreinte et le dit. Le corps rendu est ``body`` (``jsonb``, généré depuis ``body_json``), pas le texte : une
  clé en double, que la vérification ignorerait, n'y paraît pas. L'empreinte, calculée sur la forme canonique, n'en
  dépend pas. Un flux au nom inattendu devient ``flux-inattendu-<rang>`` : le rang les distingue ; une empreinte du nom
  laisserait retrouver un numéro de compte par essais. ``prev_hash`` et ``hash`` sortent tels quels : la 0001 impose 64
  chiffres hexadécimaux, par des contraintes ``CHECK`` que la suspension des déclencheurs ne lève pas.
- **Limite de cette vue** : un numéro posé comme nombre ou comme texte sans espace dans un champ admis (``doc_id``,
  ``budget_id``, ``mandate_id``, ``version``) reste visible. Aucune règle de forme ne distingue un numéro de compte d'un
  autre identifiant. L'empreinte d'un corps retenu reste lisible aussi : elle permet de confirmer une valeur devinée.
- **Garde finale** : les droits effectifs (hérités de ``PUBLIC`` ou d'un autre rôle compris) sont comparés à la liste
  exacte, colonne par colonne, dans les deux sens. Le moindre écart annule toute la migration.
- **Réglages du rôle** dans cette base seulement : transactions en lecture seule et délais (``UI_ROLE_SETTINGS``).
- **Risque résiduel accepté** : ``body_json`` des trois autres journaux chaînés reste lisible en entier, sans quoi l'API
  ne pourrait plus recalculer les empreintes.
- **Descente** : verrouille d'abord les cinq tables qui portent l'identité du compte (``roles.UI_IDENTITY_TABLES``,
  ``SHARE``, dans cet ordre), puis **refuse** dès que l'une contient une ligne ; le message nomme la table, jamais son
  contenu. Le verrou tient jusqu'à la fin de la transaction : aucune ligne ne peut arriver entre le contrôle et les
  droits rendus. Sur des tables vides, elle rend les droits de la révision précédente **sauf** la lecture de ces cinq
  tables : elle ne rend jamais l'accès brut au numéro ni au serveur. Sur une base persistante, accord du propriétaire
  requis.

Revision ID: 0015 (provisoire : numéro et ``down_revision`` fixés sur la tête réelle de main à l'arrivée)
Revises: 0011
"""

from __future__ import annotations

from alembic import op

from traderia.storage.db import roles as r

revision = "0015"
down_revision = "0011"
branch_labels = None
depends_on = None

VIEW = f"tia.{r.UI_SNAPSHOT_VIEW}"
REGISTRY = f"tia.{r.UI_REGISTRY_VIEW}"


def _amount(name: str) -> str:
    return (
        f"CASE WHEN jsonb_typeof(p -> '{name}') = 'string' AND p ->> '{name}' ~ '{r.UI_AMOUNT_RE}' "
        f"THEN (p ->> '{name}')::numeric END AS {name}"
    )


def _flag(name: str) -> str:
    return f"CASE WHEN jsonb_typeof(p -> '{name}') = 'boolean' THEN (p ->> '{name}')::boolean END AS {name}"


_MODES = ", ".join(f"'{mode}'" for mode in r.UI_MARGIN_MODES)
_INSTANT = r"^20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9:.]{8,15}(Z|[+-][0-9]{2}:[0-9]{2})$"

# ``MATERIALIZED`` : la charge n'est analysée qu'une fois, et seulement pour la dernière ligne de chaque compte.
SNAPSHOT_VIEW = f"""CREATE VIEW {VIEW} WITH (security_barrier = true) AS
    WITH latest AS MATERIALIZED (
        SELECT DISTINCT ON (account_ref) account_ref, captured_at, data_origin, payload
        FROM tia.account_snapshots
        ORDER BY account_ref, captured_at DESC, recorded_at DESC, snapshot_id DESC
    ), document AS MATERIALIZED (
        SELECT account_ref, captured_at, data_origin,
               CASE WHEN pg_input_is_valid(payload, 'jsonb') THEN payload::jsonb END AS p
        FROM latest
    )
    SELECT account_ref, captured_at, data_origin,
           {_amount("balance")},
           {_amount("equity")},
           {_amount("margin")},
           {_amount("free_margin")},
           CASE WHEN p ->> 'currency' ~ '^[A-Z]{{3}}$' THEN p ->> 'currency' END AS currency,
           CASE WHEN p ->> 'margin_mode' IN ({_MODES}) THEN p ->> 'margin_mode' END AS margin_mode,
           {_flag("terminal_connected")},
           {_flag("trade_allowed")},
           CASE WHEN jsonb_typeof(p -> 'positions') = 'array' THEN jsonb_array_length(p -> 'positions') END
               AS open_positions,
           CASE WHEN p ->> 'server_time' ~ '{_INSTANT}' AND pg_input_is_valid(p ->> 'server_time', 'timestamptz')
               THEN (p ->> 'server_time')::timestamptz END AS server_time
    FROM document"""  # noqa: S608 - constantes du module roles


def _texts(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


# Tout écart, une valeur absente comprise, donne NULL : ``CASE`` ne retient que « vrai ». ``strict $.**`` parcourt tous
# les niveaux, racine comprise.
REGISTRY_VIEW = f"""CREATE VIEW {REGISTRY} WITH (security_barrier = true) AS
    SELECT CASE WHEN d.stream IN ({_texts(r.UI_REGISTRY_STREAMS)}) THEN d.stream
                ELSE '{r.UI_REGISTRY_UNEXPECTED_STREAM}-' || dense_rank() OVER (
                    PARTITION BY d.stream IN ({_texts(r.UI_REGISTRY_STREAMS)}) ORDER BY d.stream) END AS stream,
           d.seq, d.prev_hash, d.hash,
           CASE WHEN d.stream IN ({_texts(r.UI_REGISTRY_STREAMS)})
                 AND jsonb_typeof(d.body) = 'object'
                 AND d.body ->> 'doc_type' IN ({_texts(r.UI_REGISTRY_DOC_TYPES)})
                 AND d.body #>> '{{envelope,doc_type}}' = d.body ->> 'doc_type'
                 AND NOT EXISTS (
                     SELECT 1 FROM jsonb_path_query(d.body, 'strict $.**') AS n(v)
                     WHERE CASE jsonb_typeof(n.v)
                         WHEN 'object' THEN EXISTS (
                             SELECT 1 FROM jsonb_object_keys(n.v) AS k(name)
                             WHERE k.name <> ALL (ARRAY[{_texts(r.UI_REGISTRY_KEYS)}]))
                         WHEN 'string' THEN n.v #>> '{{}}' ~ '\\s' OR length(n.v #>> '{{}}') > {r.UI_REGISTRY_TEXT_MAX}
                         ELSE false END)
                THEN d.body::text END AS body_json,
           d.recorded_at
    FROM tia.document_registry AS d"""  # noqa: S608 - constantes du module roles


def _expected() -> str:
    pairs = [
        (f"tia.{relation}", column)
        for grants in (r.UI_COLUMN_GRANTS, r.UI_VIEW_COLUMNS)
        for relation, columns in grants.items()
        for column in columns
    ]
    return ", ".join(f"('{relation}', '{column}')" for relation, column in pairs)


_VIEWS = ", ".join(f"'tia.{name}'" for name in r.UI_VIEW_COLUMNS)

# Écarts entre les droits effectifs et la liste exacte. ``CASE`` impose l'ordre : ``has_sequence_privilege`` échoue sur
# une relation qui n'est pas une séquence. Une fonction de déclencheur ne s'appelle pas directement ; une fonction
# ouverte à ``PUBLIC`` dans un schéma sans ``USAGE`` est hors d'atteinte, mais un droit nominatif reste un écart.
GUARD = f"""DO $$ DECLARE deviations text; BEGIN
    WITH expected(relation, col) AS (VALUES {_expected()}),
    relations AS (
        SELECT c.oid, c.relkind, n.nspname || '.' || c.relname AS relation
        FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace
        WHERE n.nspname IN ('tia', 'lab') AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
    ),
    columns AS (
        SELECT t.oid, t.relation, a.attnum, a.attname::text AS col
        FROM relations AS t JOIN pg_attribute AS a ON a.attrelid = t.oid
        WHERE t.relkind <> 'S' AND a.attnum > 0 AND NOT a.attisdropped
    ),
    readable AS (
        SELECT relation, col FROM columns WHERE has_column_privilege('{r.UI_ROLE}', oid, attnum, 'SELECT')
    ),
    found(item) AS (
        SELECT 'lecture en trop ' || relation || '.' || col
            FROM (SELECT relation, col FROM readable EXCEPT SELECT relation, col FROM expected) AS extra
        UNION ALL
        SELECT 'lecture manquante ' || relation || '.' || col
            FROM (SELECT relation, col FROM expected EXCEPT SELECT relation, col FROM readable) AS missing
        UNION ALL
        SELECT 'écriture ' || relation || '.' || col FROM columns
            WHERE has_column_privilege('{r.UI_ROLE}', oid, attnum, 'INSERT, UPDATE, REFERENCES')
        UNION ALL
        SELECT 'table ' || relation FROM relations
            WHERE CASE WHEN relkind = 'S' THEN has_sequence_privilege('{r.UI_ROLE}', oid, 'USAGE, SELECT, UPDATE')
                ELSE has_table_privilege('{r.UI_ROLE}', oid, 'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')
                    OR (relation NOT IN ({_VIEWS}) AND has_table_privilege('{r.UI_ROLE}', oid, 'SELECT')) END
        UNION ALL
        SELECT 'fonction ' || p.oid::regprocedure::text
            FROM pg_proc AS p JOIN pg_namespace AS n ON n.oid = p.pronamespace
            WHERE n.nspname IN ('tia', 'lab') AND (
                EXISTS (SELECT 1 FROM aclexplode(p.proacl) AS a WHERE a.grantee = '{r.UI_ROLE}'::regrole)
                OR (p.prorettype <> 'trigger'::regtype AND has_schema_privilege('{r.UI_ROLE}', n.oid, 'USAGE')
                    AND has_function_privilege('{r.UI_ROLE}', p.oid, 'EXECUTE')))
        UNION ALL
        SELECT 'schéma ' || n.nspname FROM pg_namespace AS n
            WHERE n.nspname IN ('tia', 'lab') AND (
                has_schema_privilege('{r.UI_ROLE}', n.oid, 'CREATE')
                OR has_schema_privilege('{r.UI_ROLE}', n.oid, 'USAGE') <> (n.nspname = 'tia'))
    )
    SELECT string_agg(item, ', ' ORDER BY item) INTO deviations FROM found;
    IF deviations IS NOT NULL THEN
        RAISE EXCEPTION 'droits de {r.UI_ROLE} différents de la liste exacte : %', deviations
            USING ERRCODE = 'insufficient_privilege';
    END IF;
END $$"""  # noqa: S608 - constantes du module roles


def _role_settings(action: str) -> str:
    """Réglages de ``tia_ui`` dans cette base seulement, comme ``tia_lab`` (0006) et ``tia_models`` (0008)."""
    statements = " ".join(
        f"EXECUTE format('ALTER ROLE {r.UI_ROLE} IN DATABASE %I {change}', current_database());"
        for change in (
            [f"SET {name} = ''{value}''" for name, value in r.UI_ROLE_SETTINGS.items()]
            if action == "SET"
            else [f"RESET {name}" for name in r.UI_ROLE_SETTINGS]
        )
    )
    return f"DO $$ BEGIN {statements} END $$"


def _revoke_everything() -> None:
    """Retire aussi les droits par colonne : ``REVOKE`` sur la table les emporte."""
    for kind in ("TABLES", "SEQUENCES", "FUNCTIONS"):
        op.execute(f"REVOKE ALL ON ALL {kind} IN SCHEMA tia, lab FROM {r.UI_ROLE}")
    op.execute(f"REVOKE ALL ON SCHEMA lab FROM {r.UI_ROLE}")


def upgrade() -> None:
    op.execute(_role_settings("SET"))
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute(SNAPSHOT_VIEW)
    op.execute(REGISTRY_VIEW)
    op.execute(f"REVOKE ALL ON {VIEW}, {REGISTRY} FROM PUBLIC")
    _revoke_everything()
    for table, columns in r.UI_COLUMN_GRANTS.items():
        op.execute(f"GRANT SELECT ({', '.join(columns)}) ON tia.{table} TO {r.UI_ROLE}")
    for view in r.UI_VIEW_COLUMNS:
        op.execute(f"GRANT SELECT ON tia.{view} TO {r.UI_ROLE}")
    op.execute(GUARD)
    op.execute("RESET ROLE")


_IDENTITY = ", ".join(f"'{table}'" for table in r.UI_IDENTITY_TABLES)

# Lit chaque table sous le verrou pris juste avant ; ``EXISTS`` s'arrête à la première ligne. Le message nomme la table
# seule : ni valeur, ni nombre de lignes.
REFUSE_IF_IDENTITY_ROWS = f"""DO $$ DECLARE name text; found boolean; BEGIN
    FOREACH name IN ARRAY ARRAY[{_IDENTITY}] LOOP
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
    op.execute(f"DROP VIEW {VIEW}, {REGISTRY}")
    _revoke_everything()
    for table in (*r.ALL_TABLES, "environment", *r.MODEL_TABLES, r.QUEUE_SUMMARY_VIEW):
        if table not in r.UI_IDENTITY_TABLES:  # jamais l'accès brut au numéro ni au serveur
            op.execute(f"GRANT SELECT ON tia.{table} TO {r.UI_ROLE}")
    op.execute(f"GRANT USAGE ON SCHEMA lab TO {r.UI_ROLE}")
    for table in (*r.LAB_REGISTRY_TABLES, *r.LAB_VISIBILITY_TABLES):
        op.execute(f"GRANT SELECT ON lab.{table} TO {r.UI_ROLE}")
    for signature in ("environment_kind()", "model_budget_committed(text)"):
        op.execute(f"GRANT EXECUTE ON FUNCTION tia.{signature} TO {r.UI_ROLE}")
    op.execute("RESET ROLE")
    op.execute(_role_settings("RESET"))
