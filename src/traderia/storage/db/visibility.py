"""Tables de contrats que le rôle connecté ne voit pas entièrement.

``backup.verify_database`` trouve ses tables de contrats dans ``information_schema``, qui ne montre que celles où le
rôle a un droit : sous un rôle de service, une table cachée serait oubliée sans bruit. Le catalogue ``pg_catalog`` les
montre toutes. Une table dont la sécurité au niveau des lignes s'applique au rôle compte aussi comme cachée : il n'en
verrait qu'une partie.

Les droits se demandent par **numéro** de colonne, jamais par nom. PostgreSQL ne garantit pas l'ordre des conditions :
selon les statistiques du catalogue, il peut essayer ce filtre sur des tables que les jointures écarteraient. Par nom,
une table sans la colonne lève une erreur ; par numéro, la réponse est ``NULL``. Un ``NULL`` compte comme caché.
"""

from __future__ import annotations

from sqlalchemy import Engine, text

_HIDDEN = """
SELECT c.relname
FROM pg_catalog.pg_class AS c
JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
JOIN pg_catalog.pg_attribute AS h ON h.attrelid = c.oid AND h.attname = 'payload_sha256' AND NOT h.attisdropped
LEFT JOIN pg_catalog.pg_attribute AS p ON p.attrelid = c.oid AND p.attname = 'payload' AND NOT p.attisdropped
WHERE n.nspname = 'tia' AND c.relkind IN ('r', 'p')
  AND (
    pg_catalog.has_column_privilege(c.oid, h.attnum, 'SELECT') IS NOT TRUE
    OR pg_catalog.has_column_privilege(c.oid, p.attnum, 'SELECT') IS NOT TRUE
    OR pg_catalog.row_security_active(c.oid)
  )
"""


def hidden_contract_tables(engine: Engine) -> frozenset[str]:
    with engine.connect() as connection:
        return frozenset(str(name) for name in connection.execute(text(_HIDDEN)).scalars())


__all__ = ["hidden_contract_tables"]
