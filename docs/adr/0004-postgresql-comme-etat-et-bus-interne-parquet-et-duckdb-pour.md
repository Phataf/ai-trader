# ADR 0004 — PostgreSQL comme état et bus interne ; Parquet et DuckDB pour les données de marché

Statut : acceptée, 2026-12-05.

## Contexte

Il faut un état transactionnel (intentions, décisions, commandes, audit), une communication fiable entre processus, et un stockage efficace de millions de ticks, sans multiplier les composants sur un seul VPS.

## Décision

- PostgreSQL 16 : état, files de messages (`SELECT ... FOR UPDATE SKIP LOCKED`, réveil par `LISTEN/NOTIFY`), registres, audit. Chaque ligne de file stocke le contrat JSON validé et des colonnes indexées. Migrations Alembic. Un rôle par compte de service.
- Données de marché : Parquet (zstd) partitionné `{origine}/{compte}/{nature}/{symbole}/{AAAA}/{MM}/{JJ}`, fichiers horaires compactés chaque jour ; DuckDB pour l'analyse et le laboratoire, sur des copies.

## Conséquences

Pas de courtier de messages à exploiter. Le débit visé (quelques ordres par minute) est très en dessous des limites de PostgreSQL.

## Alternatives écartées

Redis ou NATS (composant de plus, Redis non officiel sous Windows) ; TimescaleDB (installation plus lourde sous Windows).
