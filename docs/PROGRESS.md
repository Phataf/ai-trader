# Avancement du projet

À lire en premier à chaque session (voir `CLAUDE.md`, « Continuité entre sessions »). Mis à jour le 2026-12-06.

## Où en est-on

| Élément | État |
| --- | --- |
| Version | 0.2.0 cohérente ; entrée « Non publié » du CHANGELOG, qui deviendra 0.3.0 au gel des contrats |
| Lot en cours | Lot 1 — socle d'exécution et collecte en démo |
| Jalon en cours | **1.0 — socle du dépôt et gel des contrats** : réalisé, **en attente de validation du propriétaire** |
| Branche | `lot1/jalon-1.0-contrats` (depuis `main` = `2d99d4a`), poussée sur `origin` |
| Pull request | à ouvrir par le propriétaire vers `main` (GitHub CLI absent du poste) ; aucune fusion automatique |
| Prochain point d'arrêt | **gel des contrats** : validation des contrats v1, des ADR 0022 à 0029 et du plan du jalon 1.1 |
| Rapport du jalon | `docs/reports/jalon-1.0.md` |

## Jalons

| Jalon | État |
| --- | --- |
| Cadrage, kit 0.1.0 et 0.2.0 | Terminé (commit `2d99d4a`) |
| Audit Claude Code Online | Terminé ; copie et suivi des corrections : `docs/reports/2026-12-06-audit-claude-code-online.md` |
| État des lieux Claude Code Desktop | Terminé le 2026-12-06 |
| 1.0 Socle du dépôt et gel des contrats | Réalisé (C1 à C8, ADR 0022 à 0029, hygiène) ; gel en attente de validation |
| 1.1 à 1.12 | Non commencés ; 1.1 ne commence qu'après le gel |

## Décisions du propriétaire consignées

- 2026-12-06 : corrections C1 à C8 et ADR 0022 à 0025 validées sur le principe ; numérotation 0026 et suivantes
  reconstituée (0026 double verrou du réel, 0027 gardien et mandat, 0028 objectifs et limites de perte, 0029
  environnement local) ; acceptation formelle des ADR au gel.
- PostgreSQL 16 dans Docker ; PostgreSQL 18 existant conservé intact ; aucune installation sans accord ; pas de VPS
  pour l'instant.

## Résultats de vérification réellement exécutés (poste Windows, 2026-12-06)

`uv lock --check` ; `pytest -m "not demo"` : 257 réussis, couverture 94,12 % ; contrôle des branches critiques :
composants « en attente » (aucune branche encore) ; ruff et ruff format : propres ; mypy strict (62 fichiers : src,
tests, scripts) : aucune erreur ; lint-imports : 7 contrats respectés ; 64 schémas à jour ; recherche de motifs de
secrets : aucune occurrence. Gitleaks non exécuté localement (absent) : il tournera en CI.

## Anomalies ouvertes

Voir `docs/NEXT_STEPS.md` pour l'ordre de traitement.

- Terminal MetaTrader 5 et MetaEditor non installés sur le poste (procédure : `docs/runbook/install-poste-dev.md`).
- `gh` et `gitleaks` non installés sur le poste.
- PostgreSQL 16 du projet non démarré (fichier prêt : `ops/dev/docker-compose.yml`).
- CI GitHub Actions jamais exécutée sur cette branche : à constater à l'ouverture de la PR.
- Hypothèses H-ACC-01, H-SYM-01, H-SYM-02, H-RATE-01, H-VAULT-01 non vérifiées (`docs/runbook/xm-facts.md`).
- Image `postgres:16` à épingler par empreinte après le premier téléchargement.
