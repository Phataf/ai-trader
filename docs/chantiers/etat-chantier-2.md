# État du chantier 2 — AI Research Lab (lot 2, jalons 2.1 à 2.8)

Fichier de continuité **propre à ce chantier**, tenu par sa session à chaque fin de jalon, décision du propriétaire
ou pause. Il prime sur la mémoire de la conversation. La coordination le reporte dans `docs/PROGRESS.md`,
`docs/NEXT_STEPS.md` et `CHANGELOG.md`.

| Élément | État |
| --- | --- |
| Prompt | `prompts/CHANTIER-2-research-lab.md` |
| Worktree | `C:\Users\Administrateur\Downloads\tia-lab` |
| Branche en cours | `lot2/jalon-2.5` à `f3ecf22` (**locale**, publication non autorisée) ; `lot2/garde-0014-v2`, empilée dessus : garde atomique du budget de variantes (**locale**) |
| PR en cours | Aucune. PR n°46 (`0010`) fusionnée par le propriétaire le 2026-12-13 |
| Jalon en cours | 2.4 — validation statistique (`traderia.lab.validation`), plan validé par le propriétaire le 2026-12-07 (`docs/lab/jalon-2.4-plan.md`) |
| Prochain point d'arrêt | Accord du propriétaire avant toute publication de la 2.5 et, séparément, de la garde |

## Fait

- 2026-12-13 : `0010` fusionnée (PR n°46, `main` à `449c079`). `lot2/jalon-2.5` rebasée sur `1117159` (9 commits
  inchangés) : 2487 réussis, 1 ignoré hors PostgreSQL ; ses trois tests PostgreSQL, jamais exécutés jusque-là, réussissent
  à `f3ecf22` (journal dans `Documents/tia-journaux/pg-2.5-f3ecf22`). Suite PostgreSQL complète au
  même SHA : **2900 réussis, 1 ignoré, 0 échec**. Garde atomique du budget (`0014` provisoire) : 43 échecs attendus sur
  55 sans la migration, 55 réussites avec elle (journaux dans `Documents/tia-journaux/pg-0014`) ; une première passe,
  arrêtée, avait révélé un test fautif (version parente absente), corrigé sans toucher à la migration.
- 2026-12-13 : PR n°46 ouverte (`0010`, `97b6f0b`, rebasée sur `31fe692`). Suite complète en créneau exclusif le
  2026-12-12 de 21:52 à 22:04 UTC : **2800 réussis, 1 ignoré, 0 échec** (journal dans
  `Documents/tia-journaux/pg-0010-97b6f0b`). En CI, **1 échec** :
  `test_the_server_sets_recorded_at_and_overwrites_a_client_value`. Cause : `T0` valait l'instant d'import et l'état de
  régime est publié à `T0 + 30 s` ; la base refuse à raison un état enregistré avant sa publication, et la CI exécute ce
  test moins de 30 s après l'import. Correction du test seulement (`T0` deux minutes plus tôt), aucune règle changée.
- 2026-12-12 : décisions du propriétaire : `0010` publiable seule après suite verte, rebasage et revue ; aucune fusion ni
  migration persistante par le chantier. Plafond de 24 variantes par famille à rendre atomique en base, sans modifier
  une migration appliquée (proposition sur `lot2/jalon-2.5`, numéro `0014` provisoire). Aucune conclusion de marché ni
  qualification à partir de simulations.

- 2026-12-07 : PR 2.3 (#23) fusionnée par le propriétaire. Plan 2.4 validé : bibliothèque standard, vérifiée contre
  des références publiées (petits échantillons, probabilités extrêmes), `scipy` seulement par une PR dédiée si elle
  apporte plus de fiabilité ; reproduction à l'identique de `theory_grid.csv` et `sample_sizes.csv`, jeux
  `SIMULATED` identifiés pour le reste ; tous les essais conservés ; une conclusion historique ne remplace jamais la
  qualification prospective sur XM ; contrôle `_UNMARKED` à optimiser sans baisser ses garanties.
- 2026-12-07 : jalon 2.4, incrément 1 (`add97a9` après rebasage) : `traderia.lab.validation.splits` — jours de trading observés
  (H-VAL-01), jours entiers seulement, embargo de la séparation, walk-forward ancré et glissant, refus du segment
  scellé, purge comptée, sous-périodes. 31 tests.
- 2026-12-07 : jalon 2.4, incrément 2 (`b7c8e83` après rebasage) : `statistics` — lois normale et de Student, tests de Student,
  bootstrap par blocs, Holm et Benjamini-Hochberg, contre des références publiées ou exactes (erreur relative
  < 1e-12 jusqu'à 10⁶ ddl et 1e-14 de probabilité). La première version (`lgamma` direct) perdait 4e-9 au-delà de 10⁶
  ddl : algorithme corrigé (bêta logarithmique stable), tolérance inchangée ; `scipy` non nécessaire à ce stade.
  121 tests.
- 2026-12-08 : test de visibilité instable corrigé (attente ancrée sur l'horloge de la base, garantie de 5 s et
  assertions inchangées), extrait en PR #29 à la demande du propriétaire, fusionnée par lui ; 2.4 rebasée, doublon
  retiré.
- 2026-12-08 : incrément 3 (`7f0855e`, `636a2c3`) : Sharpe dégonflé (exemple publié retrouvé : SR0 0.1132, DSR
  0.9004 ; N = tous les essais enregistrés, aucune réduction pour dépendance), PBO par CSCV (matrice complète ou refus,
  égalités prudentes), fréquence et annualisation déclarées, valeurs manquantes refusées.
- 2026-12-08 : incrément 4 (`f6571d7`) : regards séquentiels O'Brien-Fleming (bornes publiées retrouvées), futilité
  par puissance conditionnelle, grammaire `futility_rule` version 1 (adoptée le 2026-12-08, non rétroactive), familles
  fermées après une confirmation.
- 2026-12-08 : seuils préenregistrés (`ad52b01`) : `config/lab/validation.yaml` version 1, empreinte épinglée, version
  liée à `registered_at`.
- 2026-12-08 : incrément 5 (`151e450`) : walk-forward (une exposition de la région de développement avant toute
  lecture, positions tronquées purgées, témoin aléatoire sur les mêmes fenêtres, fenêtres déjà exposées à la famille
  comptées à part), test principal préenregistré seul, décision sur la famille complète (premier résultat non
  invalidé, `p = 1` pour un essai sans valeur p), conditions `MARKET` nommées ; un résultat historique reste une
  conclusion de recherche, jamais une pièce de qualification. Valeur p brute aussi dans le backtest simple.
- 2026-12-08 : incrément 6 (`bc35100`) : `theory_grid.csv` et `sample_sizes.csv` reproduits à l'octet près (empreintes
  épinglées, aucune donnée FTMO lue) ; références synthétiques `SIMULATED` figées des statistiques (tolérance 1e-12).

- 2026-12-06 : contrats `lab` stabilisés selon le propriétaire et la coordination, puis complétés des points 5 et 6
  de l'ADR 0035 : segments scellés identifiés par leur contenu (`SealedSegment`, `segments_overlap`,
  `price_source`, `holdout_symbols`, segment obligatoire pour toute confirmation) et nature de l'affirmation
  (`claim` : `MARKET`, `TECHNICAL`, `SYNTHETIC`). Huit contrats dans `FROZEN_V1`. Détail : `docs/lab/contrats.md`.
- 2026-12-06 : `Timeframe` importé de `core/contracts/market.py` (ADR 0035 §2.4) après la fusion de la PR 1.3.
- 2026-12-06 : paquet `traderia.lab.data` (catalogue immuable et empreintes, import CSV MT5, contrôle qualité,
  générateur simulé), testé sur données fictives seulement. Détail : `docs/lab/donnees.md`.
- 2026-12-06 : `.gitignore` : exception `!src/traderia/lab/data/` (la règle `data/` excluait le paquet source),
  acceptée par la coordination ; seuls des fichiers Python y sont suivis.
- 2026-12-06 : vérification des droits de l'historique FTMO terminée côté chantier (`docs/lab/donnees.md` §5) :
  conditions FTMO du 1er novembre 2026 lues (5.2, 9.1, 9.3, 9.4.3, 9.4.5) ; droits **non établis**, conditions
  contraires à la copie ; recommandation : ne pas importer. Contradictions consignées (fuseau horaire non confirmé,
  spreads « compte réel » inexpliqués, collecte non reproductible). Rien téléchargé.

- 2026-12-07 : PR 2.1 (#13) fusionnée par le propriétaire ; contrats `lab` gelés.
- 2026-12-07 : source FTMO abandonnée (décision du propriétaire) : `research/sim_v2/fetch_data.py` ne télécharge
  plus rien (vérifie les empreintes des fichiers présents, sinon s'arrête) ; avis « source abandonnée » dans les
  README de `research/sim_v2` et `sim_v3` ; `docs/lab/donnees.md` §5.
- 2026-12-07 : `traderia.lab.registry` :
  - `exposure` : expositions de données, règles (a) et (b), équivalences déclarées dans un vocabulaire contrôlé
    (aucune correspondance par le nom), filiation des jeux ;
  - `canonical` : forme canonique du laboratoire ;
  - `records` : `ResearchRun`, `ReplayCheck` ;
  - `store` : `PgLabRegistry`.
- 2026-12-07 : migration `0002_lab_registry.py` écrite, éprouvée sur bases jetables seulement ; `roles.py` :
  `LAB_TABLES` inchangée (lue par la `0001`), plus `LAB_REGISTRY_TABLES`, `LAB_AGENT_READABLE`, `LAB_OPS_INSERT` et
  les fonctions de droits. Référence : `docs/lab/registre-schema-0002.md`.
- 2026-12-07 : réponses au chantier 3 sur `ModelGatewayPort`, toutes adoptées (`docs/intelligence/jalon-3.1-cadrage.md`
  § 0 du chantier 3) : clé `lab_experiment_id`, plafond par rôle et par jour, `LAB_KNOWLEDGE`, contrôle
  `ai_transmission` côté laboratoire, appel synchrone, `as_of` = fin de la fenêtre de données.

- 2026-12-07 : revue de la `0002` par la coordination : **approuvée** avec l'ajout obligatoire, fait — le
  déclencheur des lignes `OWNER` contrôle `strategy_spec_sha256` = `lab.strategies.payload_sha256` (ADR 0036), plus
  `scope = 'DEMO'`, `reason`, `evidence_experiment_ids`, `certificate_ref` et la fenêtre sur `now()`. Points §9
  tranchés (forme canonique non signée acceptée sous conditions, `RETIRED` maintenu, rejeu accepté sous conditions,
  noms de champs, `read committed`) : `docs/lab/registre-schema-0002.md` §9.
- 2026-12-07 : forme canonique renommée `unsigned_canonical_*` (« jamais une forme signée »), non finis refusés,
  `-0.0` normalisé, vecteurs de référence en octets exacts (`tests/unit/test_lab_canonical.py`).
- 2026-12-07 : reproductibilité (`traderia.lab.registry.reproducibility`) : `reproducibility_record` (commit,
  état de l'arbre, verrou des dépendances, configuration, jeux, graine), `result_fingerprint`, `replay_check` ; la
  base (`lab.check_replay`) n'accepte un rejeu que sur des jeux exposés par l'exécution d'origine, même
  spécification et même graine.
- 2026-12-07 : CLI `traderia lab declare` (`src/traderia/cli/lab.py`, une ligne d'enregistrement dans
  `cli/app.py`) et `research/declarations/cadrage-ftmo.yaml` : trois équivalences (`ext-ftmo-mt5`, preuve
  `research/sim_v2/params.yaml` dont l'empreinte est recalculée) et deux expositions `DECLARED` (prix
  2025-01-01 au 2026-05-17, coûts du 2026-05-15 au 2026-05-25), relançable sans doublon. `symbol_specs.csv` n'étant
  pas conservé, la preuve est `params.yaml` plutôt que la spécification FTMO.
- 2026-12-07 : README de `sim_v2` et `sim_v3` : liste des résultats dépendant de FTMO, « non utilisables comme preuve
  de qualification ou de rentabilité » (seuls `theory_grid.csv` et `sample_sizes.csv` de `sim_v2` n'en dépendent
  pas).
- 2026-12-07 : `docs/lab/interface-lot3.md` : `LabReadPort` **proposé**, en attente de la coordination et du
  propriétaire (règles R1, R2 : rien d'enregistré après l'instant lu ; questions ouvertes).

## En cours (jalon 2.3)

- 2026-12-07 : moteur de backtest `traderia.lab.backtest` écrit et testé (sans base, sans MT5, sans IA) ; référence
  `docs/lab/backtest.md` :
  - flux et vue arrêtée à l'instant (`feed`), unités agrégées connues à la fin de leur période, lecture du catalogue
    bornée (DuckDB, 2 Go au plus), trous de données relevés ;
  - exécution simulée prudente (`engine`) : marché, limite, stop, échéances, stops serveur jamais élargis, stop avant
    objectif, écarts d'ouverture, glissement, spread de la barre et plancher, commissions, swaps (triple, pas de
    week-end), tailles au pas, minimum, maximum, liquidité (exécution partielle), marge ≤ 50 %, fin des données ;
  - paramètres d'instrument sourcés (`instruments`) : hypothèses déclarées, `SymbolSpec` XM, coûts mesurés ; sur
    historique XM, seules les valeurs d'exécution (glissement, liquidité) déclarables, jamais plus favorables que la
    dernière mesure, résultat `PARTIALLY_DECLARED` ; empreinte dans `cost_assumptions` ;
  - scénarios brut, réaliste et majorés (`costs`) ; indicateurs en R et en monnaie, journal Parquet, empreinte des
    trades (`metrics`) ;
  - expérience de bout en bout (`runner`) : préenregistrement vérifié, exposition consignée avant la lecture,
    fenêtre selon la phase, résultat `COMPLETED` ou `ABORTED`, `execution_kind = SIMULATED_BACKTEST`,
    `data_origins` des seuls jeux de données ;
  - témoins de cassure et aléatoire (`witnesses`).
- 2026-12-07 : migration `0006` (numéro provisoire, `down_revision = "0003"`) et lecture PostgreSQL
  (`traderia.lab.memory.PgLabReader`) ; référence `docs/lab/registre-schema-0006.md` :
  - marques de visibilité posées à la validation (`lab.knowledge_visibility`, `lab.regime_visibility`, déclencheur
    différé `mark_visible` en `SECURITY DEFINER`, garde, ajout seul, aucun droit d'insertion) ;
  - **preuve : barrière de validation** (verrou consultatif `LAB_COMMIT_FENCE`, partagé par l'écrivain jusqu'à sa
    validation visible, exclusif dans une transaction courte de la lecture) ; marge de 5 s complémentaire
    (H-LAB-VIS-01) ; attente bornée des deux côtés, échec fermé ;
  - délais du rôle `tia_lab` ; contrainte `CHECK` sur `lab.results` (aucune conclusion `MARKET` de prudence
    `UNVERIFIED`) ;
  - noyau : `VISIBILITY_MARGIN`, `LiveReadTooRecentError`, `LabReadUnavailableError`, règle à trois termes ;
    `InMemoryLabReader(clock=...)` avec `visible_from` ; cas de conformité ajoutés ;
  - tests : conformité rejouée sur PostgreSQL, (a) à (l), garde statique `SET CONSTRAINTS` ; tests épinglés sur la
    tête passés à `"0006"`, `test_0003_goes_down_and_up_again` épinglé sur `"0003"` (accepté par la coordination).
- 2026-12-07 : hypothèses d'exécution distinguées des caractéristiques XM dans chaque résultat :
  `metrics["execution_basis"]` (hypothèses du moteur, provenance de chaque valeur d'exécution,
  `xm_observed_fills = 0`) et `metrics["execution_counts"]` (`gap_fills`, `fills_after_data_gap`,
  `liquidity_capped_fills`) ; types de compte XM (A Ultra Low Standard, B et C Standard) documentés comme variable
  de comparaison, sans aucune caractéristique supposée (`docs/lab/backtest.md` § 6).
- Reste au jalon 2.3 : revue et fusion de la PR par le propriétaire.

## Tickets

- 2026-12-07, **types de compte XM** : les mesures de coûts (futur `MeasuredCostsReadPort`) et les paramètres
  d'instrument porteront le type de compte (Ultra Low Standard pour A, Standard pour B et C) ; une comparaison
  scientifique ne se fait que sur un même type, ou avec le type déclaré comme variable. À coordonner avec le
  chantier 1 quand les spécifications XM seront collectées.

- 2026-12-07, **lecteur des coûts mesurés** (coordination) : port de lecture dans le noyau (par exemple
  `MeasuredCostsReadPort`), implémenté par `storage` sur les tables de coûts mesurés que le chantier 1 publiera
  (collecte et coûts, vers 1.7 ou 1.8). Fournisseur des données : **chantier 1**. Planification par la coordination
  quand ces tables existeront. Il remplacera la mesure fournie par l'appelant (H-BT-07) ; d'ici là, l'échec fermé et
  le statut `UNVERIFIED` couvrent le manque.
- 2026-12-07, **règle des preuves dans la base** (coordination), jalon **2.4** : la règle de `knowledge_refusals` et
  `regime_refusals` (chaque expérience citée par une connaissance `MARKET` confirmée ou un régime validé a un résultat
  non invalidé `SUPPORTED` de prudence vérifiée) devient un déclencheur de la base, avec les statistiques, quand la
  règle de preuve est formalisée. D'ici là, le contrôle Python du registre s'applique (même transaction).

## Décisions de la coordination (jalon 2.3)

- 2026-12-07 : numérotation des migrations : développement contre la tête de `main` (`down_revision = "0003"`),
  numéro fixé par l'ordre d'arrivée, rebase et renumérotation par la seconde PR, une seule tête, intégration
  PostgreSQL verte sur l'état rebasé ; numéro figé seulement une fois appliqué à `traderia_dev` (confirmé par le
  propriétaire).
- 2026-12-07 : barrière de validation **approuvée** (réponse à l'exigence du propriétaire sur `0006`) avec trois
  ajustements : barrière dans sa propre transaction courte, `lock_timeout` des deux côtés avec erreur typée,
  espace de clés à deux `int4` documenté ; tests (i), (j), (k) ajoutés. `LabReadUnavailableError` dans le noyau
  accepté. Nouvelle formulation de H-LAB-VIS-01 acceptée.
- 2026-12-07 : accord écrit donné au chantier 3 pour la colonne générée `model_budget_usd` de `lab.experiments`
  (`numeric` non borné, sans arrondi du plafond) dans sa `0005`.

- 2026-12-07 : visibilité après validation **approuvée avec corrections** : marque de validation par déclencheur de
  contrainte différé (`visible_from`), table en ajout seul, une marque par ligne, écrite par la seule fonction
  `SECURITY DEFINER` ; règle de lecture `recorded_at <= t ET visible_from <= t ET usable_at(t)` ; ligne sans marque
  invisible et signalée ; lecture en direct refusée dans les 5 dernières secondes (constante nommée) ; garde statique
  contre `SET CONSTRAINTS` ; délais de transaction du rôle `tia_lab` ; test honnête du cas `IMMEDIATE` ;
  hypothèse H-LAB-VIS-01 ; cas des lignes existantes traité explicitement. Migration **`0006` réservée au chantier
  2** (`down_revision = "0005"`), schéma soumis avant écriture ; aucune écriture PostgreSQL avant sa revue.
- 2026-12-07 : `metrics["execution_kind"] = "SIMULATED_BACKTEST"` accepté (`metrics` admet les textes) ; aucun
  changement de contrat ; `data_origins` = jeux de données seulement ; refus de `PROSPECTIVE` et `STRATEGY_FORWARD`.
- 2026-12-07 : ligne `unit/test_lab_backtest_xm.py` accordée dans `ALLOWED` de `tests/unit/test_xm_label_guard.py`.
- 2026-12-07 : schéma `0006` **approuvé** (tables de marques typées, clés étrangères, `mark_visible` en
  `SECURITY DEFINER` à `search_path` figé, garde `BEFORE INSERT`, aucun droit d'insertion, ajout seul, refus sur
  tables non vides, délais du rôle restaurés au retour arrière, garde statique, H-LAB-VIS-01, tests (a) à (f)). Noter
  dans `registre-schema-0006.md` que PostgreSQL 16 n'a pas de `transaction_timeout`. Le refus de lecture en direct
  appartient au **contrat du port** : erreur typée et constante dans le noyau, `InMemoryLabReader` l'applique ; cette
  PR porte aussi la partie prévue par le chantier 3 (un seul changement de `core/ports.py`) ; le chantier 3 relit la
  conformité, la coordination le noyau. Le rejeu utilise exactement l'instant `t` de la lecture en direct (la
  mémoire de décision 3.4 l'enregistre). Si `0006` précède le `0005` du chantier 3, la coordination renumérote.
- 2026-12-07 : condition 2 précisée pour l'historique XM : sans repli déclaré pour la commission, la marge, les pas de
  volume, le passage de jour, les swaps et le spread ; glissement et autres valeurs d'exécution déclarables tant
  qu'aucune mesure n'existe, prudents, versionnés, résultat `metrics["execution_costs"] = "PARTIALLY_DECLARED"` avec
  la liste des valeurs déclarées ; plus favorables que la mesure une fois qu'elle existe : refusés. Fait (H-BT-07).
- 2026-12-07 : H-BT-07 en **échec fermé** : avec une valeur d'exécution déclarée sur historique XM, mesure fournie ou
  déclaration explicite et vérifiable de son absence (source consultée, instant), jamais le silence ;
  `metrics["execution_prudence"] = "UNVERIFIED"` dans le second cas, résultat exploratoire, aucune conclusion
  `MARKET` (`SUPPORTED`) avant un recalcul avec une mesure (refus du registre). Fait.
- 2026-12-07 : (a) contrainte `CHECK` sur `lab.results` dans `0006` (`ALTER TABLE ... ADD CONSTRAINT`) : aucune
  décision qui conclut (`SUPPORTED`, `NOT_SUPPORTED`) pour une affirmation `MARKET` de prudence `UNVERIFIED` ; test
  sur base jetable par insertion brute en `tia_lab` ; à décrire dans `registre-schema-0006.md`. À faire avec `0006`.
  (b) côté Python dès la 2.3 : connaissance `MARKET` confirmée et régime validé refusés sans résultat non invalidé
  `SUPPORTED` de prudence vérifiée pour chaque expérience citée (`PgLabRegistry.add_knowledge`,
  `add_regime_state`, lecture des résultats dans la même transaction après les règles de la base). Fait ; la règle
  de `conclusion_refusals` couvre aussi `NOT_SUPPORTED`. `MemoryRecorder` n'écrit ni connaissances ni régimes : il
  applique `conclusion_refusals`. Base : ticket 2.4.

## Jalon 2.2 (terminé : PR #16 fusionnée par le propriétaire, `139f1b0`)

- PR 2.2 : #16, périmètre validé par la coordination ; travaux validés par le propriétaire le 2026-12-07 sous
  réserve du rebase et de la CI finale ; **fusion par le propriétaire**. Aucune fusion par le chantier.
- 2026-12-07, après la fusion de #15 (`db2154f`) : rebase fait ; la seule ligne autorisée ajoutée à `ALLOWED` de
  `tests/unit/test_xm_label_guard.py` (`unit/test_lab_exposures.py`) ; échec de CI corrigé (bloc Python trop long
  dans `docs/lab/interface-lot3.md`, que `ruff format` vérifie) ; cas accepté du test de gouvernance passé par le vrai
  contrat `StrategyStatusDecision` et une vraie signature.
- 2026-12-07, ADR 0036 point 6 (exigence du propriétaire, transmise par la coordination) : écriture vérifiée
  `record_owner_status` et lecture vérifiée `verified_status` (`traderia.lab.registry.status`), tests de la limite
  de la base (signature fausse et clé inconnue acceptées par écriture directe, refusées par l'écriture vérifiée,
  ignorées et signalées par la lecture vérifiée ; clé `gate-*` refusée partout ; aller-retour valide).
- 2026-12-07 : CI de la PR #16 à `fc7b373` : 4 contrôles sur 4 verts, fusionnable ; rapport de la coordination au
  propriétaire. Plan 2.3 (`docs/lab/jalon-2.3-plan.md`, local jusqu'à la fusion) complété des réponses de la
  coordination (`TradeIntent` `SIMULATED` sous conditions, paramètres de coûts propres au laboratoire).
- 2026-12-07, chantier 3 (`ModelGatewayPort` implémenté au jalon 3.1, branche `lot3/jalon-3.1` non validée ;
  `docs/intelligence/passerelle-modeles.md` §6, ADR 0037) :
  - rôles `RESEARCH` et `EVALUATION` (plafond journalier = plafond global du laboratoire) ;
  - chaque appel facturé produit une `CostEntry` de portée `LAB_EXPERIMENT`, `lab_experiment_id` = UUID du
    préenregistrement (décision X6 de la coordination) ;
  - budget d'une expérience enregistré une fois, jamais augmenté (`BudgetRegistrationError`), sur toute sa vie
    (nouvelles tentatives, replis, changements de modèle, relectures à coût nul) ; expérience non enregistrée :
    `BUDGET_REFUSED` ; port `LabBudgetPort` proposé (enregistrement, restant ou consommé), injecté au seul
    laboratoire, soumis à la coordination ;
  - `run_id` dans `correlation_id` (80 caractères au plus) ; `as_of` = fin de la fenêtre de données ;
    `HISTORICAL_EVALUATION` (confirmatoire ; `CUTOFF_REFUSED` si la date de connaissance du modèle est inconnue ou
    ne précède pas `as_of` d'un jour entier) ou `RETROSPECTIVE_ANALYSIS` (exploration seulement) ;
  - `LabReadPort` : référence `InMemoryLabReader` (`core/ports.py`) et test de conformité
    `tests/contract/test_lab_read_port.py`, à réutiliser par l'implémentation PostgreSQL du laboratoire.
  - Côté laboratoire : plafond enregistré = `ExperimentSpec.model_budget_usd` (compris dans `spec_sha256`), au
    préenregistrement ; une analyse confirmatoire passe par `HISTORICAL_EVALUATION`.
  - Confirmé par le chantier 3 : `register_lab_experiment` refuse tout montant différent du premier (hausse ou
    baisse), idempotent au même montant ; 0 accepté, toute réservation alors refusée (`BUDGET_REFUSED`).
    Connaissances : `InMemoryLabReader` applique `recorded_at <= t` et `usable_at(t)`.
  - **Arbitrage de la coordination (option C, adoptée)** : `LabReadPort` applique `recorded_at <= t` et
    `usable_at(t)` aux connaissances comme aux régimes, avec le `recorded_at` de la base, jamais un champ du contenu ;
    branche « recalculé » du contrat réservée aux reconstructions internes des backtests, marquées comme telles et
    jamais servies par `LabReadPort`. Aucune modification de contrat ; une phrase dans l'ADR 0037 (chantier 3).
    L'implémentation PostgreSQL (2.3) réutilise le test de conformité partagé (publié ou recalculé, enregistré
    après t : invisible).
- 2026-12-07 : **défaut trouvé dans la `0002` avant fusion** (signalé par le chantier, correction autorisée par la
  coordination dans la PR #16) : `recorded_at` n'était qu'une valeur par défaut, modifiable par le client, alors que la
  lecture « connu à t » et la fenêtre des décisions s'y fient. Correction : déclencheur `a0_recorded_at`
  (`clock_timestamp()`, premier déclencheur de chaque table, valeur du client remplacée), CHECK
  `available_at <= recorded_at` (régimes) et `updated_at <= recorded_at` (connaissances), fenêtre des décisions jugée
  sur `recorded_at` ; tests : valeur antidatée remplacée, rien d'enregistré avant sa date, fenêtre échue non rouverte
  par une date antidatée, ordre des déclencheurs, ajout seul de `recorded_at`.
- **Point pour la coordination** : le contrôle (`traderia.control`, Risk Engine au jalon 1.6) ne peut pas importer
  `traderia.lab` (contrat `import-linter`). `verify_status_journal` ne dépend d'aucune base : à déplacer vers un paquet
  que le contrôle peut importer, ou à exposer par un port, avant le jalon 1.6.
- Reporté aux jalons 2.4 à 2.6 (boucle de recherche) : interfaces internes de l'agent de recherche (générateur
  d'hypothèses, vue des connaissances), dans `traderia.lab`.
- Écriture Python des décisions du propriétaire : attend le contrat `StrategyStatusDecision` (PR des contrats v2 de
  la coordination) ; la base l'exige déjà.
- Après la fusion de la 2.2, par la coordination : application de la `0002` sur `traderia_dev` (sauvegarde,
  montée, contrôle), puis `uv run traderia lab declare research/declarations/cadrage-ftmo.yaml`.

## Préparation du jalon 2.2 (après fusion de la 2.1)

- Registre persistant (migration `0002`, sous coordination ; une migration appliquée n'est plus modifiée) :
  préenregistrements, résultats de tous les essais (interrompus, abandonnés, invalidés compris), journal en ajout seul
  des ouvertures de segments scellés, consigné avant toute lecture, avec refus des chevauchements entre expériences
  distinctes (tests dédiés) ; liens de preuve contrôlés (`MARKET` ne cite que du `MARKET`).
- Reproductibilité : empreinte canonique des spécifications, commit, verrou des dépendances, empreintes des jeux.
- Données XM : lecture des instantanés de la collecte du chantier 1 (`origin=XM_DEMO`) dans le catalogue, avec
  `price_source` `xm-demo…` ; source prioritaire de validation pour XM dès qu'elle existe.
- Boucle de recherche automatisable (hypothèse, préenregistrement, données, exécution, analyse, causes d'échec,
  mémoire, nouvelles hypothèses), ouverte à des générateurs d'hypothèses humains, statistiques ou IA sous budgets.

## Décisions du propriétaire propres au chantier

- 2026-12-06 : démarrer le jalon 2.1 sans refaire le cadrage ; laboratoire autonome non limité à des stratégies
  prédéfinies ; résultats négatifs conservés ; provenances séparées ; aucune rentabilité déduite de données
  historiques ou synthétiques ; aucun service payant ; aucune promotion ni fusion automatique.
- 2026-12-06 : orientation des huit contrats validée ; exploration, confirmation et qualification prospective
  distinctes ; coûts réalistes et majorés conservés ; `RegimeState` par instrument et horizon.
- 2026-12-06 (validation du jalon 2.1) : gel à la fusion validé ; protection persistante et globale des échantillons
  scellés contre la réutilisation indirecte ; toutes les tentatives conservées ; données simulées pour tests techniques
  et hypothèses synthétiques seulement ; FTMO : téléchargement non autorisé, la source ne bloque pas le laboratoire ;
  données XM prioritaires dès que le chantier 1 les fournit ; jalon 2.2 après intégration de la 2.1, cycle de recherche
  progressivement automatisé, ouvert aux modèles d'IA sous limites de ressources et de coûts.

- 2026-12-07 (validation du jalon 2.2) : travaux de la PR #16 validés sous réserve du rebase sur les contrats v2 et
  de la CI finale ; fusion par le propriétaire lui-même ; migration `0002` appliquée par la coordination après
  sauvegarde vérifiée. Registre validé : conservation permanente des expériences et résultats, protection entre flux
  de prix et instruments équivalents, traçabilité des données déjà exploitées, rejeu distinct d'une confirmation,
  décisions de statut signées, périodes FTMO déclarées. Garder distinctes les expériences synthétiques, techniques,
  historiques et prospectives ; les études FTMO restent non qualifiantes.
- 2026-12-07 (chantier 3) : `ModelGatewayPort` validé comme interface commune. À coordonner : rôles de recherche et
  d'évaluation, budgets par expérience, `CostEntry`, catégorie `LAB_KNOWLEDGE`. Lecture des connaissances et
  régimes selon la date de disponibilité **et** la date d'enregistrement. Budget d'une expérience jamais remis à
  zéro par un rejeu, une interruption ou un changement de modèle.
- 2026-12-07 (validation du plan 2.3) : plan validé, option C confirmée, précision de l'ADR 0034 § 4 validée ;
  moteur reproductible, rigoureux et extensible (unités de temps, spreads, commissions, glissement, swaps, marge,
  tailles minimales, contraintes des instruments, ordres au marché et en attente, stops et objectifs, exécutions
  partielles, données manquantes, scénarios réalistes et de stress) ; performances brutes, nettes et sous coûts
  défavorables distinguées ; aucune caractéristique du courtier inventée ; architecture prête pour l'agent de
  recherche ; interfaces coordonnées avec le chantier 3 ; ni FTMO, ni IA payante, ni fusion automatique, ni réel.
- 2026-12-07 (suite) : après intégration de la 2.2, jalon 2.3 selon le prompt définitif ; avancer vers les
  composants concrets d'expérimentation, de backtest et d'évaluation scientifique ; préparer l'automatisation sans
  anticiper les jalons 2.4 à 2.6 ; premiers tests techniques sans MT5 ni fournisseur d'IA payant ; coordination des
  migrations et des tests PostgreSQL ; aucune fusion automatique, aucun abonnement payant, aucun trading réel.

## Décisions de la coordination

- 2026-12-06 : `contracts/__init__.py` modifiable par la PR 2.1 pour ce seul objet ; ADR 0035 rédigée par la
  coordination ; migration `0002` réservée au schéma `lab` du jalon 2.2 (`0003` à la coordination) ; `RegimeState`
  relu par le chantier 3 sans pouvoir bloquer ; `docs/contracts/README.md` mis à jour par la coordination.
- 2026-12-06 : ADR 0035 acceptée avec les points 5 et 6 ; exception `.gitignore` acceptée ; créneau PostgreSQL
  accordé avant la PR ; la coordination termine aussi la vérification FTMO de son côté.
- Ressources : tests ciblés et `pytest -m "not demo and not integration"` pendant le développement ; suite complète
  avant une PR seulement, après avoir prévenu la coordination et vérifié 1,5 Go libres.

## Propositions à la coordination

- Registre 2.2 : signaler (et refuser pour une confirmation `MARKET`, si acceptée) un segment qui couvre le même
  marché et la même période sur un autre flux de prix (par exemple l'or XM et l'or d'un autre courtier).
- `research/sim_v2` a utilisé l'historique FTMO : ses droits ne sont pas établis (conditions FTMO 9.4.3).

## Points ouverts pour le propriétaire

- Jalon 2.5 : plan soumis (`docs/lab/jalon-2.5-plan.md` sur `lot2/jalon-2.5`) ; questions : budget de variantes par
  famille (proposé : 24), premières familles de stratégies (cassure de tendance, retour à la moyenne), ordre des
  incréments. Plan poussé en documentation seule (`lot2/jalon-2.5-plan`, `b35d544`), sans PR.
- Coordination (2026-12-08) sur le plan 2.5 : périmètre accepté ; incréments 1 à 3 d'abord, après validation du
  propriétaire ; le test de parité de l'incrément 4 est copiloté, fichier dans `tests/integration/` tenu par le
  chantier 1, stratégie et intentions attendues fournies par le chantier 2, cadré après la partie 2 du jalon 1.6 ;
  incrément 5 : fixtures `InMemoryLabReader` `SIMULATED` seulement. Aucun code 2.5 avant la réponse du propriétaire.

## Décisions du propriétaire (2026-12-08)

- Liste fermée `XM_DEMO` : ajout du seul `unit/test_lab_validation_decision.py`, fixtures en mémoire, un positif
  prospectif `SUPPORTED` et des refus (historique XM, étiquette sans exécution prospective, `EXTERNAL_HISTORICAL`,
  `SIMULATED`, prudence absente ou inconnue). Permission locale accordée par le propriétaire ; entrée revue par la
  coordination. Fait (PR #34, `aadbbda`).
- `NOT_APPLICABLE` justifié par le type de preuve : un résultat cité doit écrire `(VERIFIED, PARTIALLY_DECLARED)` ou
  `(NOT_APPLICABLE, MEASURED)` ; tout autre couple échoue en fermé (PR #34). La `0010` s'alignera au rebasage (delta
  de DDL soumis à la coordination avant écriture).
- PR #34 : rebasage après la PR #32, vrai échec `ui` identifié (port DevTools de Chrome attendu 10 s, porté à 30 s
  par la PR #32), aucun contrôle relâché ; cinq contrôles verts exigés avant la fusion manuelle.

## Points ouverts pour la coordination

- Jalon 2.4, incrément 7 : migration `0010` acceptée par la coordination le 2026-12-08 (quatre points traités).
  PR à ouvrir après la fusion de la PR #34, non empilée, une fois les `0008` et `0009` arrivées sur `main`.

- `docs/lab/interface-lot3.md` § 4 : plafond du nombre de révisions rendues par appel (chantier 3) ; les autres
  questions sont tranchées (port dans le noyau, toutes les révisions lisibles, `INSUFFICIENT_DATA` rendu).
- `src/traderia/cli/app.py` : une ligne d'enregistrement de `traderia lab`, acceptée par la coordination
  (COORDINATION §7 : résolue par celui qui rebase), signalée dans la PR.

## Anomalies ouvertes

- (aucune)

## Résultats de tests réellement exécutés

- 2026-12-08 (jalon 2.4, incréments 3 à 6, sans base), Windows 10, Python 3.13 : `uv run pytest -m "not demo and
  not integration"` → **1814 réussis, 1 ignoré** (`test_vault.py:37`), 0 échec, 2 min 12 s ; `ruff check .` et
  `ruff format --check .` propres ; `mypy` strict sans erreur (287 fichiers) ; `lint-imports` 12 contrats respectés ;
  export des schémas sans changement.
- 2026-12-08, créneau PostgreSQL accordé par la coordination (05:58–06:20 UTC), bases jetables seulement :
  - `tests/integration/test_lab_validation_registry.py` → **1 réussi** ;
  - suite complète `TRADERIA_TEST_PG_REQUIRED=1 uv run pytest -m "not demo"` → **2079 réussis, 1 ignoré, 8 échecs**,
    10 min 07 s ; les 8 dans `test_lab_registry_rules.py`, même cause : `FamilyClosedError` (règle des familles
    fermées de l'incrément 4, jamais éprouvée sur base avant ce créneau) contre des tests des expositions qui mettaient
    toutes les expériences dans une même famille ;
  - correction des tests seulement (une famille par expérience par défaut ; le test des confirmations ouvertes
    ensemble enregistre ses deux membres avant la première confirmation), aucune règle relâchée ;
    `test_lab_registry_rules.py` et `test_lab_validation_registry.py` → **39 réussis** ;
  - seconde suite complète non lancée (fin du créneau) : à refaire dans un prochain créneau ; créneau rendu ;
    `traderia_dev` non touchée.
- 2026-12-08, second créneau PostgreSQL accordé par la coordination (10:37–11:15 UTC, rendu à 10:56), branche
  `lot2/jalon-2.4-step7` (migration `0010`), bases jetables seulement :
  - `tests/integration/test_lab_validation_rules.py` → **17 réussis** ;
  - fichiers dépendants (registre, validation, schéma, sauvegarde) → **180 réussis** ;
  - suite complète `TRADERIA_TEST_PG_REQUIRED=1 uv run pytest -m "not demo"` → **2105 réussis, 1 ignoré**
    (`test_vault.py:37`), 0 échec ; `traderia_dev` non touchée ;
  - après le créneau, corrections de lint seulement dans `test_lab_validation_rules.py` (un `noqa` S608 justifié,
    un motif brut, un `noqa` inutile retiré) : `ruff`, `mypy` strict (289 fichiers) et `lint-imports` propres.

- 2026-12-07 (jalon 2.3, `0006`, lecture PostgreSQL, hypothèses d'exécution), Windows 10, Python 3.13, créneau
  PostgreSQL accordé par la coordination, bases jetables seulement :
  - `tests/integration/test_lab_visibility.py` (13), `test_lab_registry_rules.py`, `test_lab_registry_schema.py`,
    `test_pg_schema.py`, `test_pg_backup.py` → **159 réussis, 1 échec** (`test_pg_environment.py`, tête épinglée
    sur `"0003"`), corrigé puis `test_pg_environment.py` → **16 réussis** ;
  - suite complète `TRADERIA_TEST_PG_REQUIRED=1 uv run pytest -m "not demo"` → **1644 réussis, 1 ignoré**
    (`test_vault.py:37`), 0 échec, 5 min 46 s ; `traderia_dev` non touchée ; créneau rendu ;
  - après les compteurs d'exécution (code du moteur seulement, sans base) : `uv run pytest -m "not demo and not
    integration"` → **1413 réussis, 1 ignoré** ; `ruff check .` et `ruff format --check .` propres ; `mypy` strict
    sans erreur (236 fichiers) ; `lint-imports` 12 contrats respectés ; export des schémas sans changement.

- 2026-12-07 (jalon 2.3, preuves des connaissances et régimes), Windows 10, Python 3.13 :
  `tests/unit/test_lab_conclusions.py` et `tests/unit/test_lab_backtest_xm.py` → 12 réussis ;
  `uv run pytest -m "not demo and not integration"` → **1229 réussis, 1 ignoré** (`test_vault.py:37`) ; ruff, format,
  `mypy` strict (204 fichiers) et `lint-imports` propres. Deux tests d'intégration ajoutés à
  `tests/integration/test_lab_registry_rules.py` (connaissances et régimes ; résultat `UNVERIFIED` refusé).
- 2026-12-07, créneau PostgreSQL accordé par la coordination, base jetable : `TRADERIA_TEST_PG_REQUIRED=1 uv run
  pytest tests/integration/test_lab_registry_rules.py` → **37 réussis** (dont les 2 nouveaux), aucun ignoré.
- 2026-12-07 (jalon 2.3, H-BT-07 en échec fermé, refus de conclusion `UNVERIFIED`), Windows 10, Python 3.13 :
  `tests/unit/test_lab_backtest_xm.py` → 9 réussis ; `uv run pytest -m "not demo and not integration"` →
  **1226 réussis, 1 ignoré** (`test_vault.py:37`) ; `ruff check .` et `ruff format --check .` propres ; `mypy` strict
  sans erreur (203 fichiers) ; `lint-imports` 9 contrats respectés. Le refus de `PgLabRegistry.record_result`
  précède toute écriture (testé sans base) ; suite PostgreSQL non exécutée.
- 2026-12-07 (jalon 2.3, condition 2 précisée pour l'historique XM), Windows 10, Python 3.13 :
  `tests/unit/test_lab_backtest_*.py` → 82 réussis ; `uv run pytest -m "not demo and not integration"` →
  **1224 réussis, 1 ignoré** (`test_vault.py:37`) ; `ruff check .` et `ruff format --check .` propres ; `mypy` strict
  sans erreur (202 fichiers) ; `lint-imports` 9 contrats respectés. PostgreSQL non exécuté (aucun code PostgreSQL).
- 2026-12-07 (jalon 2.3, moteur, avant PostgreSQL), Windows 10, Python 3.13 : `tests/unit/test_lab_backtest_*.py`
  → 79 réussis ; `uv run pytest -m "not demo and not integration"` → **1221 réussis, 1 ignoré** (`test_vault.py:37`) ;
  `ruff check .` et `ruff format --check` propres sur les fichiers modifiés ; `mypy` strict sans erreur (202
  fichiers) ; `lint-imports` 9 contrats respectés.

- 2026-12-06, avant rebase (base `efd28e6`) : non représentatifs de l'état intégré, conservés pour mémoire (651
  réussis hors PostgreSQL).
- 2026-12-06, état intégré (rebase sur `81ec0c9`, `Timeframe` commun, points 5 et 6), Windows 10, Python 3.13 :
  `uv run pytest -m "not demo"` (PostgreSQL compris) → **895 réussis, 1 ignoré** (`test_vault.py:37`, hors Windows) ;
  `tests/contract/test_lab_contracts.py` et `tests/unit/test_lab_data.py` → 187 réussis ; `ruff check .` et
  `ruff format --check .` propres ; `mypy` strict sans erreur (136 fichiers) ; `lint-imports` 9 contrats respectés ;
  76 schémas exportés (4 mis à jour).
- 2026-12-07 (jalon 2.2, travail non validé), Windows 10, Python 3.13, bases PostgreSQL jetables :
  - `tests/unit/test_lab_exposures.py` → 60 réussis ;
  - `tests/integration/test_lab_registry_schema.py` → 48 réussis ;
  - `tests/integration/test_lab_registry_rules.py` → 24 réussis ;
  - `tests/integration/test_pg_schema.py` et `test_pg_backup.py` → 29 réussis, après correction du test de moindre
    privilège ;
  - `ruff check` propre sur les fichiers modifiés ; `mypy` strict sans erreur sur `lab` et `storage` ;
    `lint-imports` 9 contrats respectés ;
  - puis, après les ajouts de la revue (coordination prévenue, 7,5 Go libres) : `uv run pytest -m "not demo"`
    (PostgreSQL compris, bases jetables) → **1143 réussis, 1 ignoré** (`test_vault.py:37`, hors Windows) ;
    `ruff check .` et `ruff format --check .` propres ; `mypy` strict sans erreur (170 fichiers) ; `lint-imports`
    9 contrats respectés ; aucun contrat de `core` modifié (pas d'export de schémas).
- 2026-12-07, après rebase sur `db2154f` (#15) et ADR 0036 point 6 (coordination prévenue, 8,3 Go libres) :
  `uv run pytest -m "not demo"` → **1228 réussis, 1 ignoré** (`test_vault.py:37`) ; `ruff check .`,
  `ruff format --check .` propres ; `mypy` strict sans erreur (174 fichiers) ; `lint-imports` 9 contrats respectés.
