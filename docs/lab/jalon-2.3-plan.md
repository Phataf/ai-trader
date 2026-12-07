# Jalon 2.3 — Moteur de backtest événementiel : compréhension et plan

Statut : **validé par le propriétaire le 2026-12-07**, avec l'option C (visibilité des régimes et connaissances) et la
précision de l'ADR 0034 § 4 (provenance des données de marché distincte de l'exécution simulée d'un backtest).
Branche `lot2/jalon-2.3`, créée depuis `origin/main` `f0f460a` après la fusion de la PR #16.

Exigences ajoutées à la validation : unités de temps multiples ; spreads, commissions, glissement, swaps, marge,
tailles minimales et contraintes des instruments ; ordres au marché et en attente, stops et objectifs ; exécutions
partielles et données manquantes ; scénarios réalistes et de stress ; performances **brutes**, **nettes** et sous
coûts défavorables distinguées ; contrôles d'anticipation et de réutilisation des échantillons préservés ; aucune
caractéristique du courtier inventée (hypothèses documentées, jamais présentées comme des observations) ; architecture
prête pour la conduite automatique des expériences par l'agent de recherche (jalons 2.4 à 2.6).

## 1. Ce que demande le prompt (CHANTIER-2, §3, ligne 2.3)

Moteur de backtest **événementiel** sur Parquet et DuckDB : coûts d'exécution (spread observé, commission, swap,
glissement ; scénarios majorés de 25 % et spreads ×1,5), remplissage réaliste, stops serveur, **aucune information
future** (tests d'anticipation dédiés), résultats en R, `data_origin` ; même interface `TradeIntent` que le
contrôle. Hors 2.3 : validation statistique, walk-forward, reproduction de `sim_v2` et `sim_v3` (2.4), espace de
stratégies et générateur de variantes (2.5), boucle de recherche automatisée (2.6).

## 2. Conception proposée (`src/traderia/lab/backtest/`)

1. **Flux d'événements** : lecture bornée (fenêtre de dates, `PRAGMA memory_limit` ≤ 2 Go) des barres du catalogue
   du laboratoire (`SIMULATED`, `EXTERNAL_HISTORICAL` dont les droits sont établis) et, dès qu'elles existent, des
   barres `XM_DEMO` du chantier 1 par `MarketStore.as_of(..., origins=[...])`, provenances toujours nommées. Une barre
   n'est visible qu'à sa **clôture** ; la stratégie ne reçoit qu'une vue arrêtée à l'instant courant.
2. **Stratégie** : protocole `BacktestStrategy` qui reçoit la vue et rend des `TradeIntent` (aucun ordre, aucune
   taille : le dimensionnement suit les règles du mandat, risque fixe en R).
3. **Exécution simulée** : file d'ordres (marché, limite, stop, échéance obligatoire), stop serveur sur chaque
   position, jamais élargi ; ordre de remplissage conservateur dans une barre (stop avant objectif si les deux sont
   touchés) ; écart d'ouverture (gap) rempli au prix d'ouverture ; volumes arrondis vers le bas au pas, refus sous le
   minimum ; marge totale ≤ 50 % du capital.
4. **Coûts** : modèle déclaré par instrument (spread observé de la barre ou du relevé, commission, swap selon le jour
   triple, glissement) ; scénarios `REALISTIC`, `SPREAD_STRESS` (×1,5), `COST_MARKUP` (+25 %), `COMBINED_STRESS`,
   rendus dans `ExperimentResult.cost_scenarios` (contrat gelé).
5. **Résultats** : journal des trades en R (Parquet, empreinte dans `ExperimentResult.artifacts`), `data_origin` la
   plus faible des entrées, consignés par le registre 2.2 (préenregistrement, exécution, exposition **avant** la
   lecture, résultat, rejeu à l'identique).
6. **Tests d'anticipation** : données piégées (une valeur future modifiée ne change aucune décision passée),
   permutation du futur, horloge de la vue jamais en avance, contrôle que chaque barre lue a `available_at <= t`.
7. **Ressources et dépendances** : aucune nouvelle dépendance prévue (pyarrow, DuckDB et `Decimal` ; les extras `lab`
   déjà déclarés servent au besoin) ; aucun MT5, aucun modèle d'IA ; aucune migration prévue (les résultats vont dans
   les tables de la `0002`).

## 3. Points tranchés par la coordination (2026-12-07) et question restante

1. **`TradeIntent` dans un backtest : `SIMULATED`** (ADR 0034 §2 : la provenance vient du port, et le port
   d'exécution d'un backtest est simulé). Enveloppe interne au laboratoire écartée. Conditions :
   - l'étiquette `SIMULATED` de l'intention n'entre **jamais** dans `ExperimentResult.data_origins`, qui reste la
     provenance des seuls jeux de données (sinon l'étiquette `EXTERNAL_HISTORICAL` qui pilote les règles
     d'exposition se perdrait). Test dédié : un backtest sur un jeu `XM_DEMO` rend `data_origins == (XM_DEMO,)` ;
   - ces intentions restent en mémoire ou dans une base de SIMULATION, jamais dans une base OPÉRATIONNELLE (la `0003`
     l'imposera ; d'ici là, le code n'essaie pas) ;
   - « même interface » = même contrat `TradeIntent` ; aucun import de `traderia.control` (règle absolue 4) ; toute
     modélisation du risque ou de la conformité dans le backtest est propre au laboratoire et n'est jamais présentée
     comme une décision du Risk Engine ;
   - précision de l'ADR 0034 §4 (« une entrée est SIMULATED » vise les données de marché simulées, pas l'exécution
     simulée de tout backtest) : proposée au propriétaire par la coordination avec ce plan ; rien n'en dépend avant.
2. **Paramètres de coûts et de contrat hors XM : accepté**, sous conditions :
   - type propre au laboratoire, jamais `SymbolSpec`, jamais étiqueté XM, versionné et compris dans l'empreinte de la
     spécification d'expérience ;
   - chaque valeur dit si elle est une hypothèse déclarée ou tirée d'une `SymbolSpec` `XM_DEMO` ou de coûts mesurés,
     avec sa référence ;
   - sur un historique `XM_DEMO`, le backtest utilise la `SymbolSpec` XM et les coûts mesurés, jamais les valeurs
     déclarées ;
   - les hypothèses déclarées sont au moins aussi prudentes que la dernière mesure `XM_DEMO` quand elle existe ;
   - aucune valeur tirée des données FTMO (source abandonnée).
3. **Visibilité des connaissances et des régimes (arbitrage de la coordination, option C).** `LabReadPort` applique
   `recorded_at <= t` **et** `usable_at(t)` aux connaissances comme aux régimes, avec le `recorded_at` de la base
   (`lab.regime_states`, `lab.knowledge_revisions`), jamais un champ du contenu. La branche « recalculé après coup »
   du contrat (`model_trained_until <= as_of <= t`) reste réservée aux reconstructions internes des backtests du
   laboratoire, marquées comme telles et jamais servies par `LabReadPort`. Implémentation PostgreSQL validée par le
   test de conformité partagé avec le chantier 3 (`tests/contract/test_lab_read_port.py`).
4. **Données de départ.** Sans FTMO, les premiers essais techniques tournent sur des données `SIMULATED`
   (générateurs reproductibles du 2.1), puis sur l'historique `XM_DEMO` du chantier 1 dès qu'il existe. Une autre
   source externe aux droits établis serait proposée séparément, sans téléchargement avant accord.

## 4. Découpage en incréments testés

1. Flux d'événements et vue arrêtée à l'instant, tests d'anticipation.
2. Exécution simulée (ordres, stops serveur, remplissage), tests d'abord.
3. Modèle de coûts et scénarios.
4. Résultats en R, artefacts et liaison au registre (préenregistrement, exposition, résultat, rejeu).
5. Stratégie témoin déterministe et stratégie aléatoire sur données simulées, de bout en bout.
6. Documentation (`docs/lab/backtest.md`), état du chantier, PR 2.3.

## 5. Avancement

- Incréments 1 à 5 faits le 2026-12-07 : `traderia.lab.backtest` (flux et vue, exécution, coûts et scénarios,
  résultats et liaison au registre, témoins) ; référence `docs/lab/backtest.md`.
- Condition 2 précisée par la coordination (2026-12-07) et appliquée : sur historique XM, seules les valeurs
  d'exécution peuvent être déclarées ; résultat `PARTIALLY_DECLARED` (H-BT-07).
- Incrément 6 en cours : `LabReadPort` PostgreSQL (option C et visibilité après validation, migration `0006` soumise
  à la coordination avant écriture), documentation, état du chantier, PR 2.3.
