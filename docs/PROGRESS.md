# Avancement du projet

À lire en premier à chaque session (voir `CLAUDE.md`, « Continuité entre sessions »). Mis à jour le 2026-12-06.

## Où en est-on

| Élément | État |
| --- | --- |
| Version | 0.2.0 cohérente ; entrée « Non publié » du CHANGELOG, qui deviendra 0.3.0 au gel des contrats |
| Lot en cours | Lot 1 — socle d'exécution et collecte en démo |
| Jalon en cours | **1.0 — socle du dépôt et gel des contrats** : réalisé et revu, **en attente du gel par le propriétaire** |
| Branche | `lot1/jalon-1.0-contrats` (depuis `main` = `2d99d4a`), poussée sur `origin` |
| Pull request | PR n°1 **fusionnée dans `main`** par le propriétaire (2026-12-06 11:39 UTC, CI verte Linux et Windows, `main` = `044daa6`) ; **PR n°2** (https://github.com/Phataf/ai-trader/pull/2, commits de la revue) ouverte, fusionnable, CI verte Linux et Windows ; en attente du gel et de la fusion par le propriétaire |
| Prochain point d'arrêt | **gel des contrats** : validation des contrats v1, des ADR 0022 à 0029 et du plan du jalon 1.1, après lecture de la CI |
| Rapports | `docs/reports/jalon-1.0.md` ; revue avant gel : `docs/reports/2026-12-06-revue-avant-gel.md` |

## Jalons

| Jalon | État |
| --- | --- |
| Cadrage, kit 0.1.0 et 0.2.0 | Terminé (commit `2d99d4a`) |
| Audit Claude Code Online | Terminé ; copie et suivi des corrections : `docs/reports/2026-12-06-audit-claude-code-online.md` |
| État des lieux Claude Code Desktop | Terminé le 2026-12-06 |
| 1.0 Socle du dépôt et gel des contrats | Réalisé (C1 à C8, ADR 0022 à 0029, hygiène) ; revue avant gel faite (8 écarts corrigés) ; gel en attente |
| 1.1 à 1.12 | Non commencés ; 1.1 ne commence qu'après le gel |

## Décisions du propriétaire consignées

- 2026-12-06 : corrections C1 à C8 et ADR 0022 à 0025 validées sur le principe ; numérotation 0026 et suivantes
  reconstituée (0026 double verrou du réel, 0027 gardien et mandat, 0028 objectifs et limites de perte, 0029
  environnement local) ; acceptation formelle des ADR au gel.
- PostgreSQL 16 dans Docker ; PostgreSQL 18 existant conservé intact ; aucune installation sans accord ; pas de VPS
  pour l'instant.
- 2026-12-06 (revue avant gel) : installation de GitHub CLI et de Gitleaks autorisée et faite ; PostgreSQL 16 validé
  dans Docker (démarrage au jalon 1.2) ; ouverture de la PR autorisée ; `.wslconfig` : proposition à présenter avant
  toute modification ; S1 à S3 à préparer, MT5 installé plus tard ; orientation validée provisoirement.

## Résultats de vérification réellement exécutés (poste Windows, 2026-12-06)

Après la revue : `uv lock --check` ; `pytest -m "not demo"` : 289 réussis, couverture 97 % ; branches critiques :
« en attente » ; ruff et ruff format : propres ; mypy strict (63 fichiers) : aucune erreur ; lint-imports : 7
contrats respectés ; 64 schémas à jour ; Gitleaks 8.29.1 : aucune fuite dans l'historique ni dans les modifications
en cours. CI GitHub : verte sur Linux et Windows (Gitleaks compris) pour `5e7ef4f`, `044daa6` et la PR n°2
(`aaa5e92`, exécution 47648080782).

## Anomalies ouvertes

Voir `docs/NEXT_STEPS.md` pour l'ordre de traitement.

- Terminal MetaTrader 5 et MetaEditor non installés sur le poste (procédure : `docs/runbook/install-poste-dev.md`).
- `main` ne contient pas encore les corrections de la revue (PR n°2 ouverte, non fusionnée) ; `main` n'a pas de
  protection de branche exigeant la CI.
- PostgreSQL 16 du projet non démarré (fichier prêt : `ops/dev/docker-compose.yml`, port 5434 ; 5433 est pris par
  le projet Epicure).
- Hypothèses H-ACC-01, H-ACC-02, H-SYM-01, H-SYM-02, H-RATE-01, H-VAULT-01 non vérifiées
  (`docs/runbook/xm-facts.md`).
- Expériences S1 à S3 non exécutées ; leur définition d'origine n'a pas été transmise (définition reconstituée à
  confirmer : `docs/runbook/experiences-s1-s3.md`).
- `.wslconfig` (fichier global, écrit par le projet BRVM : 10 Go, 6 processeurs) : proposition en attente.
