# Avancement du projet

À lire en premier à chaque session (voir `CLAUDE.md`, « Continuité entre sessions »). Mis à jour le 2026-12-06 (fin
du jalon 1.1).

## Où en est-on

| Élément | État |
| --- | --- |
| Version | **0.3.0** sur `main` (`0dd72c1`) : contrats v1 figés (55 modèles), ADR 0022 à 0030 acceptées |
| Lot en cours | Lot 1 — socle d'exécution et collecte en démo |
| Jalon en cours | **1.1 — configuration, coffre-fort, horloge, journaux, audit, CLI** : les huit étapes sont réalisées ; en attente de revue et de fusion par le propriétaire |
| Branche | `lot1/jalon-1.1` (depuis `main` = `0dd72c1`). La PR du jalon 1.1 est à fusionner par le propriétaire après CI verte |
| Autres PR | PR n°4 (gel) fusionnée par le propriétaire le 2026-12-06 à 13:26:35 UTC. **PR n°5** (Gitleaks v3) : CI verte, fusionnable, en attente du propriétaire |
| Protection de `main` | Ensemble de règles `main-protegee` (28869258) : PR obligatoire, trois contrôles requis sur le dernier commit, branche à jour, ni force-push ni suppression, aucun contournement, aucune approbation exigée |
| Visibilité | Dépôt **public**. Cible choisie : GitHub Pro, puis dépôt privé. Le propriétaire vérifie son abonnement ; aucun changement de visibilité sans sa confirmation |
| Prochain point d'arrêt | Revue du jalon 1.1, fusion de la PR, accords pour S2 (compte de service) et pour les prérequis du jalon 1.2 |
| Rapports | `docs/reports/jalon-1.1.md` ; S2 : `docs/reports/experiences/2026-12-06-S2-poste-proprietaire.md` ; jalon 1.0 : `docs/reports/jalon-1.0.md` |

## Jalons

| Jalon | État |
| --- | --- |
| Cadrage, kit 0.1.0 et 0.2.0 | Terminé (commit `2d99d4a`) |
| Audit Claude Code Online | Terminé ; copie et suivi des corrections : `docs/reports/2026-12-06-audit-claude-code-online.md` |
| 1.0 Socle du dépôt et gel des contrats | Terminé et fusionné (PR n°4, version 0.3.0) |
| 1.1 Configuration, coffre-fort, horloge, journaux, audit, CLI | Réalisé sur `lot1/jalon-1.1` ; S2 partielle ; ADR 0031 proposée ; fusion en attente |
| 1.2 à 1.12 | Non commencés ; plan du 1.2 : `docs/reports/jalon-1.1.md`, §6 |

## Décisions du propriétaire consignées

- 2026-12-06 : corrections C1 à C8 et ADR 0022 à 0025 validées sur le principe. Numérotation 0026 et suivantes
  reconstituée : 0026 double verrou du réel, 0027 gardien et mandat, 0028 objectifs et limites de perte, 0029
  environnement local. Acceptation formelle des ADR au gel.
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
  - gel des contrats v1, ADR 0022 à 0030 et version 0.3.0 validés, sous réserve de la CI de la PR n°3 (condition
    remplie) ;
  - protection de `main` autorisée et appliquée, sans approbation exigée ;
  - A, B et C : 100 USD de capital virtuel et 100 USD de budget de perte chacune, conditions comparables, coûts
    communs comptés une fois ; aucun budget réel autorisé ;
  - WSL2 : paramètres validés, application reportée avant le jalon 1.2 ;
  - PostgreSQL 16 dans Docker, port 5434 : confirmé définitivement ;
  - plan du jalon 1.1 en huit étapes validé, avec tests de redémarrage, persistance, rotation, expiration, rejeu et
    concurrence.
- 2026-12-06 (clôture du jalon 1.0 et lancement du 1.1) :
  - visibilité : cible GitHub Pro, puis dépôt privé. Le propriétaire vérifie lui-même son abonnement ; la visibilité
    ne change pas sans sa confirmation ; les protections actuelles sont conservées ;
  - mandats A, B et C harmonisés : mêmes conditions initiales, seule l'intelligence de décision diffère, et C garde
    sa liberté de décision. Deux modes, la comparaison contrôlée et la recherche libre isolée, dont les résultats ne
    sont jamais mélangés (ADR 0031, proposée). Aucun mandat ni budget de perte réel n'est autorisé ;
  - migration Gitleaks v3 validée (PR n°5) ;
  - jalon 1.1 en huit étapes, tests d'abord. S2 est autorisée sur le poste Windows quand les prérequis et
    autorisations sont réunis, sans autre modification du système ; WSL2 reste inchangé jusqu'au jalon 1.2 ;
  - priorité aux composants opérationnels plutôt qu'à la prolongation du cadrage et des revues générales.

## Résultats de vérification réellement exécutés (poste Windows, 2026-12-06)

Jalon 1.1 (branche `lot1/jalon-1.1`, avant envoi) :
- `uv lock --check` ;
- `pytest -m "not demo" --cov` : 428 réussis, 1 ignoré (refus DPAPI hors Windows), couverture 96 % ;
- ruff et format propres ; mypy strict (88 fichiers) sans erreur ; lint-imports : 7 contrats respectés ;
- 72 schémas inchangés ;
- Gitleaks sur l'historique de la branche : aucune fuite ;
- sonde S2 : code de sortie 0 sous le compte interactif.

Un échec intermittent unique, non reproduit en 21 passages, est signalé dans le rapport (§4, risque 5).

Fin du jalon 1.0 : CI de la PR n°4 verte sur `ac06403`, et CI de `main` (`0dd72c1`) verte. Sur `main` : version
0.3.0, ADR 0022 à 0030 acceptées, 55 contrats figés et 15 brouillons.

Après le gel 0.3.0 (branche `lot1/jalon-1.0-gel`) : 320 tests réussis, couverture 98 % ; ruff, format, mypy strict,
lint-imports (7) propres ; 70 schémas inchangés ; Gitleaks sans fuite.

## Anomalies ouvertes

Voir `docs/NEXT_STEPS.md` pour l'ordre de traitement, et `docs/reports/jalon-1.1.md` (§4) pour les risques
résiduels.

- S2 incomplète : compte de service, session 0, isolement entre comptes, redémarrage, mot de passe (accord requis).
  H-VAULT-01 n'est que partiellement vérifiée ; AC1-05 n'est pas prouvé.
- Aucune clé publique dans `config/keys` : le propriétaire doit générer `owner-2026` hors de son dossier de profil.
- Le dossier de profil du propriétaire est un dépôt git avec un dépôt distant : risque de validation accidentelle
  d'un fichier sensible. À vérifier par le propriétaire.
- Échec intermittent unique de la suite de tests, non reproduit (rapport du 1.1, §4).
- Job CI `quality` sur des actions Node 20 (`checkout` v4.2.2, `setup-uv` v6.4.3) : mise à jour à autoriser.
- Branche locale `backup/jalon-1.1-avant-fixup` (jamais poussée) : à supprimer avec l'accord du propriétaire.
- Terminal MetaTrader 5 et MetaEditor non installés sur le poste (procédure : `docs/runbook/install-poste-dev.md`).
- PostgreSQL 16 du projet non démarré. Le fichier est prêt (`ops/dev/docker-compose.yml`, port 5434 ; 5433 est pris
  par le projet Epicure).
- Hypothèses non vérifiées (`docs/runbook/xm-facts.md`) : H-ACC-01, H-ACC-02, H-SYM-01, H-SYM-02, H-RATE-01,
  H-MT5-01, H-MT5-02.
- Expériences S1 et S3 et vérifications V1 à V3 non exécutées : `docs/runbook/experiences-s1-s3.md`.
- `.wslconfig` global, écrit par le projet BRVM (10 Go, 6 processeurs, 4 Go d'échange) : sauvegardé dans
  `.wslconfig.brvm-2026-12-06`, inchangé. L'application de `ops/dev/wslconfig.proposed.ini` se fera avant le jalon
  1.2, sur autorisation, car elle arrête WSL2 et tous les conteneurs.
