"""Droits de ``tia_ui`` vérifiés au démarrage de ``traderia api serve`` : une seule lecture du catalogue.

L'API ne lit que dix objets (migration 0012, vue des comptes revue à la 0014) : sept tables colonne par colonne
(``roles.UI_COLUMN_GRANTS``) et trois vues (``roles.UI_VIEW_COLUMNS``). Au démarrage, les droits **effectifs** de
``tia_ui`` (hérités de ``PUBLIC`` ou d'un autre rôle compris) sont comparés à cette liste, dans les deux sens, sur tous
les schémas hors système, comme le fait ``tests/integration/test_pg_ui_grants.py`` à la tête :

- lecture manquante ou en trop, colonne par colonne ;
- écriture de colonne (``INSERT``, ``UPDATE``, ``REFERENCES``) ; droit de table autre que ``SELECT`` sur une vue ;
- séquence, fonction exécutable ou accordée nommément ; schéma autre que ``tia`` en ``USAGE`` (``public`` exclu) ;
- appartenance à un autre rôle ; attribut de rôle (superutilisateur, création de base ou de rôle…).

Le moindre écart refuse le démarrage. Le refus nomme les objets, les colonnes et les droits, jamais une valeur : la
requête ne lit que le catalogue (``pg_class``, ``pg_attribute``, ``pg_proc``…), lisible par tout rôle. Elle n'écrit rien
et n'accorde rien ; l'API n'applique aucune migration. La révision du schéma, elle, n'est pas lisible par ``tia_ui``
(``alembic_version`` ne lui est pas accordée) : ``traderia db status``, geste du propriétaire, la donne.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final

from sqlalchemy import Connection, text

from traderia.storage.db import roles as r


def expected_reads(extra: Mapping[str, tuple[str, ...]] | None = None) -> frozenset[str]:
    """Colonnes que ``tia_ui`` doit lire, et seulement elles : ``tia.<relation>.<colonne>``. ``extra`` nomme les vues
    qu'une API attend en plus de la liste de l'API du propriétaire (``serve-sim`` : les vues de la simulation)."""
    return frozenset(
        f"tia.{relation}.{column}"
        for grants in (r.UI_COLUMN_GRANTS, r.UI_VIEW_COLUMNS, extra or {})
        for relation, columns in grants.items()
        for column in columns
    )


def _expected_values(extra: Mapping[str, tuple[str, ...]]) -> str:
    pairs = sorted(item.rsplit(".", 1) for item in expected_reads(extra))
    return ", ".join(f"('{relation}', '{column}')" for relation, column in pairs)


# Schémas hors système : ``tia``, ``lab``, ``public`` et tout schéma ajouté plus tard.
_USER: Final = "left(n.nspname, 3) <> 'pg_' AND n.nspname <> 'information_schema'"


# Une seule requête, catalogue seulement. ``CASE`` n'est pas nécessaire : chaque branche filtre son type de relation.
def _rights_sql(extra: Mapping[str, tuple[str, ...]]) -> str:
    views = ", ".join(f"'tia.{view}'" for view in sorted({**r.UI_VIEW_COLUMNS, **extra}))
    return f"""WITH expected(relation, col) AS (VALUES {_expected_values(extra)}),
relations AS (
    SELECT c.oid, c.relkind, n.nspname || '.' || c.relname AS relation
    FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace
    WHERE {_USER} AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
),
columns AS (
    SELECT t.oid, t.relation, a.attnum, a.attname::text AS col
    FROM relations AS t JOIN pg_attribute AS a ON a.attrelid = t.oid
    WHERE t.relkind <> 'S' AND a.attnum > 0 AND NOT a.attisdropped
),
readable AS (
    SELECT relation, col FROM columns WHERE has_column_privilege(:role, oid, attnum, 'SELECT')
),
found(item) AS (
    SELECT 'lecture manquante ' || relation || '.' || col
        FROM (SELECT relation, col FROM expected EXCEPT SELECT relation, col FROM readable) AS missing
    UNION ALL
    SELECT 'lecture en trop ' || relation || '.' || col
        FROM (SELECT relation, col FROM readable EXCEPT SELECT relation, col FROM expected) AS extra
    UNION ALL
    SELECT 'écriture ' || k.relation || '.' || k.col || ':' || p.priv
        FROM columns AS k CROSS JOIN unnest(ARRAY['INSERT', 'UPDATE', 'REFERENCES']) AS p(priv)
        WHERE has_column_privilege(:role, k.oid, k.attnum, p.priv)
    UNION ALL
    SELECT 'table ' || t.relation || ':' || p.priv
        FROM relations AS t
        CROSS JOIN unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER']) AS p(priv)
        WHERE t.relkind <> 'S' AND has_table_privilege(:role, t.oid, p.priv)
            AND NOT (p.priv = 'SELECT' AND t.relation IN ({views}))
    UNION ALL
    SELECT 'séquence ' || s.relation
        FROM (SELECT oid, relation FROM relations WHERE relkind = 'S' OFFSET 0) AS s
        WHERE has_sequence_privilege(:role, s.oid, 'USAGE, SELECT, UPDATE')
    UNION ALL
    SELECT 'fonction ' || f.signature
        FROM (
            SELECT p.oid, p.oid::regprocedure::text AS signature, n.oid AS nsp, p.prorettype
            FROM pg_proc AS p JOIN pg_namespace AS n ON n.oid = p.pronamespace
            WHERE {_USER}
        ) AS f
        WHERE (f.prorettype <> 'trigger'::regtype AND has_schema_privilege(:role, f.nsp, 'USAGE')
                AND has_function_privilege(:role, f.oid, 'EXECUTE'))
            OR EXISTS (
                SELECT 1 FROM pg_proc AS g CROSS JOIN LATERAL aclexplode(g.proacl) AS a
                JOIN pg_roles AS o ON o.oid = a.grantee WHERE g.oid = f.oid AND o.rolname = :role
            )
    UNION ALL
    SELECT 'schéma ' || n.nspname || ':' || p.priv
        FROM pg_namespace AS n CROSS JOIN unnest(ARRAY['USAGE', 'CREATE']) AS p(priv)
        WHERE {_USER} AND n.nspname <> 'public' AND has_schema_privilege(:role, n.oid, p.priv)
            AND NOT (n.nspname = 'tia' AND p.priv = 'USAGE')
    UNION ALL
    SELECT 'schéma tia:USAGE manquant'
        WHERE NOT EXISTS (
            SELECT 1 FROM pg_namespace AS n WHERE n.nspname = 'tia' AND has_schema_privilege(:role, n.oid, 'USAGE')
        )
    UNION ALL
    SELECT 'membre de ' || g.rolname
        FROM pg_auth_members AS m JOIN pg_roles AS g ON g.oid = m.roleid
        JOIN pg_roles AS o ON o.oid = m.member WHERE o.rolname = :role
    UNION ALL
    SELECT 'attribut ' || a.name
        FROM pg_roles AS o CROSS JOIN LATERAL (VALUES ('superutilisateur', o.rolsuper),
            ('création de base', o.rolcreatedb), ('création de rôle', o.rolcreaterole),
            ('contournement des lignes', o.rolbypassrls), ('réplication', o.rolreplication)) AS a(name, held)
        WHERE o.rolname = :role AND a.held
)
SELECT item FROM found ORDER BY item"""  # noqa: S608 - constantes du module roles, aucune donnée extérieure


RIGHTS_SQL: Final = _rights_sql({})
SIMULATION_RIGHTS_SQL: Final = _rights_sql(r.UI_SIMULATION_VIEW_COLUMNS)
SIMULATION_VIEW_MESSAGE: Final = (
    "les vues de la simulation sont ouvertes à tia_ui sur cette base : la lire par « traderia api serve-sim », "
    "« api serve » ne les attend pas"
)
SHOWN_DEVIATIONS: Final = 5


def rights_deviations(connection: Connection, role: str = r.UI_ROLE) -> list[str]:
    """Écarts entre les droits effectifs de ``role`` et la liste exacte ; vide si aucun."""
    return [str(item) for item in connection.execute(text(RIGHTS_SQL), {"role": role}).scalars()]


def simulation_rights_deviations(connection: Connection, role: str = r.UI_ROLE) -> list[str]:
    """Les mêmes, pour l'API de simulation : la liste exacte plus les vues de la simulation, dans les deux sens."""
    return [str(item) for item in connection.execute(text(SIMULATION_RIGHTS_SQL), {"role": role}).scalars()]


def rights_refusal(deviations: Sequence[str], role: str = r.UI_ROLE) -> str:
    """Message de refus : noms d'objets, de colonnes et de droits seulement, coupé au-delà de ``SHOWN_DEVIATIONS``."""
    shown = ", ".join(deviations[:SHOWN_DEVIATIONS])
    rest = len(deviations) - SHOWN_DEVIATIONS
    more = f", et {rest} autre{'s' if rest > 1 else ''}" if rest > 0 else ""
    count = f"{len(deviations)} écart{'s' if len(deviations) > 1 else ''}"
    unexpected_views = any(
        item.startswith(f"lecture en trop tia.{view}.") for item in deviations for view in r.UI_SIMULATION_VIEW_COLUMNS
    )
    cause = SIMULATION_VIEW_MESSAGE if unexpected_views else "schéma antérieur à la 0012 ou droits modifiés"
    return (
        f"droits de {role} différents de la liste exacte ({count} : {shown}{more}) : {cause} ; "
        "l'API n'applique aucune migration"
    )


__all__ = [
    "RIGHTS_SQL",
    "SHOWN_DEVIATIONS",
    "SIMULATION_RIGHTS_SQL",
    "SIMULATION_VIEW_MESSAGE",
    "expected_reads",
    "rights_deviations",
    "rights_refusal",
    "simulation_rights_deviations",
]
