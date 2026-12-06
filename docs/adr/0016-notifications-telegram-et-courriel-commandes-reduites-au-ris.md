# ADR 0016 — Notifications Telegram et courriel, commandes réduites au risque

Statut : acceptée, 2026-12-05.

## Contexte

Le propriétaire veut être alerté sur téléphone et garder sous son contrôle exclusif les opérations sensibles.

## Décision

- Telegram (bot, liste blanche d'identifiants de discussion) et courriel (SMTP chiffré) ; alertes dédupliquées et limitées.
- Commandes Telegram acceptées : état, pause, arrêt d'urgence. Toute commande qui augmente le risque ou réarme est refusée.
- Secrets (jeton, mot de passe SMTP) au coffre-fort de `svc-tia-ops`.

## Conséquences

Un téléphone perdu permet au pire d'arrêter le système.

## Alternatives écartées

Pilotage complet par messagerie (opérations sensibles hors de l'interface sécurisée).
