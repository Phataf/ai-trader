# Avancement du projet

À lire en premier à chaque session (voir `CLAUDE.md`, « Continuité entre sessions »). Mis à jour le 2026-12-06.

## Où en est-on

| Élément | État |
| --- | --- |
| Version | **0.3.0** (contrats v1 figés, ADR 0022 à 0030 acceptées), sur la branche du gel, en attente de fusion |
| Lot en cours | Lot 1 — socle d'exécution et collecte en démo |
| Jalon en cours | **1.0 — socle du dépôt et gel des contrats** : terminé, **en attente de la fusion du gel par le propriétaire** |
| Branche | `lot1/jalon-1.0-gel` (depuis `main` = `94c3a1b`) |
| Pull request | PR n°1, n°2, n°3 fusionnées par le propriétaire ; la n°3 après CI verte sur son dernier commit `48574b2`. **PR n°4** (gel 0.3.0) ouverte, à fusionner par le propriétaire après CI verte sur son dernier commit |
| Protection de `main` | Ensemble de règles `main-protegee` (28869258) appliqué le 2026-12-06 : PR obligatoire, trois contrôles requis sur le dernier commit, branche à jour, ni force-push ni suppression, aucun contournement, aucune approbation exigée |
| Visibilité | Dépôt **public** ; passage en privé demandé, en attente du choix d'option (protection perdue sur GitHub Free) |
| Prochain point d'arrêt | Fusion de la PR n°4 par le propriétaire ; puis début du jalon 1.1 (plan validé) |
| Rapports | `docs/reports/jalon-1.0.md` ; revue avant gel et finalisation : `docs/reports/2026-12-06-revue-avant-gel.md` (§13, §14) |

## Jalons

| Jalon | État |
| --- | --- |
| Cadrage, kit 0.1.0 et 0.2.0 | Terminé (commit `2d99d4a`) |
| Audit Claude Code Online | Terminé ; copie et suivi des corrections : `docs/reports/2026-12-06-audit-claude-code-online.md` |
| État des lieux Claude Code Desktop | Terminé le 2026-12-06 |
| 1.0 Socle du dépôt et gel des contrats | Terminé : C1 à C8, ADR 0022 à 0030 acceptées, revue, finalisation, gel 0.3.0 (fusion en attente) |
| 1.1 à 1.12 | Non commencés ; plan du 1.1 validé, début après la fusion du gel |

## Décisions du propriétaire consignées

- 2026-12-06 : corrections C1 à C8 et ADR 0022 à 0025 validées sur le principe ; numérotation 0026 et suivantes
  reconstituée (0026 double verrou du réel, 0027 gardien et mandat, 0028 objectifs et limites de perte, 0029
  environnement local) ; acceptation formelle des ADR au gel.
- PostgreSQL 16 dans Docker ; PostgreSQL 18 existant conservé intact ; aucune installation sans accord ; pas de VPS
  pour l'instant.
- 2026-12-06 (revue avant gel) : installation de GitHub CLI et de Gitleaks autorisée et faite ; PostgreSQL 16 validé
  dans Docker (démarrage au jalon 1.2) ; ouverture de la PR autorisée ; `.wslconfig` : proposition à présenter avant
  toute modification ; S1 à S3 à préparer, MT5 installé plus tard ; orientation validée provisoirement.
- 2026-12-06 (finalisation du jalon 1.0) : les 8 corrections complémentaires sont validées. Décisions :
  - aucune fusion automatique : le propriétaire valide chaque PR après la CI et le rapport ;
  - PostgreSQL : port 5434 validé, volume dédié, image épinglée, 1 Go et 2 processeurs ; démarrage au jalon 1.2 ;
  - WSL2 : principe validé (6 Go, 4 processeurs, 2 Go d'échange, récupération de mémoire), sauvegarde préalable,
    aucun redémarrage de WSL2 ou de Docker sans autorisation explicite ;
  - S1 à S3 définies par le propriétaire (session 0 et RDP ; `keyring` et DPAPI ; plusieurs processus sur un
    terminal). Le repli de S1 est soumis à une analyse de sécurité. Le poste passe d'abord, puis le VPS ; aucune
    réussite sans preuve ;
  - trois expériences de démo indépendantes (A déterministe, B hybride, C agent), chacune avec 100 USD virtuels,
    son mandat et son budget, plus une vue consolidée sans double comptage ;
  - en réel, un compte par mandat et un budget global de perte couvrant tous les mandats réels (ADR 0030).
- 2026-12-06 (validation définitive) :
  - gel des contrats v1, ADR 0022 à 0030 et version 0.3.0 validés, sous réserve de la CI de la PR n°3 (remplie) ;
  - protection de `main` autorisée et appliquée, sans approbation exigée ;
  - dépôt à passer en privé : procédure et conséquences présentées, alternatives à choisir avant tout changement ;
  - A, B et C : 100 USD de capital virtuel et 100 USD de budget de perte chacune, conditions comparables, coûts
    communs comptés une fois ; aucun budget réel autorisé ;
  - WSL2 : paramètres validés, application reportée avant le jalon 1.2 ;
  - PostgreSQL 16 dans Docker, port 5434 : confirmé définitivement ;
  - plan du jalon 1.1 en huit étapes validé, avec tests de redémarrage, persistance, rotation, expiration, rejeu et
    concurrence.

## Résultats de vérification réellement exécutés (poste Windows, 2026-12-06)

Après le gel 0.3.0 (branche `lot1/jalon-1.0-gel`) : `uv sync --locked`, `uv lock --check` ; version 0.3.0 ; 320
tests réussis, couverture 98 % ; ruff, format, mypy strict, lint-imports (7) propres ; 70 schémas inchangés ;
Gitleaks sans fuite (historique et modifications indexées). CI de la PR n°3 verte sur `48574b2` ; CI de `main`
(`94c3a1b`) verte.

Après la finalisation (branche `lot1/jalon-1.0-finalisation`, avant commit) :
- `uv lock --check` ;
- `pytest -m "not demo"` : 320 réussis, couverture 98 % ; branches critiques « en attente » ;
- ruff et ruff format propres ; mypy strict sans erreur ; lint-imports : 7 contrats respectés ; 70 schémas à jour ;
- Gitleaks 8.29.1 : aucune fuite dans l'historique ni dans les modifications indexées. `gitleaks dir` relève 26
  signalements, tous dans `.venv` (ignoré par git, bibliothèques tierces) ; aucune exclusion ajoutée ;
- port 5434 libre (aucune écoute, aucun conteneur).

Après la revue : `uv lock --check` ; `pytest -m "not demo"` : 289 réussis, couverture 97 % ; branches critiques :
« en attente » ; ruff et ruff format : propres ; mypy strict (63 fichiers) : aucune erreur ; lint-imports : 7
contrats respectés ; 64 schémas à jour ; Gitleaks 8.29.1 : aucune fuite dans l'historique ni dans les modifications
en cours. CI GitHub : verte sur Linux et Windows (Gitleaks compris) pour `5e7ef4f`, `044daa6` et la PR n°2
(`aaa5e92`, exécution 47648080782).

## Anomalies ouvertes

Voir `docs/NEXT_STEPS.md` pour l'ordre de traitement.

- Terminal MetaTrader 5 et MetaEditor non installés sur le poste (procédure : `docs/runbook/install-poste-dev.md`).
- Protection de `main` liée à la visibilité publique : elle serait perdue en passant le dépôt en privé sur GitHub Free.
- `gitleaks-action@v2` annoncée en fin de vie par son auteur (migration vers la v3 à autoriser).
- PostgreSQL 16 du projet non démarré (fichier prêt : `ops/dev/docker-compose.yml`, port 5434 ; 5433 est pris par
  le projet Epicure).
- Hypothèses H-ACC-01, H-ACC-02, H-SYM-01, H-SYM-02, H-RATE-01, H-VAULT-01, H-MT5-01, H-MT5-02 non vérifiées
  (`docs/runbook/xm-facts.md`).
- Expériences S1 à S3 (définitions du propriétaire) et V1 à V3 non exécutées : `docs/runbook/experiences-s1-s3.md`.
- `.wslconfig` (global, écrit par le projet BRVM : 10 Go, 6 processeurs, 4 Go d'échange) sauvegardé dans
  `.wslconfig.brvm-2026-12-06`, inchangé ; application de `ops/dev/wslconfig.proposed.ini` en attente d'autorisation
  (arrête WSL2 et tous les conteneurs).
- Mandats d'exemple A, B et C pas encore alignés pour la comparabilité (cycle, univers, positions).
