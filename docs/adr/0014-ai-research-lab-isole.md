# ADR 0014 — AI Research Lab isolé

Statut : acceptée, 2026-12-05.

## Contexte

Le laboratoire doit chercher en permanence, y compris marchés fermés, sans jamais pouvoir agir sur un compte.

## Décision

- Service `traderia-lab` sous `svc-tia-lab`, priorité basse ; schéma de base `lab` ; lecture seule sur des vues et des copies des données de marché et du journal des trades ; aucun accès au connecteur, au contrôle, au coffre-fort d'exécution.
- Registre d'expériences préenregistrées, bibliothèque de stratégies versionnée, mémoire des connaissances avec preuves.
- Accès aux modèles par la passerelle de modèles, aux publications et données par le gestionnaire de sources, sous budget.
- Ses productions sont des propositions ; l'activation passe par les portes et par le propriétaire.

## Conséquences

Le laboratoire peut se tromper ou être manipulé par un contenu externe sans conséquence directe sur un compte.

## Alternatives écartées

Laboratoire dans le même processus que l'agent (isolement impossible).
