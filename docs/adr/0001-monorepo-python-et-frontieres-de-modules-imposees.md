# ADR 0001 — Monorepo Python et frontières de modules imposées

Statut : acceptée, 2026-12-05.

## Contexte

Le système compte une dizaine de composants (connecteur, contrôle, agent, laboratoire, passerelles, interface) développés en parallèle avec Claude Code. Sans frontières vérifiées, un raccourci (l'agent qui importe le connecteur, par exemple) détruirait la séparation entre décision et contrôle.

## Décision

- Un seul dépôt, un paquet Python `traderia` (Python 3.13), gestion par `uv`, interface web dans `ui/`, gardien dans `mql5/`.
- Le noyau `traderia.core` (contrats, identifiants, signatures, ports) ne dépend d'aucun autre paquet du projet.
- Les frontières sont des contrats `import-linter` exécutés en CI et en pré-commit : seul `traderia.mt5` importe `MetaTrader5` ; l'agent, le laboratoire et les stratégies n'importent ni `traderia.mt5`, ni `traderia.vault`, ni `traderia.control` ; le contrôle n'importe aucun composant d'IA.
- Qualité : ruff, mypy strict, pytest ; couverture d'au moins 85 %, 95 % sur `control` et sur la machine à états de la passerelle.

## Conséquences

Un composant ne peut en utiliser un autre que par un contrat publié. Le travail parallèle par worktree est possible dès que les contrats sont figés.

## Alternatives écartées

Plusieurs dépôts (coordination de versions trop lourde pour une personne) ; frontières par convention seulement (non vérifiables).
