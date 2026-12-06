# ADR 0018 — Observabilité : journaux structurés, audit chaîné, métriques

Statut : acceptée, 2026-12-05.

## Contexte

Il faut reconstituer après coup chaque décision et chaque ordre, et détecter toute altération du journal.

## Décision

- Journaux JSON (structlog) avec identifiants de corrélation, rotation, filtre de rédaction.
- Journal d'audit en ajout seul dans PostgreSQL, chaîné par empreintes SHA-256 ; vérification quotidienne et à la demande.
- Métriques de santé (connexions, files, latences, débits, collecte) exposées à l'API et suivies par une supervision externe.

## Conséquences

Toute suppression ou modification d'un événement d'audit est détectée.

## Alternatives écartées

Journaux texte seuls (non exploitables, non vérifiables).
