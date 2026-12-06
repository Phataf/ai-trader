# ADR 0019 — Frugalité des appels d'IA et des agents

Statut : acceptée, 2026-12-05.

## Contexte

Le propriétaire demande de ne pas multiplier les appels d'IA ni les agents sans valeur ajoutée démontrée.

## Décision

- Par défaut, un seul modèle décide par rôle ; les autres tournent en ombre sur un échantillon et sous budget.
- Un nouvel agent, rôle ou modèle n'est activé qu'après une comparaison appariée qui montre une amélioration, ou une performance égale à moindre coût.
- Les tâches de tri à fort volume vont aux modèles les moins coûteux ; les appels répétitifs utilisent la mise en cache des fournisseurs ; les travaux du laboratoire passent en traitement par lots quand c'est possible.

## Conséquences

Les coûts d'IA restent proportionnés à la valeur mesurée.

## Alternatives écartées

Architecture multi-agents par défaut (coûts et complexité sans preuve d'apport).
