# Migrations PostgreSQL

Les migrations Alembic vivent dans le paquet : `src/traderia/storage/db/migrations/` (révision `0001`, jalon 1.2).
Elles sont lancées par programme (`traderia db migrate`), jamais par `alembic` en ligne de commande. Chaque migration
est réversible et testée (montée, descente, remontée, base vide et peuplée) dans `tests/integration/test_pg_schema.py`.
Les rôles par compte de service et les droits (ajout seul, sécurité au niveau des lignes) sont créés par migration.
