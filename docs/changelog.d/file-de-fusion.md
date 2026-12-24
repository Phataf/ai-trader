## [Non publié] — 2026-12-24, file de fusion des PR

- Outillage : `scripts/merge_queue` met à jour et fusionne, dans l'ordre et sans IA, les seules PR d'une liste approuvée
  par le propriétaire, au commit approuvé. ADR, contrats, migrations, limites, règles de travail et contrôles restent
  fusionnés par lui seul. Le workflow est inerte tant qu'il ne l'a pas réglé et ouvert. Aucune protection de `main` ne
  change.
- Documentation : une PR écrit sa ligne de journal dans une fiche de `docs/changelog.d/`, plus dans `CHANGELOG.md`.
- `ops/github/ruleset-main.json` contient le contrôle `ui`, déjà exigé par GitHub.
