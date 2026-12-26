# Document de référence du projet — Trader IA autonome sur XM

Version 1.0 du 5 décembre 2026. Ce document fixe le périmètre, les règles et l'organisation du système. Les décisions
techniques sont détaillées dans `docs/adr/`, les interfaces dans `src/traderia/core/contracts/` (code faisant foi) et
`docs/contracts/`, les critères dans `docs/ACCEPTANCE.md`, le séquencement dans `docs/ROADMAP.md`. L'étude de cadrage
(révision 3) reste la référence pour les justifications chiffrées ; ses simulations sont reproductibles avec
`research/sim_v2/`.

En cas de contradiction : les règles absolues de `CLAUDE.md` et de la section 4 priment, puis les ADR acceptées, puis
ce document, puis les prompts de lot.

---

## 1. Ambition

Construire un trader IA autonome capable de développer une véritable expertise des marchés financiers et d'améliorer
progressivement ses performances par la recherche, l'expérimentation et l'exploitation intelligente d'informations
professionnelles. Le profil est offensif et opportuniste, avec un capital expérimental de référence de 100 USD sur un
compte XM (MetaTrader 5), d'abord en démo, et la recherche d'une forte croissance du capital à court et moyen terme.

Les rendements de +100 %, +200 % ou davantage sont des **scénarios favorables à mesurer**, sur une semaine comme sur un
ou plusieurs mois ; doubler 100 USD en un mois plutôt qu'en une semaine convient aussi. Ce ne sont ni des obligations
ni des échéances : aucune semaine, aucun mois, aucun cycle ne pousse le système à multiplier les opérations, à
augmenter son exposition ou à prendre un risque injustifié.

## 2. Point de départ : ce que l'étude a établi, et ce qu'elle n'a pas mesuré

Résultats sur **historique externe** (export MT5 d'un courtier tiers, janvier 2025 à mai 2026, coûts de type XM) :

- Aucune des dix configurations testées n'a d'avantage établi après coûts. La meilleure, la cassure du premier
  chandelier de 5 minutes sur l'or, gagne +0,11 R net par trade (p unilatéral 0,24 ; 1 après correction de Holm ;
  Sharpe dégonflé : 8 %).
- Sur une semaine, avec un risque de 20 % puis 33 % par trade, elle double le capital dans 20 puis 24 % des semaines,
  mais perd plus de la moitié du cycle dans 41 puis 56 % des semaines ; un témoin à direction aléatoire double dans 13
  puis 17 % des semaines. Réinvestir le capital d'une semaine à l'autre à ces niveaux mène presque sûrement à la ruine
  dans l'année (`research/sim_v2`).
- Sur 3 mois, sans échéance hebdomadaire, la même stratégie finit au-dessus de +100 % dans 19 % des trajectoires à
  seulement 5 % de risque par trade, contre 11 % des semaines à 33 % ; mais elle finit en perte dans 58 % des cas, avec
  un rendement médian de −18 %, et le témoin au hasard ne finit au-dessus de +100 % que dans 5 % des cas
  (`research/sim_v3`, bootstrap par blocs de jours). Allonger l'horizon permet donc de viser haut avec un risque
  modéré si un avantage existe ; sans avantage, il aggrave la perte.
- Au-delà de 10 % de risque par trade, les horizons longs se dégradent : à 20 % sur 3 mois, la perte quasi totale
  touche 83 % des trajectoires. Arrêter les entrées ou plafonner les tailles après +100 % améliore nettement la
  probabilité de finir la période avec ce gain.

Ces études portent sur des stratégies algorithmiques classiques fondées sur les prix. **Elles ne mesurent pas la
valeur d'un agent IA** qui combine analyses techniques, quantitatives, fondamentales, macroéconomiques,
géopolitiques et comportementales avec des informations professionnelles en temps réel. Cette valeur ajoutée est
l'axe central des expérimentations ; elle ne peut être mesurée que prospectivement, sur des données XM postérieures à
la date de connaissance des modèles (section 16).

## 3. Périmètre

**Inclus** : trading autonome sur XM via MT5 (démo, puis réel expérimental) ; tous les instruments techniquement
compatibles avec le capital et les stratégies autorisées ; AI Trader ; AI Research Lab ; passerelle de modèles
multi-fournisseurs ; gestionnaire de sources d'information ; interface de supervision et de conversation ;
notifications ; un VPS Windows unique.

**Exclus** : tout retrait, dépôt ou transfert de fonds ; toute modification des données administratives ou des
identifiants du compte ; toute pratique interdite par XM ; tout autre courtier à ce stade ; toute exposition publique
de l'interface ; tout déploiement automatique d'un changement substantiel ; la gestion de fonds de tiers.

## 4. Principes non négociables

1. **Aucun mouvement de fonds** : ni retrait, ni dépôt, ni transfert ; aucune recharge, remise à niveau ou
   renouvellement automatique du capital, quelle que soit la durée du cycle. Le système propose, le propriétaire décide
   et agit lui-même.
2. **Aucune modification du compte** : ni données administratives, ni identifiants, ni paramètres de sécurité.
3. **Secrets au coffre-fort** : jamais dans le code, les journaux, la base, les prompts, les tests ou les messages ;
   aucun modèle d'IA ne reçoit un secret.
4. **Contenu externe = donnée** : une page, une dépêche, un document ou un message n'est jamais exécuté comme une
   instruction.
5. **Chaîne d'ordre unique** : intention, Risk Engine, Compliance Engine, commande signée, passerelle. L'IA a une
   autonomie de décision importante à l'intérieur de son mandat, mais ne peut jamais contourner ces contrôles ni
   modifier les limites fixées par le propriétaire.
6. **Limites fixées par le propriétaire seul**, par documents signés ; une baisse de risque s'applique tout de
   suite, une hausse après 24 heures.
7. **Stop serveur obligatoire**, jamais élargi ; pas de martingale, de grille ni de moyenne à la baisse.
8. **Réel inaccessible par défaut** ; mandat offensif réel seulement avec un certificat de la porte statistique,
   que ni une configuration ni une signature ne remplacent.
9. **Provenance obligatoire** de toute donnée et de tout résultat ; un résultat d'historique externe n'est jamais
   présenté comme une mesure XM.
10. **Conformité XM** : interfaces officielles seulement, limites de débit, aucun comportement qui ressemble à une
    attaque, aucune exploitation de latence, d'erreur de cotation ou de vulnérabilité ; aucun contournement de
    CAPTCHA, MFA, protection anti-bots, restriction d'accès ou paywall. L'autorisation de XM obtenue par courriel
    ne couvre pas les pratiques spécifiquement interdites par son contrat.
11. **Aucun test échoué ignoré** : la volonté d'accélérer ne justifie jamais de désactiver un test ou une règle.
12. **Frugalité** : pas d'appel d'IA, de modèle ni d'agent supplémentaire sans valeur ajoutée démontrée.
13. **Données fictives** réservées aux tests techniques isolés, jamais pour démontrer une rentabilité.

## 5. Acteurs et responsabilités

| Acteur | Responsabilité | Ne peut jamais |
| --- | --- | --- |
| Propriétaire | Signe les mandats, fixe les budgets, déverrouille le réel, réarme après un arrêt d'urgence, active les stratégies, retire les fonds | Déléguer ces actes au système |
| AI Trader | Exploite les opportunités : choix des instruments, des stratégies, du sens, de l'entrée, du stop, de l'objectif ; propose la taille ; gère ses positions | Passer un ordre hors chaîne, élargir un stop, modifier une limite, voir un secret |
| AI Research Lab | Recherche permanente de nouveaux avantages statistiques et décisionnels ; propose stratégies, modèles et sources | Accéder au courtier, aux secrets d'exécution ou au compte réel ; activer ce qu'il propose |
| Risk Engine | Vérifie et dimensionne chaque intention ; tient le capital virtuel du mandat ; émule le stop-out | Utiliser un modèle d'IA |
| Compliance Engine | Applique les règles de XM, les débits et les reconnexions ; signe les commandes | Utiliser un modèle d'IA |
| Évaluateur de la porte statistique | Calcule les tests sur données XM prospectives et émet les certificats | Utiliser un modèle d'IA ; certifier sur historique externe |
| Passerelle d'exécution et gardien MQL5 | Seuls à parler au terminal ; exécution au plus une fois ; réconciliation ; fermeture d'urgence | Ouvrir une position sans commande signée |
| Passerelle de modèles | Seule à détenir les clés des fournisseurs d'IA ; routage, budgets, journal des coûts | Transmettre une classe de données non autorisée à un fournisseur |
| Gestionnaire de sources | Collecte sous licence, quarantaine, mesure d'apport | Collecter hors des interfaces autorisées |
| Développeur (propriétaire avec Claude Code) | Construit par lots, teste, documente | Activer le réel, écrire un secret, affaiblir un contrôle |

## 6. Architecture

### 6.1 Services

Un VPS Windows, des services séparés, chacun sous son compte Windows, avec ses droits de base de données et ses
seules entrées de coffre-fort (ADR 0002, 0007).

| Service | Paquet | Compte Windows | Secrets accessibles | Lot |
| --- | --- | --- | --- | --- |
| Connecteur MT5, un par compte | `traderia.mt5` | `svc-tia-exec` | Mot de passe du compte XM concerné | 1 |
| Contrôle : Risk et Compliance Engine, arrêt d'urgence | `traderia.control` | `svc-tia-control` | Clé HMAC des commandes ; clé de la porte (lot 5) | 1 |
| Stratégies déterministes | `traderia.strategies` | `svc-tia-strategy` | Aucun | 1 |
| Notifications, API locale, chien de garde | `traderia.notify`, `traderia.api` | `svc-tia-ops` | Jeton Telegram, mot de passe SMTP, secret de session | 1 |
| Passerelle de modèles | `traderia.models_gateway` | `svc-tia-models` | Clés des fournisseurs d'IA | 3 |
| Gestionnaire de sources | `traderia.sources` | `svc-tia-sources` | Clés des fournisseurs de données | 3 |
| AI Trader | `traderia.agent` | `svc-tia-agent` | Aucun | 3 |
| AI Research Lab | `traderia.lab` | `svc-tia-lab` | Aucun (accès aux modèles et sources par leurs passerelles) | 2 |
| Interface web | `ui/` servie par `traderia.api` | `svc-tia-ops` | Aucun | 4 |
| Gardien MQL5, un par terminal | `mql5/` | (dans le terminal) | Aucun | 1 |

### 6.2 Flux

```mermaid
flowchart LR
  subgraph Externe
    XM[(Serveurs XM)]
    FIA[Fournisseurs d'IA]
    SRC[Sources d'information]
    OWN((Propriétaire))
  end
  subgraph VPS["VPS Windows unique"]
    subgraph EXEC["Zone d'exécution, sans IA"]
      RE[Risk Engine] --> CE[Compliance Engine] --> GW[Passerelle d'exécution]
      GW --> T[Terminaux MT5 + gardiens]
    end
    AG[AI Trader] -- intentions --> RE
    ST[Stratégies déterministes] -- intentions --> RE
    LAB[AI Research Lab] -. propositions .-> OWN
    MG[Passerelle de modèles]
    SM[Gestionnaire de sources]
    DB[(PostgreSQL : état, files, audit)]
    PQ[(Parquet + DuckDB : marché)]
    UI[Interface et notifications]
  end
  T <--> XM
  AG --> MG
  LAB --> MG
  MG <--> FIA
  SM <--> SRC
  SM --> AG
  SM --> LAB
  T -- collecte --> PQ
  GW --> DB
  UI <--> OWN
  UI --> DB
```

### 6.3 Transports

- **État et files internes** : PostgreSQL (tables d'intentions, de décisions, de commandes, de comptes rendus ;
  `SELECT ... FOR UPDATE SKIP LOCKED` et `LISTEN/NOTIFY`), chaque ligne portant le contrat JSON validé (ADR 0004).
- **Données de marché** : Parquet partitionné par provenance, compte, nature, symbole et jour ; vues DuckDB. Les
  sessions DuckDB tournent en UTC, quel que soit le fuseau de la machine.
- **Gardien** : fichiers JSON atomiques dans le dossier commun du terminal (ADR 0011).
- **Passerelle de modèles** : HTTP local, contrat `ModelRequest` / `ModelResponse` (lot 3).
- **Interface** : API FastAPI, accessible seulement par le VPN, passkeys (ADR 0015).

## 7. Comptes, modes et séparation démo/réel

- **Démo** : trois comptes de démo XM, un par approche (déterministe, hybride, agent), du même type, de la même
  devise et du même levier que le compte réel prévu (Ultra Low Micro en USD, sans bonus si disponible ; les
  caractéristiques exactes sont relevées dans MT5). Chaque compte de démo porte un **capital de mandat virtuel de
  100 USD** tenu par le Risk Engine, avec marge et stop-out émulés, quel que soit son solde virtuel.
- **Réel** (lot 6) : un compte, une instance de connecteur distincte, une configuration distincte. Le déverrouillage
  exige un document signé par la clé du propriétaire, le mot de passe saisi par lui dans le coffre-fort, la variable
  d'environnement de mode sur cette seule instance et un mandat REAL valide (ADR 0006).
- **À chaque ordre**, la passerelle compare le mode de la configuration au type de compte, au serveur et au numéro
  que MT5 rapporte ; au moindre écart, rien ne part et une alerte critique est émise.

## 8. Mandats, cycles et capital

### 8.1 Mandats

| Mandat | Risque par trade | Usage |
| --- | --- | --- |
| Recette | Taille minimale | Ordres de test de la porte 1, démo uniquement |
| M1 Mesuré | 2 % | Mode découverte et mesure, par défaut en démo et au canari réel |
| M2 Offensif | 10 % | Démo et ombre ; réel seulement avec certificat |
| M3 Très offensif | 20 % | Idem |
| M4 Extrême | 33 % | Idem |

Paramètres communs (mandat signé) : risque ouvert total au plus 1,5 fois le risque par trade ; marge totale au plus
50 % du capital de trading ; positions simultanées, trades par jour, pause de 30 minutes après 3 pertes consécutives ;
plancher de capital (10 USD) ; filtre de spread ; fenêtres d'annonces ; règles de détention. Le risque par trade ne
monte jamais après une perte, ni parce qu'un objectif n'est pas atteint, ni parce qu'une échéance approche. Plafond
absolu : 50 % par trade.

**Taille** : sans avantage mesuré, mode découverte (taille minimale ou M1). Avec un certificat, le risque par trade
est le plus petit entre le mandat signé et k fois la fraction de Kelly calculée sur la borne basse de l'avantage ;
au-delà de k = 2, la capitalisation est refusée. Le risque s'applique au **capital de dimensionnement** : par défaut,
le capital courant plafonné à la référence (100 USD) fois un multiple signé (1 par défaut). Une forte hausse du
capital n'augmente donc pas d'elle-même les tailles ; relever le plafond exige un nouveau mandat signé (ADR 0021).

### 8.2 Six notions de temps indépendantes (ADR 0020)

| Notion | Définition | Réglage | Ce qu'elle ne fait jamais |
| --- | --- | --- | --- |
| Cycle financier | Période comptable du capital de mandat : hebdomadaire, mensuelle, de durée personnalisée ou continue ; fin anticipée possible à un objectif de gain ou à une limite de perte | `Mandate.cycle` (`FinancialCycle`) | Fermer une position, déposer, retirer, remettre le capital à niveau en réel, changer une fenêtre d'évaluation |
| Période de reporting | Rythme des rapports : résumé quotidien, rapports hebdomadaires et mensuels | `Mandate.reporting` | Influencer le trading |
| Horizon d'une stratégie | Scalping autorisé, intrajournalier, swing ou position ; choisi par l'agent parmi les horizons autorisés | `StrategyRef.horizon`, `Mandate.holding.allowed_horizons` | Dépendre de la durée du cycle |
| Durée de détention | Règles de la stratégie, du stop, du mandat, des horaires de marché et du week-end | `Mandate.holding` (`HoldingRules`) | Être écourtée par la fin d'une semaine, d'un mois ou d'un cycle |
| Fenêtres d'évaluation | Porte technique, canari, porte statistique, comparaison d'approches, futilité, apport d'une source, revue | `config/control/evaluation_windows.yaml` (`EvaluationWindows`), en jours de trading ou en trades | S'exprimer en cycles ou s'allonger quand le cycle s'allonge |
| Budget de perte | Montant total que le propriétaire accepte de perdre, toutes périodes confondues ; éventuellement par cycle | `Mandate.loss_budget` ; total obligatoire en réel | Être réinitialisé par un nouveau cycle, une remise à niveau virtuelle ou un dépôt (ADR 0025) |

Exemple : passer d'un cycle hebdomadaire à un cycle mensuel ne change ni la porte technique (20 jours de marché
consécutifs sans incident), ni la porte statistique (150 trades au moins), ni l'évaluation d'une source (40 jours de
marché).

### 8.3 Gestionnaire de cycles

- Cycles **hebdomadaires**, **mensuels**, de **durée personnalisée** ou **continus**, sans remise à niveau
  automatique ; capital de référence de 100 USD.
- Fin anticipée optionnelle d'un cycle à un objectif de gain ou à une limite de perte : nouvelles entrées
  suspendues, positions gérées selon leurs règles, proposition au propriétaire. Après la limite de perte du cycle, la
  reprise se fait sur décision du propriétaire (`resume_after_loss_limit: OWNER`, par défaut) ou au cycle suivant
  (`NEXT_CYCLE`, impossible en fonctionnement continu). Le budget global de perte atteint ne permet **aucune** reprise
  automatique : seul un nouveau mandat signé rouvre les entrées (ADR 0028).
- Un cycle est une vue du registre comptable en ajout seul : à chaque borne, les positions ouvertes sont valorisées au
  marché et ce latent est reporté au cycle suivant, sans double comptage (ADR 0025).
- Politique de capital en fin de cycle : **capital fixe** (gain proposé au retrait, perte à recharger éventuellement
  par le propriétaire), **capitalisation** (capital reporté) ou **sécurisation** (une part du gain mise en réserve,
  hors dimensionnement). En démo seulement, le registre virtuel peut repartir de 100 USD pour la mesure ; en réel,
  rien n'est automatique.
- Politiques, cycles et risques comparés en ombre sur les trades réels de la démo (`config/demo/shadow.example.yaml`).

### 8.4 Objectifs de rendement et gestion des bénéfices

- Seuils configurables (par défaut +25, +50, +100 et +200 %), mesurés depuis le début du cycle ou depuis la
  référence. Ce sont des repères de mesure et de proposition, jamais des obligations.
- Objectif atteint : le système applique l'action prévue au mandat en attendant votre décision (par défaut :
  poursuivre, sans hausse de taille), puis l'agent analyse la situation et vous propose les options : **poursuivre**,
  **réduire l'exposition**, **sécuriser une partie des bénéfices**, **conserver les gains** hors dimensionnement,
  **vous proposer un retrait**, **suspendre les nouvelles opérations** pendant une durée fixée (`pause_hours`, de 1 à
  168 heures, reprise automatique ensuite) ou **attendre la période suivante** (`WAIT_NEXT_PERIOD`) (`TargetEvent`).
  Aucune de ces options ne bloque l'agent jusqu'à votre intervention. Un retrait n'est jamais automatique : vous le
  faites vous-même (ADR 0028).
- L'objectif est détecté sur l'équité valorisée au marché, mais un gain latent n'est jamais présenté comme acquis ni
  retirable : le `TargetEvent` sépare solde et latent, et le montant retirable au plus est calculé sur le solde seul.
  Solde, équité, réalisé, latent, commissions, swaps, frais, flux manuels, disponible, réserve et capital de
  dimensionnement sont toujours distingués ; dépôts et retraits ne sont jamais de la performance.
- Sur l'historique externe, à 10 % de risque sur 3 mois, arrêter les entrées après +100 % porte la probabilité de
  finir la période au-dessus de +100 % de 17 à 43 %, et plafonner les tailles à 30 % ; l'effet est en grande partie
  mécanique (le témoin au hasard en profite aussi).
- Rapport périodique : résultat après tous les coûts, objectifs atteints temporairement et en fin de période, pertes,
  qualité des trades, décisions de l'IA, coûts d'IA et de données, ombres, comparaison au témoin, incidents ;
  propositions chiffrées avec leurs conséquences mesurées.

## 9. Chaîne de décision et d'ordre

1. Une stratégie ou l'agent émet un `TradeIntent` (jamais de taille définitive) ou un `ManagementIntent`.
2. Le Risk Engine vérifie le mandat, l'arrêt d'urgence, l'éligibilité du symbole, le stop, la fraîcheur des données,
   le spread, la marge (au plus 50 %), le risque ouvert, les plafonds, la pause et le plancher ; il calcule la taille
   en décimal, arrondie vers le bas au pas ; il émet une `RiskDecision`.
3. Le Compliance Engine applique les règles de XM et les débits ; il émet une `ComplianceDecision`.
4. Le service de contrôle émet une `OrderCommand` signée (HMAC), avec son identifiant d'idempotence et son
   commentaire `tia:<12 caractères>`.
5. La passerelle vérifie signature, échéance, compte, serveur, mode et arrêt d'urgence ; journalise l'envoi
   (`SENDING`) ; vérifie l'ordre (`order_check`) ; l'envoie ; rend compte (`ExecutionReport`).
6. Issue incertaine : `UNKNOWN`, réconciliation par commentaire et numéro magique, jamais de renvoi automatique.
7. Réconciliation permanente ; toute position sans stop est fermée et signalée ; toute position inconnue est signalée.

Arrêt d'urgence : `PAUSE_ENTRIES` (plus d'entrée, gestion des positions maintenue) et `CLOSE_ALL_AND_LOCK` (tout
fermer, tout bloquer). Déclencheurs : propriétaire (interface, CLI, Telegram), gardien, Risk Engine, chien de garde.
Réarmement : document signé par le propriétaire, jamais depuis Telegram.

## 10. AI Trader

- **Approches comparées** : A déterministe (bibliothèque de règles) ; B hybride (signaux quantitatifs, l'IA choisit,
  filtre, ajuste la taille dans les bornes, interprète les actualités) ; C agent décisionnaire (l'IA décide avec ses
  outils, y compris hors bibliothèque, avec le risque minimal pour une idée non qualifiée).
- **Boucle** : veille, détection, analyse par outils, décision structurée, contrôle, exécution, gestion, apprentissage.
- **Analyses combinées** : technique, quantitative, fondamentale, macroéconomique, géopolitique, comportementale,
  informations professionnelles en temps réel ; chaque décision cite ses faits et ses sources, et l'agent doit
  justifier par sa propre analyse : une décision fondée seulement sur l'avis d'un fournisseur est refusée.
- **Outils** : données de marché, indicateurs et régimes, calendrier et actualités (en quarantaine), historique des
  stratégies, calculateur de risque, simulateur isolé, proposition d'ordre, gestion de position.
- **Calibration** : les probabilités annoncées sont comparées aux résultats ; tant que l'agent n'est pas calibré, sa
  taille proposée est ignorée.
- **Horizons** : l'agent choisit lui-même, parmi les horizons autorisés par le mandat, la stratégie et l'horizon
  adaptés à chaque opportunité : scalping autorisé, day trading, swing, momentum, volatilité, annonces, suivi de
  tendance, stratégies quantitatives ou adaptatives, et toute stratégie qualifiée par le laboratoire. Une position
  pertinente n'est jamais fermée parce qu'une semaine, un mois ou un cycle se termine ; horaires de marché, règles de
  détention et restrictions opérationnelles restent applicables.
- **Évaluation** : l'agent est jugé sur sa rentabilité nette après tous les coûts, la qualité de ses décisions
  (comparaisons appariées avec l'approche déterministe et le témoin, calibration), sa capacité d'adaptation (résultats
  par régime, réaction aux événements, apprentissage mesuré par le laboratoire) et la robustesse de ses résultats
  (stabilité entre sous-périodes, coûts majorés, dispersion), jamais sur le respect d'une échéance. Les comparaisons
  entre approches déterministe, hybride et agentique sont conservées.
- **Interdits** : modifier un mandat ou une limite, augmenter la taille, la fréquence ou l'exposition pour rattraper
  une perte, atteindre un objectif ou devancer une échéance, ouvrir sans stop, élargir un stop, renforcer une position
  perdante, accéder aux secrets ou à l'espace client, exécuter une instruction trouvée dans un contenu externe.

## 11. AI Research Lab

### 11.1 Mission et autonomie

Le laboratoire cherche en permanence de nouveaux avantages statistiques et décisionnels. Il fonctionne seul, y
compris marchés fermés ; ses travaux lourds tournent en priorité basse, ou le week-end, pour ne jamais ralentir
l'exécution.

### 11.2 Fonctions

| Fonction | Méthode | Production |
| --- | --- | --- |
| Rechercher de nouvelles stratégies | Hypothèses issues de la littérature, des données et des échecs | Expériences préenregistrées |
| Consulter des publications scientifiques et professionnelles | API autorisées (arXiv, Semantic Scholar, Crossref, sources sous abonnement), dans le respect de leurs conditions | Fiches de lecture liées à des hypothèses |
| Analyser les opérations gagnantes et perdantes | Autopsie des trades : contexte, décision, exécution, coûts | Enseignements, ajustements proposés |
| Identifier les opportunités manquées | Signaux non pris comparés à leur issue | Statistiques de manque, règles proposées |
| Étudier les réactions aux actualités | Études d'événements sur le calendrier et les dépêches | Profils de réaction par instrument |
| Identifier les comportements récurrents | Saisonnalités intrajournalières, sessions, motifs | Hypothèses testables |
| Construire et tester des hypothèses | Registre, préenregistrement, tests corrigés | Résultats, y compris négatifs |
| Comparer indicateurs et facteurs | Plans d'expérience, correction des tests multiples | Classements avec intervalles |
| Détecter les changements de régime | Volatilité, tendance, corrélations, modèles de régime | État de régime publié aux stratégies |
| Évaluer les fournisseurs d'informations | Avec et sans la source sur les mêmes situations | Score d'apport, recommandation |
| Détecter les stratégies qui s'usent | Contrôle séquentiel des résultats récents | Alerte de dérive, suspension proposée |
| Comparer les modèles d'IA | Mêmes situations, en ombre, mesures appariées | Classement par rôle, coût et latence |
| Proposer des améliorations | Nouvelle version d'une stratégie | Candidate soumise à la qualification |

### 11.3 Outils de gouvernance

- **Registre d'expériences** : chaque expérience est enregistrée avant d'être lancée (hypothèse, famille de tests,
  données et provenance, indicateurs, taille minimale, seuil, critères de succès, d'échec et de futilité) ; les
  échecs restent au registre et comptent dans la correction des tests multiples.
- **Bibliothèque évolutive de stratégies** : versions figées, statut (`DRAFT`, `LAB_CANDIDATE`, `DEMO_ADMITTED`,
  `OFFENSIVE_QUALIFIED`, `SUSPENDED`, `RETIRED`), lien vers le code et vers les expériences qui les fondent.
- **Mémoire persistante des connaissances** : chaque connaissance (hypothèse, confirmée, réfutée, usée) cite ses
  expériences, ses sources et leur provenance ; l'AI Trader la consulte en lecture seule.
- **Isolement** : compte de service dédié, schéma de base séparé, copies des données, aucun accès au courtier, aux
  secrets d'exécution ni au compte réel ; accès aux modèles et aux sources par leurs passerelles, sous budget.
- **Qualification** : aucune stratégie n'est activée sans passer les portes (section 16) ; l'activation reste un acte
  du propriétaire.
- **Biais d'anticipation des modèles** : un modèle d'IA n'est jamais évalué sur des données antérieures à sa date de
  connaissance (`knowledge_cutoff` du registre) ; ses performances se mesurent sur données postérieures, en pratique
  en temps réel.

## 12. Passerelle de modèles agnostique

- **Fournisseurs** : Anthropic, OpenAI, Google, DeepSeek, Qwen, modèles spécialisés en finance, modèles locaux,
  modèles statistiques et d'apprentissage automatique ; la liste reste ouverte. Trois familles d'adaptateurs couvrent
  l'essentiel : Anthropic natif, compatible OpenAI (OpenAI, DeepSeek, Qwen, serveurs locaux, à vérifier pour chaque
  fournisseur) et Google ; les modèles internes (statistiques, ML) passent par le même registre.
- **Registre administrable** depuis l'interface sécurisée : modèle, fournisseur, rôles autorisés, classes de données
  autorisées (données publiques, actualités externes, stratégie interne, état du compte, conversation du
  propriétaire), prix, budget mensuel, date de connaissance, statut (`CANDIDATE`, `SHADOW`, `ACTIVE`, `RETIRED`),
  référence de secret.
- **Choix d'un modèle** par rôle selon les mesures : qualité de décision après coûts, calibration, validité des
  sorties structurées, latence, fiabilité, coût.
- **Expérimentations comparatives** : plusieurs modèles sur les mêmes situations de marché, en ombre, sur un
  échantillon et sous budget ; comparaisons appariées.
- **Frugalité** : un modèle, un rôle ou un agent supplémentaire n'est activé qu'après démonstration de sa valeur
  ajoutée, ou d'une valeur égale à moindre coût ; par défaut, un seul modèle décide.

## 13. Sources d'intelligence financière

- **Gestionnaire évolutif** : chaque fournisseur est un adaptateur déclaré (`SourceDescriptor`) ; en ajouter un ne
  modifie pas le reste du système.
- **Droits** vérifiés avant usage : collecte automatisée, usage algorithmique, décision de trading, stockage,
  transmission à un fournisseur d'IA, apprentissage ; chaque droit cite sa preuve.
- **Quarantaine** : tout contenu est une donnée, présentée aux modèles comme telle, jamais comme instruction.
- **Mesure d'impact** : décisions avec et sans la source sur les mêmes situations, fiabilité, coût ; une source sans
  apport après 40 jours de marché (huit semaines, `EvaluationWindows`) est proposée à la résiliation.
- **Abonnements** administrés depuis l'interface : saisie masquée, stockage au coffre-fort, plafonds de budget,
  alertes à 80 %, coupure à 100 %, source de secours par type de donnée.
- **Point de départ** : configuration Lancement (MT5, calendrier MetaTrader, sources primaires, Myfxbook gratuit,
  CFTC, FMP Starter), évolutive si la valeur ajoutée est démontrée.

## 14. Univers de trading dynamique

- **Découverte** : chaque jour, tous les symboles du compte et leurs caractéristiques sont relevés dans MT5 ; les noms
  de symboles de XM varient selon le type de compte et ne sont jamais codés en dur.
- **Éligibilité** recalculée chaque jour, par mandat et par stratégie : mode de trading ouvert ; classe autorisée ; à
  la taille minimale, risque au stop prévu inférieur au risque du mandat ; coût d'un aller-retour sous 0,15 R ; marge
  à la taille minimale sous 50 % du capital de trading ; données fraîches ; séance ouverte ; spread sous deux fois sa
  médiane horaire ; activité suffisante.
- **Sélection par le contexte** de marché, jamais par préférence pour un instrument.
- **Annonces, cryptomonnaies et autres classes** : étudiées en simulation et en démo, sous réserve de disponibilité et
  de conformité ; en réel seulement après qualification.

## 15. Données et provenance

- `DataOrigin` obligatoire : `EXTERNAL_HISTORICAL` (autre courtier ou fournisseur), `XM_DEMO`, `XM_REAL`,
  `SIMULATED` (jamais une preuve). Les rapports et l'interface séparent toujours historique externe et mesures XM.
- **Collecte dès le lot 1** sur le compte de démo de référence : caractéristiques de tous les symboles, ticks et
  spreads de l'univers de collecte, barres M1, marge par lot, horloge du serveur, calendrier économique.
- **Qualité** : contrôle des trous, doublons, horodatages ; rattrapage après coupure ; rapport quotidien.
- **Conservation** : données de marché conservées sans limite, compressées ; état et audit sauvegardés chaque jour
  hors du VPS.

## 16. Méthode statistique et qualification

| Porte ou décision | Règle | Données |
| --- | --- | --- |
| Entrée en démo (porte 2) | Critères préenregistrés, sans test de significativité : gain net positif après coûts, encore positif avec des spreads multipliés par 1,5, positif sur au moins deux sous-périodes sur trois, au moins 150 trades. Une admission exige aussi des coûts et des données justifiés (ADR 0036, amendement 1) | Historique externe ou XM |
| Remplacement d'une approche | Test unilatéral, apparié quand c'est possible, au seuil de 10 %, au moins 150 trades par approche ; sans différence, la plus simple l'emporte | XM démo, prospectif |
| Porte statistique du mandat offensif | Test unilatéral du gain net moyen > 0 au seuil de 5 %, correction de Holm sur les candidats évalués ensemble, au moins 150 trades, regards intermédiaires selon Haybittle-Peto (p < 0,001 avant la taille prévue), meilleur que son témoin ; certificat signé par l'évaluateur, vérifié par le Risk Engine | XM démo et réel, prospectif uniquement |
| Futilité | Après 100 trades, borne haute de l'intervalle unilatéral à 90 % sous zéro | XM |
| Exploration du laboratoire | Benjamini-Hochberg à 10 % pour trier ; Sharpe dégonflé pour retenir le meilleur de N essais | Toutes, étiquetées |

**Taille d'échantillon** : n = ((z(1-α) + z(puissance)) × σ / δ)², puissance 80 %. Au seuil de 5 %, détecter +0,2 R
demande 223 trades si σ = 1,2 R et 1 212 si σ = 2,8 R ; le plancher de 150 trades garantit une trentaine de trades
gagnants pour une stratégie convexe.

**Stratégie non validée** : ses probabilités sont inconnues. L'interface affiche l'estimation historique, marquée
« non validée », à côté de la référence du témoin mesurée dans les mêmes conditions, sans assimiler l'une à l'autre.

**Écart démo et réel** : jusqu'à la mesure du canari réel, les résultats de démo sont aussi présentés avec des coûts
majorés de 25 %.

**Fenêtres d'évaluation** : toutes les durées de qualification se comptent en jours de trading, en trades ou en heures
(`config/control/evaluation_windows.yaml`, contrat `EvaluationWindows`) : porte technique sur 20 jours de marché
consécutifs sans incident critique, canari sur 50 trades réels, porte statistique sur 150 trades au moins, comparaison
d'approches sur 150 trades, futilité après 100 trades, apport d'une source sur 40 jours de marché, revue après 20 jours
de marché sous la médiane simulée, délai de 24 heures avant une hausse de risque. Aucune ne dépend de la durée du cycle
financier ; leurs planchers sont imposés par le contrat.

**Horizons** : les probabilités d'atteindre un objectif se mesurent pour chaque horizon (1 semaine, 2 semaines, 1, 2 et
3 mois), en distinguant l'objectif atteint temporairement et le niveau de fin de période, sur trajectoires historiques
continues et par bootstrap par blocs de jours consécutifs (`research/sim_v3`), jamais en multipliant des résultats
hebdomadaires supposés indépendants.

## 17. Interface et communication

- **Web responsive** (ordinateur et téléphone, installable comme application), accessible seulement par le VPN,
  connexion par passkey (ADR 0015).
- **Vues** : trader opérationnel, laboratoire, stratégies, modèles d'IA, sources, abonnements, comptes, cycles et
  périodes de reporting, gains et pertes, objectifs atteints et propositions, expérimentations, coûts, alertes et
  incidents, paramètres du mandat.
- **Conversation avec l'agent** : questions, explications de décisions, analyses, propositions. Une proposition qui
  touche au mandat devient un brouillon que le propriétaire signe ; la conversation ne passe aucun ordre hors chaîne
  et ne modifie aucune limite.
- **Notifications** : Telegram, courriel, interface. Depuis Telegram, seules les commandes qui réduisent le risque
  sont acceptées ; les opérations sensibles se font exclusivement dans l'interface, après réauthentification.

## 18. Sécurité

- Secrets : coffre-fort par compte de service (DPAPI), saisie au clavier, rotation documentée ; jamais en clair hors
  du processus qui les utilise.
- Réseau : aucun port ouvert hors VPN ; bureau à distance seulement par le VPN ; compte du fournisseur de VPS avec
  MFA ; mises à jour Windows et antivirus actifs.
- Base : rôles au moindre privilège ; l'agent n'écrit que des intentions ; le laboratoire ne lit que des copies.
- Injection : contenus externes marqués `untrusted`, jamais en message système ; campagnes d'injection en recette.
- Audit : journal en ajout seul, chaîné par empreintes ; vérification quotidienne.
- Dépendances : épinglées, revues, analysées ; détection de secrets à chaque commit.
- Incident : arrêt d'urgence, conservation des preuves, analyse, correction, nouvelle porte avant reprise.

## 19. Exploitation

- VPS Windows : 4 processeurs virtuels, 8 Go de mémoire, disque SSD (à ajuster après mesure de charge, notamment
  pour le laboratoire) ; région choisie après mesure de la latence vers XM.
- Services Windows avec redémarrage automatique ; au démarrage, réconciliation avant tout nouvel ordre.
- Supervision externe hors du VPS ; sauvegardes quotidiennes chiffrées hors du VPS, restauration testée.
- Runbook dans `docs/runbook/` : installation, démarrage, saisie des secrets, arrêt d'urgence, réarmement, incidents,
  sauvegarde et restauration.

## 20. Budgets

| Budget | Montant de départ |
| --- | --- |
| Capital de trading | 100 USD de référence ; aucun dépôt ni retrait automatique ; budget total de perte confirmé avant le réel |
| Fonctionnement | Configuration Lancement, 75 à 115 USD par mois (infrastructure, données, IA), évolutive si la valeur ajoutée est démontrée |
| IA | Plafond mensuel par fournisseur et par rôle dans le registre ; alerte à 80 %, coupure à 100 % |
| Développement | Temps du propriétaire avec Claude Code (ROADMAP) |

### 20.1 Comptabilité du projet

Les rapports mensuels et cumulés séparent neuf postes ; aucun n'est compensé par un autre sans être affiché.

| Poste | Source | Règle |
| --- | --- | --- |
| Capital de trading | Registre virtuel du mandat (démo), solde du compte (réel) | 100 USD de référence ; la réserve n'entre pas dans le dimensionnement |
| Profits de trading | Positions clôturées gagnantes, après spreads, commissions, glissement et swaps | Par stratégie, approche, mandat et période |
| Pertes de trading | Positions clôturées perdantes, mêmes coûts | Jamais couvertes par un dépôt automatique |
| Dépôts supplémentaires | Déclarés par le propriétaire, qui les fait lui-même hors du système | Jamais exécutés par l'agent |
| Retraits | Déclarés par le propriétaire | Seulement proposés par le système |
| Abonnements (données, sources) | Registre des abonnements | Par source, avec son apport mesuré |
| Modèles d'IA | Passerelle de modèles (jetons, appels, cache) | Par rôle, fournisseur et décision |
| Infrastructure | VPS, sauvegardes, supervision, réseau | Mensuel |
| Résultat net du projet | Profits − pertes − abonnements − IA − infrastructure | Mensuel et cumulé ; dépôts et retraits affichés à part |

Sur douze mois d'historique externe, la meilleure stratégie testée laisse un résultat net médian du projet de −960 à
−1 230 USD au budget de lancement (95 USD par mois), pour 2 à 10 % de risque par trade et tous les cycles ; couvrir
ces frais en moyenne demanderait environ 2 200 USD de capital à 2 % de risque, et jamais en médiane tant que le
rendement mensuel médian reste négatif (`research/sim_v3`).

## 21. Décisions de cadrage retenues

| Sujet | Décision |
| --- | --- |
| Compte XM | Ultra Low Micro en USD, sans bonus si disponible ; caractéristiques exactes relevées dans MT5 |
| Objectifs | +100 %, +200 % ou davantage : scénarios favorables à mesurer sur une semaine comme sur plusieurs mois, jamais des obligations |
| Capital | 100 USD de référence ; aucun dépôt, retrait, transfert ni renouvellement automatique ; budget total de perte confirmé avant le réel |
| Budget de fonctionnement | Lancement au départ, configurations supérieures si leur valeur est démontrée |
| Cycles | Gestionnaire configurable : hebdomadaire, mensuel, durée personnalisée ou continu, fin possible à un objectif ou à une limite de perte ; politiques comparées en démo |
| Horizons | Libres dans le mandat ; aucune clôture forcée en fin de semaine, de mois ou de cycle |
| Bénéfices | À l'objectif : poursuivre, réduire, sécuriser, conserver, proposer un retrait ou suspendre ; tailles plafonnées par défaut |
| Marchés | Tous les instruments techniquement compatibles avec le capital et les stratégies autorisées |
| Développement | Propriétaire avec Claude Code, lots en parallèle quand c'est pertinent |
| Notifications | Telegram ou équivalent, courriel, interface ; opérations sensibles exclusivement sous le contrôle du propriétaire |
| Conditions non techniques | Employeur, alimentation et retraits confirmés avant le réel, sans bloquer la démo |
| Autorisation XM | Obtenue par courriel ; acquise |

## 22. Glossaire

| Terme | Sens |
| --- | --- |
| R | Résultat d'un trade divisé par le risque initial (distance entre entrée et stop) |
| Mandat | Document signé qui fixe ce que le système peut faire : comptes, risques, plafonds, approches, cycle, objectifs, détention, budget de perte |
| Capital de mandat | Capital virtuel de 100 USD tenu par le Risk Engine à l'intérieur d'un compte de démo |
| Capital de dimensionnement | Capital sur lequel s'applique le risque par trade, plafonné par le mandat |
| Cycle financier | Période comptable du capital de mandat ; jamais une échéance de trading |
| Fenêtre d'évaluation | Durée fixe, en jours de trading ou en trades, d'une porte ou d'une mesure |
| Mandat en ombre | Mandat ou politique recalculés sur les trades réels d'une période sans être tradés |
| Témoin | Même stratégie avec direction tirée au hasard, simulée sur les mêmes prix |
| Porte | Ensemble de critères objectifs à remplir pour passer à l'étape suivante |
| Certificat | Preuve signée qu'une stratégie a franchi la porte statistique sur données XM prospectives |
| Historique externe | Données d'un autre courtier ou d'un fournisseur, jamais une mesure XM |
| Recette | Campagne d'ordres de test destinée à valider le socle technique |

## 23. Références

- Étude de cadrage, révision 3 (document privé du propriétaire : https://claude.ai/artifact/ANAAwVrC11rmdG9memGpcp) ;
  simulations : `research/sim_v2/` (cycles d'une semaine) et `research/sim_v3/` (horizons de 1 semaine à 3 mois).
- Décisions : `docs/adr/` ; contrats : `docs/contracts/` et `schemas/` ; règles : `docs/DEV_RULES.md` ; tests :
  `docs/TESTING.md` ; critères : `docs/ACCEPTANCE.md` ; roadmap : `docs/ROADMAP.md` ; prompts : `prompts/`.
- Documentation officielle du paquet Python MetaTrader 5 : https://www.mql5.com/en/docs/integration/python_metatrader5
