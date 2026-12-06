# Avancement du projet

À lire en premier à chaque session (voir `CLAUDE.md`, « Continuité entre sessions »). Mis à jour le 2026-12-06.

## Où en est-on

| Élément | État |
| --- | --- |
| Version | 0.2.0 cohérente ; entrée « Non publié » du CHANGELOG, qui deviendra 0.3.0 au gel des contrats |
| Lot en cours | Lot 1 — socle d'exécution et collecte en démo |
| Jalon en cours | **1.0 — socle du dépôt et gel des contrats** : réalisé, revu et finalisé (ADR 0030), **en attente du gel par le propriétaire** |
| Branche | `lot1/jalon-1.0-finalisation` (depuis `main` = `e8a88f7`) ; `lot1/jalon-1.0-contrats` est entièrement fusionnée |
| Pull request | PR n°1 fusionnée (11:39 UTC) ; PR n°2 (commits de la revue) **fusionnée par le compte du propriétaire à 12:16:36 UTC**, 26 s avant la fin du job Windows de son dernier commit (vert ensuite ; CI de `main` = `e8a88f7` verte) ; **PR n°3** : finalisation du jalon 1.0 (ADR 0030, S1 à S3, WSL2, protection de `main`), ouverte, à fusionner par le propriétaire après lecture de la CI |
| Prochain point d'arrêt | **gel des contrats** : validation des contrats v1, des ADR 0022 à 0030, de la version 0.3.0 et du plan du jalon 1.1 ; modifications du gel préparées dans `stash@{0}` (« freeze-0.3.0 »), appliquées seulement après accord |
| Rapports | `docs/reports/jalon-1.0.md` ; revue avant gel : `docs/reports/2026-12-06-revue-avant-gel.md` |

## Jalons

| Jalon | État |
| --- | --- |
| Cadrage, kit 0.1.0 et 0.2.0 | Terminé (commit `2d99d4a`) |
| Audit Claude Code Online | Terminé ; copie et suivi des corrections : `docs/reports/2026-12-06-audit-claude-code-online.md` |
| État des lieux Claude Code Desktop | Terminé le 2026-12-06 |
| 1.0 Socle du dépôt et gel des contrats | Réalisé (C1 à C8, ADR 0022 à 0030, hygiène) ; revue avant gel faite (8 écarts corrigés) ; finalisation faite ; gel en attente |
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

## Résultats de vérification réellement exécutés (poste Windows, 2026-12-06)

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
- `main` n'a ni protection de branche ni ensemble de règles : la PR n°2 a pu être fusionnée avant la fin de la CI
  Windows. Proposition prête, non appliquée : `docs/runbook/protection-branche-main.md`.
- PostgreSQL 16 du projet non démarré (fichier prêt : `ops/dev/docker-compose.yml`, port 5434 ; 5433 est pris par
  le projet Epicure).
- Hypothèses H-ACC-01, H-ACC-02, H-SYM-01, H-SYM-02, H-RATE-01, H-VAULT-01, H-MT5-01, H-MT5-02 non vérifiées
  (`docs/runbook/xm-facts.md`).
- Expériences S1 à S3 (définitions du propriétaire) et V1 à V3 non exécutées : `docs/runbook/experiences-s1-s3.md`.
- `.wslconfig` (global, écrit par le projet BRVM : 10 Go, 6 processeurs, 4 Go d'échange) sauvegardé dans
  `.wslconfig.brvm-2026-12-06`, inchangé ; application de `ops/dev/wslconfig.proposed.ini` en attente d'autorisation
  (arrête WSL2 et tous les conteneurs).
- Budgets de perte de 100 USD des mandats de démo A, B et C : valeurs d'exemple à confirmer.
