## [Non publié] — 2026-12-25, file de fusion des PR

- Outillage : `scripts/merge_queue` met à jour et fusionne, dans l'ordre et sans IA, les seules PR d'une liste
  approuvée par le propriétaire, au commit approuvé. La liste peut autoriser, PR par PR, la sortie du brouillon et
  l'adoption d'ADR, de contrats ou de migrations. Limites, règles de travail et contrôles restent fusionnés par lui
  seul. Une panne de GitHub avant le code du projet est relancée, jamais un vrai échec. Le workflow est inerte tant
  qu'il ne l'a pas réglé et ouvert. Aucune protection de `main` ne change.
- Documentation : une PR écrit sa ligne de journal dans une fiche de `docs/changelog.d/`, plus dans `CHANGELOG.md`.
- `ops/github/ruleset-main.json` contient le contrôle `ui`, déjà exigé par GitHub.
