# Avancement du projet

À lire en premier à chaque session (voir `CLAUDE.md`, « Continuité entre sessions »). Mis à jour le 2026-12-06
(clôture du jalon 1.2 sur sa branche).

## Où en est-on

| Élément | État |
| --- | --- |
| Version | **0.3.0** sur `main` ; jalon 1.1 fusionné (PR n°6, `fc145ae`) |
| Lot en cours | Lot 1 — socle d'exécution et collecte en démo |
| Jalon en cours | **1.2 — stockage** : terminé sur la branche, rapport `docs/reports/jalon-1.2.md` ; PR n°7 à fusionner par le propriétaire après CI verte |
| Branche | `lot1/jalon-1.2` (depuis `fc145ae`) ; PR n°7 vers `main` ouverte le 2026-12-06, CI en cours à l'ouverture |
| Protection de `main` | Ensemble de règles `main-protegee` (28869258) : PR obligatoire, trois contrôles requis sur le dernier commit, branche à jour, ni force-push ni suppression, aucun contournement ; le nouveau job `integration-pg` n'est pas encore requis (décision du propriétaire) |
| Visibilité | Dépôt **public**. Cible : GitHub Pro, puis dépôt privé ; aucun changement sans confirmation du propriétaire |
| PostgreSQL 16 | Conteneur `traderia-pg16` en marche (127.0.0.1:5434, volume dédié, image épinglée, 1 Go, 2 processeurs), base `traderia_dev` en révision `0001`, sept rôles de service ouverts ; PostgreSQL 18 inchangé |
| Prochain point d'arrêt | Fusion de la PR n°7 (jalon 1.2) ; accords en attente (`docs/NEXT_STEPS.md`) ; lancement des chantiers parallèles (`docs/reports/jalon-1.2.md` §12) |
| Rapports | `docs/reports/jalon-1.2.md` ; `docs/reports/jalon-1.1.md` ; S2 : `docs/reports/experiences/2026-12-06-S2-poste-proprietaire.md` |
| ADR récentes | 0031, 0032 et **0033 acceptées** (0033 le 2026-12-06 : points de contrôle signés et extérieurs, sources de vérité) |

## Jalons

| Jalon | État |
| --- | --- |
| Cadrage, kit 0.1.0 et 0.2.0 | Terminé (commit `2d99d4a`) |
| Audit Claude Code Online | Terminé ; copie et suivi des corrections : `docs/reports/2026-12-06-audit-claude-code-online.md` |
| 1.0 Socle du dépôt et gel des contrats | Terminé et fusionné (PR n°4, version 0.3.0) |
| 1.1 Configuration, coffre-fort, horloge, journaux, audit, CLI | Terminé et fusionné (PR n°6) ; S2 partiellement validée |
| 1.2 Stockage | Terminé sur `lot1/jalon-1.2` ; PR n°7 à fusionner par le propriétaire |
| 1.3 à 1.12 | Non commencés ; chantiers parallèles proposés (`prompts/CHANTIER-*.md`) |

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

- 2026-12-06 (validation du jalon 1.1 et préparation du 1.2) :
  - fusion des PR n°5 puis n°6, dans cet ordre, par le propriétaire seulement, après Linux, Windows et Gitleaks
    verts sur le dernier commit ;
  - ADR 0031 acceptée. L'agent IA n'est jamais limité aux décisions des algorithmes déterministes ;
  - activation des mandats (ADR 0032) :
    - démo : le premier mandat et chaque nouveau mandat expérimental prennent effet à réception, après signature,
      conformité et validité ; l'anti-rejeu et les autres contrôles restent obligatoires ;
    - réel : délai de 24 heures pour le premier mandat et toute hausse de risque ; une baisse ou un arrêt d'urgence
      prennent effet immédiatement ;
    - aucun changement de mode, de mandat ou de compte ne contourne les protections du réel, qui reste verrouillé ;
  - S2 complète : principe d'un compte local dédié et d'une tâche planifiée temporaire validé, identifiants fictifs,
    commandes présentées avant exécution, pas de redémarrage sans autorisation, nettoyage après validation ;
  - clé du propriétaire : espace sécurisé hors de tout dépôt, phrase de passe saisie par le propriétaire, clé privée
    jamais dans git, chez Claude, dans un journal, sur le VPS ni accessible aux services ;
  - échec intermittent gardé comme anomalie ouverte. Un nouvel échec touchant l'intégrité des données, le budget de
    perte ou les signatures est bloquant jusqu'à résolution ;
  - audit : garanties et limites documentées ; une chaîne de hachage n'est pas une garantie absolue (ADR 0033) ;
  - actions Node 20 du job `quality` : migration autorisée, sans réduire aucune exigence ;
  - branche locale de sauvegarde supprimable après vérification (faite, branche supprimée) ;
  - WSL2 : inventaire et conséquences d'abord, arrêt seulement sur autorisation explicite ;
  - jalon 1.2 autorisé après la fusion du 1.1 : PostgreSQL 16 dans Docker (port 5434, volume dédié, image épinglée,
    1 Go, 2 processeurs) ; une seule source de vérité par catégorie de données.

- 2026-12-06 (validation définitive du 1.1 et lancement du 1.2) :
  - travaux du 1.1, corrections de CI et 447 tests validés ; passage au 1.2 sans nouvelle revue générale ;
  - ADR 0033 acceptée : vérification par point de contrôle externe conservée ; point de contrôle authentifiable,
    protégé contre la modification et indépendant du stockage contrôlé ; le journal chaîné n'est jamais présenté
    comme une protection absolue ;
  - dépôt git du profil : confirmer l'absence d'éléments utiles, identifier le vrai dépôt d'Epicure, proposer un
    déplacement réversible du seul dossier `.git` hors de tout dépôt ; **rien n'est déplacé sans confirmation** ;
  - S2 : accompagnement étape par étape, console élevée, secrets fictifs, compte temporaire au strict nécessaire ;
    redémarrage fait par le propriétaire ; S2 partiellement validée tant que toutes les preuves ne sont pas réunies ;
    répétée sur le VPS ;
  - clé `owner-2026` dans `C:\TraderIA-Secure` validée ; phrase de passe saisie par le propriétaire ; clé privée jamais
    lue, affichée, enregistrée ni transmise ; seule la clé publique entre dans le dépôt ;
  - WSL2 (6 Go, 4 processeurs, 2 Go d'échange, récupération de mémoire si compatible) : inventaire et plan d'abord,
    sauvegarde conservée, **aucun redémarrage de WSL2 ou de Docker sans confirmation** ;
  - PostgreSQL 16 : Docker, port 5434, localhost seulement, volume dédié, image épinglée par empreinte, 1 Go,
    2 processeurs ; port vérifié avant démarrage ; PostgreSQL 18, ses bases et les conteneurs des autres projets
    inchangés ; aucun mot de passe dans git ; procédures de démarrage, arrêt, sauvegarde et restauration ;
  - jalon 1.2 : schéma, migrations, rôles, intégrité, transactions, idempotence, concurrence, registres, files
    (garanties des files distinctes du « au plus une fois » chez XM), données de marché sans biais d'anticipation
    (données fictives toujours identifiées), sauvegarde et restauration testées ;
  - échec intermittent : point de vigilance, non bloquant sauf élément nouveau touchant l'intégrité ou la sécurité ;
  - à la clôture du 1.2 : interfaces, dépendances, prompts de quatre chantiers (connecteur XM/MT5, Research Lab,
    Market Intelligence Engine et AI Trader, interface), stratégie de branches et de worktrees, estimation des
    ressources ; jamais plusieurs services lourds en même temps sans tenir compte des ressources du poste ;
  - aucune fusion automatique ; mode réel intégralement verrouillé ; objectif : accélérer en gardant les garanties.

## Résultats de vérification réellement exécutés (poste Windows, 2026-12-06)

Jalon 1.2 (branche `lot1/jalon-1.2`, avant envoi) :
- `pytest -m "not demo"` : 564 réussis, 1 ignoré (ordre aléatoire, plusieurs passages) ; dont 90 tests
  d'intégration sur le conteneur `traderia-pg16` (bases jetables) ;
- couverture 93 % ; porte : `src/traderia/control/` à 100 % de 58 branches ;
- ruff et format propres ; mypy strict (118 fichiers) ; lint-imports : 7 contrats respectés ; 72 schémas inchangés ;
- Gitleaks : historique `origin/main..HEAD` et dossiers du projet sans fuite ;
- rôles de service : connexion avec le mot de passe du coffre vérifiée (`tia_ui`, `tia_exec`), écriture interdite
  refusée par la base.


Finalisation du jalon 1.1 (branche `lot1/jalon-1.1`, avant envoi, commit `9cf49be` plus documentation) :
- `uv lock --check` ;
- `pytest -m "not demo" --cov` : 447 réussis, 1 ignoré, couverture 96 % ;
- porte de couverture : `src/traderia/control/` à 100 % de 58 branches ;
- ruff et format propres ; mypy strict (93 fichiers) sans erreur ; lint-imports : 7 contrats respectés ;
- 72 schémas inchangés ;
- Gitleaks : historique `origin/main..HEAD` et dossiers du projet sans fuite ;
- sonde S2 complète : phases `write`, `read`, `rotate`, `failures`, `cross-read` et `cleanup` sous le compte du
  propriétaire, dans un dossier temporaire. Aucune valeur factice dans les fichiers. Ce n'est **pas** S2 complète,
  qui exige le compte dédié.

Échec de la CI de la PR n°6 sur `9a8160e`, corrigé dans `d8a6cbb` sans baisser aucun seuil :
- Linux : couverture des branches de `control/` à 92,6 % (seuil 95 %), porte non lancée localement. Ajout de tests
  et retrait d'une vérification morte : 100 % ;
- Windows : `icacls` rendait 0 sans retirer l'héritage sur le runner. Remplacé par l'API Windows native, avec
  relecture et échec fermé.

Première version du jalon 1.1, avant ces corrections :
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

Voir `docs/NEXT_STEPS.md` pour l'ordre de traitement, et `docs/reports/jalon-1.2.md` (§10).

- S2 partiellement validée : exécution sous le compte dédié à faire par le propriétaire, étape par étape, dans une
  console élevée (`ops/s2/s2.ps1`) ; H-VAULT-01 et AC1-05 non prouvés ; à répéter sur le VPS.
- Clé `owner-2026` : clé publique dans `config/keys/` ; `traderia keys check` et sauvegarde chiffrée hors ligne à faire
  par le propriétaire (`docs/runbook/cle-proprietaire.md`).
- Dépôt git du dossier de profil (lié à Epicure) : déplacement de `.git` vers `C:\Archives-Git\…` proposé, en attente
  de confirmation. Effet constaté : tout dossier du profil est vu « dans un dépôt git » ; les garde-fous y refusent
  sauvegardes et points de contrôle.
- Écart d'application de l'ADR 0033 à confirmer : registre importé marqué `.migrated.json` et en lecture seule au lieu
  d'un renommage `*.imported` (rapport du 1.2, §10).
- Points de contrôle signés : commandes prêtes (`db ckpt-keygen`, `db checkpoint`, `db verify`) ; automatisation
  quotidienne et vérification au démarrage avec les services (jalons 1.9 et 1.10).
- Échec intermittent unique du 1.1 : non reproduit ; capture des échecs active. Tout nouvel échec touchant
  l'intégrité, le budget de perte ou les signatures est bloquant.
- WSL2 : paramètres validés (6 Go, 4 processeurs, 2 Go d'échange) non appliqués ; `.wslconfig` du projet BRVM
  inchangé, sauvegardé dans `.wslconfig.brvm-2026-12-06` ; accord explicite d'arrêt de WSL2 et Docker attendu.
- Terminal MetaTrader 5 et MetaEditor non installés (`docs/runbook/install-poste-dev.md`) ; S1 et S3, V1 à V3 non
  exécutées ; hypothèses H-ACC-01, H-ACC-02, H-SYM-01, H-SYM-02, H-RATE-01, H-MT5-01, H-MT5-02 non vérifiées.
