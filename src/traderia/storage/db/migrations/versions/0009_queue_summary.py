"""Agrégats des files pour l'interface de supervision (chantier 4, jalon 4.2 ; schéma approuvé par la coordination
le 2026-12-08).

``tia.queue_summary`` donne, par file et par statut non terminé (``ready``, ``claimed``, ``dead``), un nombre de
messages, trois instants (plus ancienne création, plus ancienne disponibilité, plus proche fin de bail) et le plus
grand nombre de tentatives. Jamais le contenu d'un message : ``body_json``, ``dedup_key``, ``producer``,
``claimed_by``, ``last_error`` (texte libre) et ``message_id`` ne sont pas exposés. Aucun ``now()`` dans la vue :
l'API compare les instants à son horloge injectée.

- Lecteur : ``tia_ui`` seul (``roles.QUEUE_SUMMARY_READERS``) ; ``PUBLIC`` n'a aucun droit. Une vue d'agrégats n'est
  pas modifiable : aucune écriture possible par elle.
- La vue s'exécute avec les droits de son propriétaire ``tia_owner`` (``security_invoker`` absent) : elle voit toutes
  les lignes de ``tia.queue_messages`` alors que ``tia_ui``, sans entrée dans ``tia.queue_acl``, n'en voit aucune en
  lecture directe. **Dépendance** : la sécurité au niveau des lignes de ``tia.queue_messages`` n'est pas forcée
  (``relforcerowsecurity = false``). Si elle l'était un jour (``FORCE ROW LEVEL SECURITY``), la vue rendrait zéro
  ligne sans erreur ; un test d'intégration vérifie ce drapeau.
- ``security_barrier`` : aucun prédicat de l'appelant n'est évalué sous l'agrégation (défense en profondeur).
- Limite connue : balayage complet des lignes non terminées ; les index partiels couvrent ``ready`` et ``claimed``,
  aucun index sur ``dead`` (volumes faibles, décision de la coordination). L'API lit sous ``statement_timeout`` dans
  une transaction en lecture seule.
- Une file sans message non terminé n'apparaît pas : l'API la complète à zéro seulement si la vue a été lue ; vue
  absente ou illisible = « non déployée » ou « indisponible », jamais zéro.

Revision ID: 0009
Revises: 0008 (tête de main après la fusion de la 0008 du chantier 3, PR n°33 ; numéro définitif selon l'ordre
d'arrivée, docs/chantiers/COORDINATION.md § 4)
"""

from __future__ import annotations

from alembic import op

from traderia.storage.db import roles as r

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

VIEW = """CREATE VIEW tia.queue_summary WITH (security_barrier = true) AS
    SELECT queue, status,
           count(*)::bigint AS messages,
           min(created_at) AS oldest_created_at,
           min(available_at) AS oldest_available_at,
           min(lease_until) AS earliest_lease_until,
           max(attempts) AS max_attempts_seen
    FROM tia.queue_messages
    WHERE status <> 'done'
    GROUP BY queue, status"""


def upgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute(VIEW)
    op.execute(f"REVOKE ALL ON tia.{r.QUEUE_SUMMARY_VIEW} FROM PUBLIC")
    op.execute(f"GRANT SELECT ON tia.{r.QUEUE_SUMMARY_VIEW} TO {', '.join(r.QUEUE_SUMMARY_READERS)}")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute(f"DROP VIEW tia.{r.QUEUE_SUMMARY_VIEW}")
    op.execute("RESET ROLE")
