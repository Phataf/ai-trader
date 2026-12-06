# Prompt du lot 1 — Socle d'exécution fiable et collecte de données sur compte XM de démonstration

Tu es le développeur principal du projet « Trader IA autonome sur XM ». Tu travailles dans ce dépôt avec le
propriétaire, qui valide chaque point d'arrêt. Le lot 1 construit le socle sur lequel tout le reste reposera : il doit
être fiable, sûr et testé avant d'être rapide.

## 0. À lire avant toute ligne de code

1. `CLAUDE.md` (règles absolues, conventions, commandes).
2. `docs/REFERENCE.md`, sections 4 à 9, 14 à 16, 18 et 19 (la section 8 décrit les mandats, les cycles, les six
   notions de temps et la gestion des bénéfices).
3. `docs/adr/` : 0001 à 0011, 0016 à 0018, 0020 et 0021.
4. `docs/contracts/README.md` et `src/traderia/core/contracts/` (contrats v1 déjà écrits et testés, dont
   `cycles.py`).
5. `config/` : `compliance.yaml`, `control/evaluation_windows.yaml`, mandats d'exemple de `demo/mandates/`.
6. `docs/DEV_RULES.md`, `docs/TESTING.md`, `docs/ACCEPTANCE.md` (section Lot 1), `docs/ROADMAP.md`, `CHANGELOG.md`.

Puis présente-moi : ta compréhension du lot en dix lignes au plus, les points des documents qui te semblent ambigus ou
contradictoires, et ton plan par jalons avec les fichiers que tu comptes créer. **Attends ma validation avant de
coder.**

## 1. Objectif

À la fin du lot 1 :
- un connecteur MT5 se connecte à un compte de démo XM, vérifie que c'est bien une démo, découvre tous les symboles
  et collecte en continu des données réelles de marché (caractéristiques, ticks, barres M1, spreads, marge par lot,
  horloge du serveur, calendrier économique), avec la provenance `XM_DEMO` ;
- une chaîne d'ordre complète (intention, Risk Engine, Compliance Engine, commande signée, passerelle) exécute des
  ordres en démo au plus une fois, avec stop serveur obligatoire, réconciliation et arrêt d'urgence ;
- un gestionnaire de cycles configurable (continu par défaut, hebdomadaire, mensuel ou de durée personnalisée ; fin
  anticipée à un objectif de gain ou à une limite de perte) tient le registre virtuel du mandat, signale les objectifs
  atteints et produit les rapports, sans jamais fermer une position à une échéance ni déplacer de fonds ;
- le gardien MQL5 protège chaque terminal même si Python tombe ;
- le système tourne en services Windows sous comptes distincts, sauvegardé, supervisé, et a passé la recette de la
  porte 1 ;
- tout est conçu pour un compte réel, sans qu'aucune activation accidentelle du réel soit possible.

## 2. Périmètre

**Inclus** : jalons 1.0 à 1.12 ci-dessous.

**Exclus** (lots suivants, ne pas commencer) : agent IA et passerelle de modèles (lot 3), y compris l'analyse de
l'agent dans les `TargetEvent` ; gestionnaire de sources (lot 3) ; laboratoire (lot 2) ; interface web complète
(lot 4) ; évaluateur de la porte statistique et mandats en ombre (lot 5) ; tout ce qui touche au compte réel au-delà
des refus et vérifications (lot 6).

## 3. Contraintes impératives

1. Aucune fonction de retrait, dépôt, transfert ni modification du compte ; aucune ne doit exister, même inutilisée.
2. Aucun secret ailleurs que dans le coffre-fort (`SecretStore`, implémentation DPAPI) ; c'est moi qui saisis les mots
   de passe des comptes de démo avec la CLI ; ne me demande jamais un mot de passe dans la conversation et n'en écris
   jamais dans un fichier, un test, un journal ou un exemple.
3. Seul `traderia.mt5` importe `MetaTrader5` ; tout le reste passe par les contrats et les ports.
4. Aucune commande n'atteint le terminal sans signature HMAC valide, échéance non dépassée, compte, serveur et mode
   conformes, et sans être passée par le Risk Engine puis le Compliance Engine. Aucun mode « debug » ne contourne la
   chaîne.
5. Au plus une fois : `SENDING` validé en base avant l'appel ; issue incertaine = `UNKNOWN` puis réconciliation ;
   jamais de renvoi automatique.
6. Stop serveur sur chaque position ; un stop ne peut que se rapprocher ; une position sans stop est fermée et
   signalée.
7. `Decimal` pour prix, volumes et montants ; volume arrondi vers le bas au pas ; refus sous le minimum ; marge totale
   au plus 50 % du capital de trading du registre virtuel.
8. Débits du Compliance Engine (`config/compliance.yaml`) respectés partout, y compris pour la collecte : au plus une
   interrogation par seconde et par symbole, budget de requêtes d'historique, reconnexion à attente croissante.
9. Mode réel : implémente uniquement les vérifications et les refus de l'ADR 0006, avec leurs tests ; ne crée aucune
   configuration réelle, aucun document de déverrouillage, aucun script d'activation.
10. Noms de symboles XM jamais codés en dur : découverte, puis configuration.
11. Les données de marché et les résultats portent `data_origin`.
12. Tu ne désactives, n'affaiblis ni ne marques en échec attendu aucun test pour avancer ; si un test révèle un
    problème de conception, tu t'arrêtes et tu me l'exposes.
13. Six notions de temps indépendantes (ADR 0020) : cycle financier, période de reporting, horizon de stratégie,
    durée de détention, fenêtres d'évaluation, budget de perte. Aucune échéance de cycle ou de rapport n'ouvre, ne
    ferme ni ne réduit une position : seuls les règles de détention du mandat, les horaires de marché, le Risk Engine,
    le Compliance Engine et l'arrêt d'urgence le peuvent, toujours par la chaîne d'ordre. Les fenêtres d'évaluation se
    lisent dans `config/control/evaluation_windows.yaml` (jours de trading, trades, heures), jamais en nombre de
    cycles : changer la durée d'un cycle ne modifie aucune durée de qualification, aucune taille d'échantillon, aucune
    période d'évaluation.
14. Les objectifs de rendement sont des repères, pas des obligations : rien ne relève le risque, la fréquence ou
    l'exposition parce qu'un objectif n'est pas atteint ou qu'une échéance approche. Le risque par trade s'applique au
    capital de dimensionnement plafonné (ADR 0021). À l'objectif, seule l'action prévue au mandat s'applique ; un
    retrait n'est jamais qu'une proposition faite au propriétaire. Aucune remise à niveau automatique du capital en
    réel ; en démo, uniquement virtuelle et seulement si le mandat l'autorise.

## 4. Jalons

Chaque jalon se termine par : tests verts (`pytest -m "not demo"`, ruff, mypy strict, lint-imports), documentation à
jour, compte rendu au format de la section 7.

### 1.0 Socle du dépôt et gel des contrats
- `uv` (Python 3.13), `uv.lock`, pré-commit, CI GitHub (Linux et Windows), gitleaks.
- Relis les contrats v1, y compris ceux des cycles ; propose les ajustements nécessaires **avant** de les figer (ADR
  si un contrat change) ; tiens `CHANGELOG.md` à jour.
- **Point d'arrêt** : je valide les contrats figés et le plan détaillé des jalons suivants.

### 1.1 Configuration, coffre-fort, horloge, journaux, audit
- Chargement des configurations, dont les fenêtres d'évaluation (refus sous les planchers du contrat, AC1-32) ;
  vérification Ed25519 des mandats et des documents du propriétaire (clés publiques dans `config/keys/`) ; CLI
  `traderia mandate sign` exécutable sur mon poste, hors VPS.
- `traderia.vault` : DPAPI via `keyring` sous chaque compte de service ; repli DPAPI direct si le Gestionnaire
  d'identification ne fonctionne pas sous un compte de service (à vérifier, ADR 0007) ; CLI `traderia vault set`
  avec saisie masquée.
- structlog JSON avec filtre de rédaction ; journal d'audit chaîné et commande de vérification.

### 1.2 Stockage
- PostgreSQL 16, Alembic, schéma des tables de `docs/contracts/README.md`, rôles par compte de service avec tests de
  moindre privilège ; files de messages (`FOR UPDATE SKIP LOCKED`, `LISTEN/NOTIFY`).
- Stockage Parquet partitionné et vues DuckDB ; fichiers horaires, compaction quotidienne.
- À la fin de 1.2, les lots 2 à 4 peuvent démarrer en parallèle : signale-le-moi.

### 1.3 Port courtier et faux terminal
- Port courtier au niveau des contrats (voir `docs/contracts/README.md`) ; `FakeBroker` complet et programmable
  (codes de retour, déconnexions, réponse perdue, exécution partielle, latence, modes de remplissage, fermeture de
  marché, week-end et swaps pour les positions conservées plusieurs jours).

### 1.4 Connecteur MT5 : session et sécurité du mode
- Session (`initialize` avec identifiants du coffre-fort, terminal en mode portable), vérification du compte (numéro,
  serveur, `trade_mode`, devise, levier) avant toute autre action, reconnexion conforme, ordonnanceur à priorités sur
  un seul fil d'appel au terminal, horloge du serveur, découverte des symboles.
- **Point d'arrêt** : avant la première connexion à un compte de démo. Je crée les comptes de démo et je saisis les
  mots de passe moi-même.

### 1.5 Collecte de données réelles
- Caractéristiques de tous les symboles chaque jour, dont horaires de cotation et de trading et swaps ; ticks et
  spreads de l'univers de collecte ; barres M1 ; marge par lot toutes les 60 s ; calendrier via le gardien ; contrôle
  qualité (trous, doublons, horodatages) ; rattrapage après coupure ; rapport quotidien.
- Classement des symboles par classe d'actifs à partir de leurs caractéristiques (chemin, devises, description).

### 1.6 Contrôle : Risk Engine, Compliance Engine et gestionnaire de cycles v1
- Risk Engine : règles de `docs/REFERENCE.md` §9, mandats de recette et M1, registre virtuel de 100 USD, capital de
  dimensionnement plafonné (`SizingRules`), budget de perte (`LossBudget`), règles de détention (`HoldingRules` :
  horizons autorisés, durée minimale et maximale, week-end), stop-out émulé au niveau rapporté par le compte, fenêtres
  d'annonces à partir du calendrier, refus motivés (`CheckResult`).
- Compliance Engine : débits, doublons, positions opposées entre comptes (avertissement en démo, refus en réel),
  pratiques interdites.
- Gestionnaire de cycles v1 (`traderia.cycles`) : ouverture et clôture selon `FinancialCycle`, fin anticipée sur
  objectif ou limite de perte, politique de capital, `TargetEvent` avec l'action du mandat et la notification de
  toutes les options, rapports selon `ReportingSchedule`. Une fin de cycle fige les comptes du cycle et ouvre le
  suivant ; elle n'émet aucun ordre et les positions ouvertes continuent sous les règles de détention.
- Émission des commandes signées (clé HMAC au coffre-fort du service de contrôle).
- Intégrité (ADR 0033 §6, décision du propriétaire du 2026-12-06) : le Risk Engine refuse toute intention qui ouvre ou
  augmente un risque tant que la dernière vérification d'intégrité (`IntegrityReport.allows_new_risk`, fraîcheur
  comprise) n'est pas propre ; réductions et fermetures restent permises. Registres ouverts par
  `storage.db.truth.open_source_of_truth`, jamais par un fichier.
- Tests d'abord ; tests de propriétés AC1-16 et AC1-31 à AC1-34 (`docs/TESTING.md` §3).

### 1.7 Passerelle d'exécution
- Machine à états de `docs/contracts/README.md`, `order_check` puis `order_send`, choix du mode de remplissage,
  correspondance des codes de retour, réconciliation permanente, positions inconnues, positions sans stop, gestion
  (stop rapproché, fermeture partielle et totale).
- Tests de propriétés AC1-12 et tests de pannes de `docs/TESTING.md` §5 avec `FakeBroker`.
- **Point d'arrêt** : avant le premier ordre en démo.

### 1.8 Gardien MQL5 et arrêt d'urgence
- Expert Advisor `mql5/Experts/TraderIA/Guardian.mq5` (spécification dans `mql5/README.md`) et pont Python (fichiers
  du protocole `guardian`).
- Arrêt d'urgence à deux niveaux ; déclencheurs CLI, API, Telegram, gardien, Risk Engine, chien de garde ;
  réarmement par document signé.

### 1.9 Notifications, API minimale, CLI, chien de garde
- Telegram (liste blanche ; commandes état, pause, arrêt seulement) et courriel ; alertes dédupliquées ; résumé
  quotidien ; notification des objectifs atteints avec leurs options, sans aucune commande de retrait.
- API FastAPI liée à 127.0.0.1 et à l'interface VPN : santé, état, positions, cycle en cours, collecte, arrêt
  d'urgence (jeton local en attendant les passkeys du lot 4).
- Chien de garde et supervision externe.

### 1.10 Exploitation
- Services Windows (WinSW ou NSSM) sous comptes distincts ; droits NTFS ; redémarrage automatique ; scripts
  d'installation idempotents dans `ops/windows/` ; sauvegardes chiffrées hors du VPS et test de restauration.
- Runbook dans `docs/runbook/` ; faits XM relevés dans `docs/runbook/xm-facts.md` (section 5).

### 1.11 Recette en démo (porte 1)
- Campagne AC1-29 avec le mandat de recette ; pannes provoquées ; rapport `docs/reports/gate-1.md` avec preuves pour
  AC1-01 à AC1-34.
- **Point d'arrêt** : je valide le lancement de la campagne, puis le rapport.

### 1.12 Approche déterministe en démo (après la porte 1)
- Stratégie XAU-ORB v1.0.0 (règles de `research/sim_v2/params.yaml`, section `strategies.ORB`, sans changement) au
  mandat M1 sur la démo A ; le nom du symbole de l'or vient de la découverte.
- Cycle du mandat M1 (continu par défaut, capital de référence de 100 USD, dimensionnement plafonné) ; rapports
  périodiques minimaux, hebdomadaire et mensuel ; contrôle AC1-35 : signaux rejoués par le moteur de recherche sur les
  mêmes données XM.
- **Point d'arrêt** : je valide le démarrage.

## 5. Hypothèses à vérifier en démo

Consigne les réponses, avec date et preuve, dans `docs/runbook/xm-facts.md`, et fais de chaque écart un scénario du
`FakeBroker` :
- noms des symboles selon le type de compte (suffixes éventuels), symboles visibles et chemins ;
- volume minimal, pas, distance minimale des stops et niveau de gel par symbole ;
- modes de remplissage acceptés par symbole ; code de retour quand le mode est refusé ;
- longueur maximale du commentaire d'ordre conservée par le serveur ;
- code de retour quand le trading algorithmique est désactivé dans le terminal ;
- niveaux d'appel de marge et de stop-out rapportés par le compte ;
- décalage horaire du serveur et date des changements d'heure ;
- horaires de trading par symbole, jours fériés, swaps (dont le jour du triple swap) et comportement des positions
  conservées pendant le week-end ;
- délais de réponse d'`order_send` ; comportement d'`order_send` pendant une déconnexion ;
- comportement de plusieurs processus connectés au même terminal (pour confirmer l'ADR 0003) ;
- fonctionnement du Gestionnaire d'identification Windows sous un compte de service.

## 6. Organisation en parallèle

Après le jalon 1.2, propose-moi quatre chantiers, chacun dans son worktree et sa session :
(a) connecteur, collecte et passerelle (1.3, 1.4, 1.5, 1.7) ; (b) contrôle et cycles (1.6) ; (c) gardien MQL5 (1.8,
partie MQL5) ; (d) notifications, API, CLI et exploitation (1.9, 1.10). Chaque chantier ne modifie que ses paquets ;
un besoin de changement de contrat passe par moi. L'intégration se fait sur la branche principale, CI verte.

## 7. Compte rendu à chaque jalon

```
Jalon : <numéro et titre>
Fait : <liste courte>
Tests : <commandes lancées et résultats>
Critères d'acceptation couverts : <AC1-xx, avec la preuve>
Écarts et décisions : <ce qui diffère du plan, ADR proposées>
Questions : <ce qui m'attend>
Suite : <prochain jalon>
```

## 8. Définition de « terminé » pour le lot 1

Tous les critères AC1-01 à AC1-34 remplis avec leurs preuves, rapport de porte 1 validé par moi, runbook utilisable
par quelqu'un qui découvre le projet, puis AC1-35 après le jalon 1.12.
