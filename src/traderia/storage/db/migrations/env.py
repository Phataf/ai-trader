"""Environnement Alembic : la connexion est fournie par ``traderia.storage.db.migrate`` (jamais d'URL ni de mot de
passe dans un fichier de configuration)."""

from __future__ import annotations

from alembic import context

connection = context.config.attributes.get("connection")
if connection is None:
    raise RuntimeError("migrations lancées seulement par traderia.storage.db.migrate (connexion fournie)")

context.configure(connection=connection, target_metadata=None, transaction_per_migration=True)
with context.begin_transaction():
    context.run_migrations()
