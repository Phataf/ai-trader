# ADR 0006 — Séparation démo/réel et déverrouillage du réel

Statut : acceptée, 2026-12-05.

## Contexte

Le système doit être compatible avec un compte réel dès le départ, sans activation accidentelle possible.

## Décision

- Mode porté par la configuration et vérifié à chaque ordre contre `account_info().trade_mode`, le serveur et le numéro de compte ; tout écart bloque et alerte.
- Le mode réel exige ensemble : document de déverrouillage signé par la clé du propriétaire (compte, serveur, fenêtre de 30 jours au plus) ; instance de connecteur distincte et configuration distincte ; mot de passe saisi par le propriétaire dans le coffre-fort ; `TRADERIA_MODE=REAL` sur cette seule instance ; mandat REAL valide.
- Aucun code, test, script ou prompt ne crée ces éléments. Les tests vérifient que chaque élément manquant suffit à refuser le démarrage.
- Les ordres de recette (`ACCEPTANCE_TEST`) sont refusés en réel par les contrats.

## Conséquences

Le passage au réel est un acte délibéré du propriétaire, traçable dans l'audit.

## Alternatives écartées

Simple drapeau de configuration (trop facile à basculer par erreur).
