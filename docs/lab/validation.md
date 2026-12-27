# Validation statistique du laboratoire (jalon 2.4)

Paquet `traderia.lab.validation`. Plan validé par le propriétaire le 2026-12-07 : `docs/lab/jalon-2.4-plan.md`.
Document complété incrément par incrément ; la version finale accompagne la PR 2.4.

## 1. Fenêtres chronologiques (`splits.py`)

### Hypothèse H-VAL-01 : jours de trading

Un jour de trading est une **date UTC qui porte au moins une barre du jeu de données**. Le laboratoire n'invente
aucun calendrier de marché : il compte les jours que les données montrent. Conséquences connues :

- un jeu en barres intrajournalières dont la séance commence le dimanche soir UTC (forex) compte ce dimanche comme un
  jour de trading court ; l'embargo, compté en jours, est alors un peu plus court en durée. Construire le calendrier
  depuis des barres `D1` du même jeu évite ce cas ;
- un jour sans barre (jour férié, trou de données) ne compte pas.

Cette règle sera remplacée par le calendrier des séances XM quand le chantier 1 fournira des horaires mesurés, avec
leur provenance (rien n'est importé avant le reçu de provenance du jalon 1.5 et la validation du propriétaire).

### Règles

| Règle | Effet |
| --- | --- |
| Jours entiers | Une région `[start, end)` ne contient que les jours de trading entièrement compris entre ses bornes ; un jour coupé n'est jamais lu. |
| Embargo d'une séparation | `ChronologicalSplit.embargo_trading_days` retire les derniers jours de trading de chaque segment suivi d'un autre (entraînement, puis validation si elle existe). Le segment scellé reste tel que déclaré. |
| Walk-forward | `ANCHORED` (entraînement croissant depuis le début) ou `ROLLING` (longueur fixe) ; embargo en jours de trading entre entraînement et test ; pas au moins égal au test, donc fenêtres de test disjointes. |
| Segment scellé | Une région de walk-forward qui touche la période du segment scellé est refusée (`SealedSegmentOverlapError`), quels que soient ses jeux et instruments : refus prudent. Le walk-forward d'une séparation s'arrête un embargo avant le segment scellé. |
| Purge | Une observation n'appartient à un segment que si toute sa détention y tient (`start <= opened_at` et `closed_at < end`) ; celles qui chevauchent une borne sont retirées **et comptées**. |
| Sous-périodes | Années civiles UTC, ou périodes nommées déclarées avant lecture : libellés uniques, disjointes, dans la région. |
| Unités | Toutes les longueurs se comptent en jours de trading (`*_trading_days`) ; aucune fin de cycle financier ne touche une fenêtre (règle absolue 12). |

Tests : `tests/unit/test_lab_validation_splits.py`.

## 2. Statistiques (`statistics.py`)

Bibliothèque standard seule (décision du propriétaire du 2026-12-07). Les exigences d'exactitude ne baissent jamais
pour éviter une dépendance : un écart constaté va au propriétaire comme argument pour une PR `scipy` dédiée, jamais
comme une tolérance élargie.

| Calcul | Méthode | Vérifié contre |
| --- | --- | --- |
| Queue normale | `math.erfc`, sans soustraction `1 - cdf` | Queues à 5, 6 et 8 écarts-types en précision de 80 chiffres (concordantes avec Abramowitz et Stegun, table 26.1) : erreur relative < 1e-13 |
| Quantile normal | `statistics.NormalDist.inv_cdf` (AS 241) | Quantiles usuels ; inversion de la queue jusqu'à p = 1e-200 : < 1e-12 |
| Loi de Student | Bêta incomplète régularisée, fraction continue de Lentz ; `ln B(a, b)` par le reste de Stirling et `log1p` (méthode de TOMS 708), `x` et `1 - x` et leurs logarithmes calculés depuis `q = t²/df` | Formes fermées exactes pour 1 à 5 degrés de liberté (3 et 5 en précision de 50 chiffres), queues jusqu'à 1e-14 ; référence exacte pour df pair jusqu'à 10⁶ : erreur relative < 1e-12 ; valeurs critiques des tables, à la précision de leurs 6 décimales |
| `mean-r-t-test`, `paired-diff-t-test` | Student, `math.fsum` ; variance nulle refusée (aucune valeur p inventée) | Données *sleep* de Student : t = -4.0621, 9 ddl, p = 0.002833 |
| `block-bootstrap-mean` | Blocs circulaires, recentrage, `p = (1 + extrêmes) / (tirages + 1)`, jamais nulle ; graine et générateur (`python-random-mt19937`) consignés | Reproductibilité par la graine ; accord avec Student sur données indépendantes |
| Holm, Benjamini-Hochberg | Valeurs ajustées monotones, plafonnées à 1, ex aequo traités à l'identique, indépendantes de l'ordre | Exemple de Benjamini et Hochberg (1995) : 4 rejets à 0.05 (Holm : 3) |

Constat consigné : la première version, avec `math.lgamma` directement, perdait jusqu'à 4e-9 en précision relative
au-delà de 10⁶ degrés de liberté (cancellation de `lgamma` et arrondi de `df / (df + t²)`). L'algorithme a été
corrigé ; la tolérance de 1e-12 est restée.

Tests : `tests/unit/test_lab_validation_statistics.py`.

## 3. Sharpe dégonflé et probabilité de surapprentissage (`overfitting.py`)

| Calcul | Méthode | Vérifié contre |
| --- | --- | --- |
| Sharpe probabiliste | Bailey et López de Prado (2012) : asymétrie et aplatissement de population, Sharpe par période (écart-type à `n - 1`), jamais annualisé | Formule gaussienne de Lo (2002) quand asymétrie 0 et aplatissement 3 |
| Sharpe dégonflé | Bailey et López de Prado (2014) : seuil = espérance du maximum de `N` Sharpe nuls (constante d'Euler-Mascheroni, quantiles normaux) | Exemple publié : SR0 = 0.1132, DSR = 0.9004 (4 décimales) |
| PBO | CSCV de Bailey, Borwein, López de Prado et Zhu (2017) : `S` blocs contigus pairs (au plus 16), toutes les partitions `S/2`, logit du rang hors échantillon | Exemple calculé à la main ; surapprentissage construit (PBO = 1) ; configuration dominante (PBO = 0) ; bruit pur (PBO proche de 1/2) |

Règles :

- `N` (nombre d'essais du dégonflage) compte **tous** les essais enregistrés de la famille, abandonnés, échoués et
  futiles compris ; il se lit dans le registre (incrément 5), jamais dans la mémoire de l'agent. Un seul essai :
  aucun dégonflage.
- Choix prudents de la CSCV : ex aequo en échantillon, la première configuration ; ex aequo hors échantillon, la
  configuration choisie n'est pas réputée les battre ; logit nul compté comme surapprentissage ; lignes en surnombre
  retirées au début (les plus anciennes) et comptées (`rows_dropped`).
- Le seuil de PBO est préenregistré dans `config/lab/validation.yaml` (incrément 5), jamais choisi après lecture.
- **Conventions de fréquence** : tout Sharpe est par période de l'échantillon (par trade, par jour). L'annualisation
  est une conversion d'affichage déclarée par son nombre de périodes par an (`period_sharpe`, `annual_sharpe`,
  `period_variance`), jamais devinée ; un même Sharpe annuel donne un DSR différent selon la fréquence (testé).
- **Valeurs manquantes** : refusées (`finite_sample`), jamais ignorées ni imputées ; de même les valeurs non finies.
- **Essais de la famille** (`FamilyTrials`, `family_deflated_sharpe`) : `registered` compte tous les essais enregistrés ;
  `sharpes` contient le Sharpe de **chaque** essai exécuté, aucun retiré ; l'essai évalué doit y figurer ; plusieurs
  essais enregistrés avec moins de deux Sharpe connus : refus (variance inconnue, jamais supposée).
- **Dépendance des essais** : des essais corrélés équivalent à moins d'essais indépendants. Le laboratoire n'estime
  pas ce nombre effectif : `N` = tous les essais enregistrés, ce qui dégonfle davantage. Méthode consignée dans chaque
  résultat (`ALL_REGISTERED_TRIALS`, `NO_REDUCTION_CONSERVATIVE`). Une réduction (regroupement d'essais corrélés)
  demanderait une méthode préenregistrée et une revue ; elle n'existe pas.
- **Univers comparable** (`cscv_matrix`) : mêmes périodes pour toutes les configurations ; une période absente ou une
  valeur manquante fait échouer la construction, rien n'est complété ni retiré. Colonne constante en `SHARPE` :
  Sharpe infini de son signe, ou nul si sa moyenne est nulle (documenté, testé).
- Une statistique de validation n'autorise jamais un trading : elle alimente une décision de recherche (incrément 5).

Tests : `tests/unit/test_lab_validation_overfitting.py`.

## 4. Contrôle séquentiel et futilité (`sequential.py`, `registry/futility.py`)

| Calcul | Méthode | Vérifié contre |
| --- | --- | --- |
| Frontières d'O'Brien-Fleming | Frontière constante `c` sur l'échelle brownienne (`Z_k >= c / sqrt(t_k)`), `c` pour un risque global `alpha` par intégration numérique récursive (Armitage, McPherson et Rowe ; Jennison et Turnbull, chap. 19), règle de Simpson, fausse position d'Illinois | Constantes publiées (bilatéral 0.05) : 1.977, 2.004, 2.024, 2.040 pour 2 à 5 regards ; frontières 3.471, 2.454, 2.004 ; risque dépensé = alpha à 1e-9 ; grille quatre fois plus fine : écart de `c` de 5e-8 |
| Valeur p séquentielle | Ordre par étapes : franchissements antérieurs + statistique au moins aussi extrême au regard d'arrêt | Regard unique : `Q(z)` exacte ; à la frontière finale : alpha ; monotone |
| Statistique des regards | `t` du test principal converti en `z` par transformation intégrale exacte, la plus petite queue calculée directement (aucun `-inf` par arrondi ; queue bornée au plus petit flottant normal, donc `z` borné, prudent) | Cas extrêmes sur les deux queues |
| Futilité | Puissance conditionnelle pour l'analyse finale sous l'effet préenregistré, `sigma` observé | Forme fermée |

Regards : fractions préenregistrées de `min_sample` (dans `config/lab/validation.yaml`, incrément 5), le regard `k`
lit les `n_k = ceil(fraction_k * min_sample)` premières observations ; deux regards sur le même effectif sont
refusés. Le bootstrap n'a pas de regard intermédiaire. Une valeur manquante est refusée. Un arrêt n'autorise jamais un
trading : il clôt l'expérience, dont le résultat reste au registre.

### Grammaire de `futility_rule`, version 1 (adoptée le 2026-12-08)

- `none` : aucun arrêt pour futilité ;
- `conditional-power < P at N% min_sample effect D` : au premier regard où `N` % de `min_sample` est atteint (avant
  le regard final), arrêt `FUTILE` si la puissance conditionnelle sous l'effet `D` (unité de l'indicateur principal)
  est inférieure à `P` ; `0 < P <= 0.5`, `10 <= N <= 90`, `D > 0`.

Règles : validée par le registre à l'enregistrement (`FutilityRuleError`, un test par forme refusée) ; la version
appliquée est celle en vigueur à `registered_at`, consignée dans le résultat (`futility_grammar_version`) ; une
expérience enregistrée avant l'adoption garde son texte libre, jamais évalué ni refusé après coup ; une version
adoptée ne change plus.

### Familles fermées (`PgLabRegistry.register_experiment`)

Dès qu'une exposition `CONFIRMATION` existe pour une expérience d'une famille, l'enregistrement d'une nouvelle
expérience dans cette famille est refusé (`FamilyClosedError`) : elle ouvre une nouvelle famille. Le contrôle se fait
dans la transaction d'enregistrement ; le rendre inviolable par un déclencheur de la base fait partie du schéma
proposé à la coordination avec le déclencheur des preuves (incrément 7).

Tests : `tests/unit/test_lab_validation_sequential.py`, `tests/unit/test_lab_futility_grammar.py` ; familles fermées :
tests PostgreSQL de l'incrément 7.

## 5. Seuils préenregistrés (`config/lab/validation.yaml`, `config.py`)

Accordés par la coordination le 2026-12-07 à cinq conditions, toutes tenues :

| Condition | Mise en œuvre | Test |
| --- | --- | --- |
| Aucun secret | Seuils seulement | Aucune clé de type secret |
| Ligne dans `config/README.md` | Ajoutée | — |
| Chargeur typé, champs inconnus refusés | Modèles `ContractModel` (immuables, `extra="forbid"`), seuils en `Decimal` (forme canonique exacte), bornes | Une forme refusée par cas |
| Une modification ne change jamais une expérience enregistrée | Versions en ajout seul, chacune datée ; l'expérience est jugée avec la version en vigueur à `registered_at` ; empreinte sha256 de chaque version (forme canonique) **épinglée** dans `PINNED_SHA256` : version modifiée, non épinglée ou retirée = chargement refusé | Nouvelle version : l'expérience antérieure garde la version 1 et son empreinte |
| Changement de seuil = changement de règle, PR montrant ancienne et nouvelle valeur | Nouvelle version + nouvelle empreinte épinglée dans la même PR | — |

Version 1 (adoptée le 2026-12-08) : regards à 50, 75 et 100 % de `min_sample` ; bootstrap par blocs de 5
observations, 9 999 tirages (graine : celle de la spécification) ; PBO au plus 0.10 sur 8 blocs ; Sharpe dégonflé au
moins 0.95 ; écart minimal au témoin aléatoire 0 ; walk-forward ancré 250 / 60 jours de trading, embargo 5.

Version 2 (adoptée le 2026-12-17, décision N13-bis du propriétaire du 2026-12-16) : un protocole complet, dont les
seuils gelés ont des bornes dans le type (une version qui les baisse est illisible).

- **Option A** : test principal `block-bootstrap-mean`, un seul regard d'efficacité (`look_fractions: [1.0]`) ;
  alpha au plus 0.05 ; au moins 200 trades hors échantillon dans la région de développement. Une spécification
  d'exploration ou de confirmation hors de ce protocole n'est pas jugée (`protocol_refusals`, `decide`).
- **Témoin sur sa distribution** : 199 graines dérivées de celle de l'expérience (`witness_seeds`), mêmes barres,
  mêmes fenêtres, mêmes coûts ; `p_témoin = (1 + #{témoins >= stratégie}) / 200`, au plus 0.05 (`witness_test`).
  L'écart ponctuel `min_margin` ne décide plus en version 2.
- **Segment scellé** de 120 jours de trading au moins (durée vérifiée, voir plus bas), lu en une seule séance pour les
  finalistes de toutes les familles, gelées avant, avec Holm ; 30 trades au moins par finaliste, `INCONCLUSIVE`
  en dessous (valeur p comptée à 1, jamais retirée) ; R net moyen au plus nul : rejet R8 (`confirm_sealed_session`).
- **Critères R1 à R8**, qui ne peuvent que rejeter (`rejection_criteria`, `rejection.py`).
- **Branchement de R1 à R7 dans la décision** (`decide(..., rejection=...)`) : pour une affirmation `MARKET`
  d'exploration jugée en version 2, après le test principal corrigé (s'il échoue, `NOT_SUPPORTED` comme avant) :
  - un critère qui rejette donne `NOT_SUPPORTED`, avec ses raisons `R… : …`, avant les refus de marché ;
  - un rapport absent donne `INCONCLUSIVE` (« critères de rejet R1 à R7 absents ») ;
  - une stratégie hors de `trend-breakout` et `mean-reversion` donne `INCONCLUSIVE` (« aucun critère de rejet
    préenregistré ») : le protocole ne définit ses critères que pour ces deux familles ;
  - une confirmation sans verdict de la séance scellée reste `INCONCLUSIVE` (« R8 : verdict de la séance scellée
    absent ») ;
  - les huit critères (code, applicable, rejet, valeur, seuil, raison) sont consignés dans les métriques
    (`rejection_criteria`). Un rapport donné sous la version 1 est refusé ; la version 1 ne change pas.
  - Portée : les affirmations `MARKET` seulement, comme les refus de marché. Une affirmation `TECHNICAL` ou
    `SYNTHETIC` se juge comme avant : elle ne sert jamais de preuve à une affirmation `MARKET`, à un changement de
    statut de stratégie ni à un certificat (`core/contracts/lab.py`, règle du registre).
- **Segment scellé fermé** (`SEALED_SEGMENT_CLOSED`) : aucune preuve de marché n'est définie pour lui. Une séance ne
  peut donc pas confirmer ; elle peut seulement rejeter ou ne rien conclure, et elle consommerait le segment.
  `run_sealed_session` refuse toujours, avant tout enregistrement. Une confirmation lancée seule
  (`run_backtest_experiment`) sur des données autres que `SIMULATED` est refusée de même, quelle que soit son
  affirmation, avec ou sans lot de séance (`session_id`). Aucun paramètre ni réglage ne lève ce refus. Le rouvrir
  demande une preuve de marché définie, dans sa propre modification, sur décision du propriétaire.
- **Durée du segment scellé, vérifiée deux fois** : `frozen.sealed_trading_days`, 120 jours de trading au moins ;
  - à l'enregistrement (`check_sealed_length`, `registry/sealed_segment.py`), pour toute confirmation sur des données
    autres que `SIMULATED` : les jours entiers du lundi au vendredi du segment. C'est un majorant : un jour férié ne se
    voit que dans les barres. Sous 120, refus (`SealedSegmentTooShortError`). La date `registered_at` ne lève pas ce
    contrôle, et la base la refuse si elle s'écarte de son horloge (migration 0010). La base refuse aussi une provenance
    déclarée différente de celle du catalogue (migration 0002) ;
  - avant l'exposition (`sealed_trading_days`, `backtest/sealed.py`) : les mêmes jours, comptés dans les barres de
    chaque instrument. Seules leurs heures d'ouverture sont lues, jamais un prix. Sous 120, chaque exécution ouverte se
    clôt et rien n'est exposé.
- **Circuit de la séance** (fonction interne de `backtest/sealed.py`, appelée par les tests seulement ;
  `tests/unit/test_lab_sealed_segment_closed.py` tient la liste fermée) :
  - admission de chaque finaliste **avant toute lecture** : la décision d'exploration qu'elle cite est un résultat de
    décision `SUPPORTED` (Q3), d'une affirmation `MARKET`, pour la même stratégie (identifiant et version) ; R7 y a été
    jugé sur la forme structurée du témoin (ADR 0047 § 5 : la forme consignée `witness_declaration` et la relecture
    de la spécification d'exploration valent toutes deux `random_witness`), sinon la séance est refusée avant toute
    exposition et le segment n'est pas consommé ; une seule finaliste par famille (`strategy_id`) ; une seule graine
    de séance, préenregistrée par chaque finaliste (`ExperimentSpec.seed`), pour que la valeur p de la décision soit
    celle du résultat d'exécution qu'elle cite ;
  - une lecture `CONFIRMATION` par finaliste, toutes exposées sous un même lot (`DataExposure.batch_id`, attribué par
    la séance seule ; jamais hors d'une confirmation) : une seconde séance sur le même segment est refusée par le
    registre ;
  - les expositions de la séance sont consignées **ensemble**, en un seul appel (`record_session_exposures`), après
    l'ouverture de toutes les exécutions et **avant toute lecture** ; un refus clôt chaque exécution ouverte par un
    résultat interrompu, et rien n'est lu ;
  - puis `confirm_sealed_session` (Holm sur la séance, 30 trades au moins, R8) et une décision par finaliste ;
    consigner ces décisions (`decision_result`) appartient à l'appelant ;
  - **garde applicative contre la réutilisation d'un lot** (texte du propriétaire du 2026-12-18 à 07:10,
    `check_session_exposures`, `registry/exposure.py`) : elle vit dans le code des registres du laboratoire (en
    mémoire et `PgLabRegistry`) ; ce n'est pas une contrainte d'intégrité de la base. Un lot est « déjà employé » dès
    qu'une exposition le porte, et toute exposition ultérieure sous ce lot est refusée. Une exposition isolée
    (`record_exposure`, déclaration par le CLI comprise) n'ouvre jamais de lot. Avec `PgLabRegistry`, la vérification
    et les insertions de la séance se font dans une seule transaction, sous le verrou consultatif
    `lab.data_exposures` que prend déjà le déclencheur de la migration 0002 : deux séances concurrentes sous un même
    lot sont sérialisées, et la seconde est refusée ;
  - **inventaire des écrivains** (`tests/unit/test_lab_exposure_writers.py`) : seul `lab/registry/store.py` écrit
    `lab.data_exposures`, par deux méthodes, chacune derrière la garde applicative ; un nouvel écrivain fait échouer
    le test jusqu'à sa relecture ;
  - **limite connue** : la base n'applique pas cette garde. Une écriture SQL directe, hors des registres Python,
    pourrait rouvrir un segment sous un ancien lot ; son renfort en base demande une migration, après D11, sur
    demande distincte. Le verrou des décisions scellées (R7) se lève avec le code de l'ADR 0047 et cette garde,
    pour une finaliste admise seulement.
- **Décision de confirmation** (`decide(..., sealed=verdict)`), affirmation `MARKET` en version 2 seulement : le
  verdict de la séance remplace la correction de la famille d'exploration (valeur p, valeur p de Holm, taille de la
  séance, R8), consigné dans les métriques (`sealed_verdict`). **Sans la forme admise du témoin** (`witness_form`,
  texte du propriétaire du 2026-12-17 à 23:51, ADR 0047 § 5), la confirmation reste `INCONCLUSIVE` (« R7 :
  déclaration du témoin non structurée »), quel que soit le verdict : aucune décision scellée ne repose sur la ligne
  de texte. **Avec la forme admise** (`random_witness`, donnée par la séance à une finaliste admise), la décision
  suit le verdict : `NOT_SUPPORTED` (R8 ou Holm) et `INCONCLUSIVE` (moins de 30 trades) tels quels ; un verdict
  `SUPPORTED` passe par les refus de marché, et sans preuves de marché la décision reste `INCONCLUSIVE` (« preuves de
  marché absentes »). La décision consigne la forme admise (`witness_declaration`). **Limite** : aucune preuve de
  marché n'est encore définie pour le segment scellé ; le circuit n'en passe pas, donc aucune décision
  scellée n'est `SUPPORTED`. Ces preuves feront l'objet d'une demande distincte. Une forme admise sans verdict, un
  verdict donné hors d'une confirmation `MARKET` en version 2, ou d'une autre expérience, sont refusés.
- **Rapport du walk-forward** (`rejection_report`, `backtest/walkforward.py`) : les trades du test principal
  (`WalkForwardReport.closed_trades`, avec le sens et la sortie au stop), les années civiles UTC de la région de
  développement comme sous-périodes (R2), la graine de la spécification (R5) et le témoin (R7).
- **Déclaration du témoin (R7), forme structurée** (ADR 0047, `ExperimentSpec` en version 2) : le champ facultatif
  `ExperimentSpec.random_witness` (`RandomWitnessDeclaration` : `timeframe`, `lookback` entier d'au moins 1,
  `probability` dans ]0, 1], `stop_ranges` et `target_ranges` strictement positifs, `target_ranges` facultatif),
  réservé au `STRATEGY_BACKTEST`, scellé par `spec_sha256` comme tout autre champ. Absent, il est omis de toute forme
  sérialisée : une spécification sans témoin garde ses empreintes (`spec_sha256`, `payload_sha256`), et aucune
  migration n'est nécessaire. Lecture de R7 (`read_witness_declaration`) :
  - champ seul : R7 se juge sur le champ ;
  - ligne de `failure_criteria` seule : R7 se juge sur la ligne, pendant le développement ;
  - les deux : elles doivent donner la même configuration du témoin, sinon R7 rejette (« témoin déclaré deux fois
    différemment ») ;
  - aucune : R7 rejette (« paramètres du témoin absents »).

  La décision d'exploration consigne la forme lue (`witness_declaration` : `random_witness`, `failure_criteria` ou
  vide). Le verrou des décisions scellées ne se lève que pour une finaliste dont R7 a été jugé sur la forme
  structurée (voir la séance du segment scellé ci-dessus).
- **Déclaration du témoin (R7), ligne de `failure_criteria`** (`validation/declaration.py`), forme admise pendant le
  développement. Sa déclaration est une ligne unique de `failure_criteria`, champ scellé par `spec_sha256` à
  l'enregistrement :

  ```text
  R7 témoin : {"lookback": 20, "probability": "0.05", "stop_ranges": "2", "target_ranges": "2", "timeframe": "M15"}
  ```

  Format fermé : une seule ligne contient « R7 témoin », et elle commence exactement par `R7 témoin : ` ; le reste est
  un objet JSON strict, sans clé en double, inconnue ou manquante ; `lookback` entier d'au moins 1 ; `probability`
  (au plus 1), `stop_ranges` et `target_ranges` en texte décimal simple strictement positif (`target_ranges` peut
  valoir `null`) ; `timeframe` une unité connue. Ligne absente : R7 rejette (« paramètres du témoin absents ») ;
  illisible : R7 rejette avec sa raison. Le témoin employé se construit depuis la déclaration
  (`random_witness_factory`) ; R7 compare sa configuration à celle qui est déclarée.
- Bootstrap, surapprentissage et walk-forward identiques à la version 1. L'empreinte d'une version ignore les champs
  absents : celle de la version 1 est inchangée.

- **Walk-forward** (`backtest/walkforward.py`) : en version 2, les 199 témoins tournent sur les mêmes fenêtres et les
  mêmes barres, au seul scénario `REALISTIC`, sous la même purge (bras `WITNESS`) ; `WalkForwardReport.witness_means`
  donne une moyenne par graine, aucune si un témoin n'a gardé aucune position. Une spécification hors du protocole
  est refusée avant toute consignation. Coût mesuré sur le poste : environ 80 s pour un walk-forward de test.

Limite connue : `registered_at` est fourni par l'appelant ; une date antidatée choisirait une version plus ancienne.
Avec la version 2, cette limite a un effet : une expérience antidatée avant le 2026-12-17 échapperait au protocole de
la version 2. L'horodatage par la base à l'enregistrement est proposé avec le schéma du déclencheur des preuves
(incrément 7) ; d'ici là, aucune expérience n'est enregistrée dans une base persistante.

### Jours scellés et période de recherche (`research_period.py`)

Sur des données de marché, la recherche lit du 2026-05-25 au 2026-06-24 à 00:00 UTC, et rien d'autre. Le premier
segment scellé va du 2026-07-01 au 2026-12-22 compris, le second commence le 2027-01-01. Les dates sont écrites une
seule fois dans le code, sans option ; seul le propriétaire les change.

| Où | Refus sur des données de marché |
| --- | --- |
| Lancement (`backtest/launch.py`) | Période lue qui commence avant ou finit après ; walk-forward au découpage plus court que le protocole (`walk_forward_refusal`, sans appelant à ce jour) |
| Registre (`check_exposure`) | Exploration, sélection ou suivi prospectif de prix qui finit après |
| Lecture des prix (`load_dataset_bars`) | Toute lecture qui finit après |
| Catalogue (`DatasetCatalog.register`) | Tout jeu qui finit après, par import ou par instantané ; rien ne reste sur le disque. L'oubli de la borne de fin d'un import y est arrêté |
| Instantané (`snapshot_xm_demo`) | Période qui finit après, avant d'ouvrir un magasin qui a des barres |

Restent permis : compter les jours sans lire de prix (`dataset_open_times`), déclarer une période déjà vue, étudier les
coûts seuls, et toute donnée simulée. Une écriture directe dans la base, ou un programme hors du projet, n'est pas
refusée ici. Aucun chemin d'ouverture n'existe : il demandera une décision d'architecture et l'accord du propriétaire.

**Note d'origine d'une finaliste** (`registry/finalist_origin.py`) : un fichier par version dans `research/finalists/`
dit qui l'a écrite ou réglée, avec quel modèle d'IA et jusqu'où vont ses connaissances. Une valeur inconnue s'écrit
`inconnue` et interdit l'ouverture (`opening_refusals`). Toute autre façon de le dire (`inconnu`, `unknown`), une preuve
absente ou un agent d'IA sans modèle sont refusés à la lecture. Si le fournisseur du modèle ne donne que le **mois** de fin
de ses connaissances, écrire le dernier jour de ce mois : le premier cacherait des jours que le modèle a pu connaître.
La note porte aussi l'empreinte du code et celle des réglages de la stratégie (`artifact_sha256` et `config_sha256` de sa
référence).

**Modèle qui connaît un segment scellé** (décisions du propriétaire) : aucune étape d'une stratégie, écriture comprise,
ne vient d'un modèle d'IA dont les connaissances atteignent le premier jour du segment ouvert. Ce jour est le 2026-07-01
pour le premier segment et le 2027-01-01 pour le second, même si l'ouverture commence plus tard dans le segment.

- Une stratégie écrite, retouchée ou réglée par un modèle qui connaît le marché après le 2026-06-30 est jugée seulement
  sur le second segment, au plus tôt en juin 2027, jamais sur le premier.
- Si les connaissances du modèle atteignent le 2027-01-01, elle n'est jugée sur aucun des deux segments.

La date se lit dans `knowledge_cutoff`, étape par étape ; une seule étape plus tardive suffit. Une retouche d'un
composant partagé compte pour chaque stratégie qui l'emploie. Une stratégie candidate ne se retouche donc pas sans une
décision du propriétaire qui la nomme et accepte cette conséquence.

La règle est vérifiée par `sealed_opening_refusals`, qui déduit le segment des dates ouvertes, compte chaque étape,
écriture comprise, et refuse aussi une stratégie dont le code ou les réglages ont changé depuis sa note. Rien n'appelle
encore cette fonction : le futur chemin d'ouverture devra le faire.

Limites de cette vérification :

- L'empreinte du code couvre trois fichiers : le module de la stratégie, `components.py` et `composition.py`. Une retouche
  faite ailleurs, dans les contrats du noyau par exemple, ne se voit pas.
- La règle ne parle que des modèles. Une étape sans modèle (`aucun`), faite par une personne qui a pu voir les prix du
  segment, passe sans refus. La note, présentée au propriétaire avant toute ouverture, en donne la date (`done_on`).
- Une étape oubliée dans une note neuve ne se voit qu'à la relecture.

## 6. Walk-forward, test principal et décision (`walkforward.py`, `primary.py`, `decision.py`, `backtest/walkforward.py`)

### Walk-forward d'une stratégie (`run_walk_forward_experiment`)

1. Demande vérifiée comme un backtest (préenregistrement, coûts, provenances) ; phase `EXPLORATION` seulement : un
   walk-forward ne lit jamais le segment scellé.
2. **Une** exposition `EXPLORATION` de toute la région de développement `[split.start, split.validation_end)`
   consignée avant toute lecture : le calendrier des jours de trading se lit dans les barres (H-VAL-01), il faut donc
   avoir exposé la région avant de le connaître. Une exposition refusée donne un résultat `ABORTED`, rien n'est lu.
3. Fenêtres de `walk_forward_for_split` (embargo de fin de région compris) ; chaque fenêtre lit ses seules barres
   `[train.start, test.end)` et ne trade que dans `[test.start, test.end)`. L'entraînement sert d'historique :
   stratégie déterministe, paramètres préenregistrés, rien n'est ajusté (variantes : jalon 2.5).
4. Une position compte une fois, en R net. Une position fermée par la fin des barres de la fenêtre (`END_OF_DATA`)
   n'est pas terminée : sa détention atteint la fin du test, elle est **purgée**, jamais lue comme un résultat.
5. Le **témoin aléatoire** (`RandomWitness`, graine de l'expérience) tourne sur les mêmes fenêtres, les mêmes barres
   et les mêmes scénarios de coûts.
6. Une fenêtre de test qui chevauche l'exposition antérieure d'une autre expérience de la famille, ou un usage
   déclaré (`DECLARED`), sur un instrument commun ou un même sous-jacent déclaré chez un autre courtier (ADR 0035,
   § 7), est comptée à part (`previously_exposed_windows`) et sort de l'échantillon vierge ; une conclusion `MARKET`
   est alors refusée. Les expositions antérieures, les essais de la famille et l'index des sous-jacents déclarés sont
   des arguments obligatoires : un oubli ferait passer une période exposée pour vierge.
   Ordre des contrôles, avant toute lecture :
   1. contrôle des expositions de la famille : une exposition antérieure (famille ou `DECLARED`), sur données
      réelles, dont un instrument n'a pas de sous-jacent déclaré, fait refuser l'exécution, avec le nom de
      l'instrument ; une déclaration manquante ne vaut jamais « pas exposé », et rien ne se déduit des noms ;
   2. consignation de l'exposition : un instrument lu sans sous-jacent déclaré est refusé (`check_exposure`) ;
   3. lecture des barres.
   Un refus laisse un résultat `ABORTED` et aucune exposition consignée.
7. Résultat `COMPLETED`, `INCONCLUSIVE`, avec la **valeur p brute** du test principal sur toutes les positions hors
   échantillon du scénario `REALISTIC` (ordre de fermeture), les scénarios majorés, les moyennes du témoin, les
   positions purgées par bras et par scénario, l'empreinte des trades de chaque fenêtre (rejeu) et la version des
   seuils. Un test refusé (échantillon trop petit, variance nulle) laisse `p_value` vide avec sa raison.

Le backtest simple (`run_backtest_experiment`) porte aussi la valeur p brute de son test principal : c'est elle qui
compte pour la lecture unique d'un segment scellé en confirmation.

### Test principal (`primary_test_outcome`)

Seule la statistique préenregistrée : `mean-r-t-test`, `paired-diff-t-test` (série de comparaison exigée),
`block-bootstrap-mean` (paramètres des seuils en vigueur, graine de la spécification). Une statistique inconnue, ou
privée de ses données, est refusée, jamais remplacée ; une valeur manquante est refusée, jamais retirée.

### Décision sur la famille (`family_members`, `correct_family`, `decide`, `decision_result`)

- Les résultats d'un même essai portent le même jour du serveur ; des essais de jours différents comptent tous.
- Un membre par essai **enregistré** de la famille (`PgLabRegistry.family_experiments`) ; un essai sans résultat,
  abandonné, interrompu ou futile compte avec `p = 1`.
- **Aucune sélection a posteriori** : seul le premier résultat non invalidé d'un essai compte ; un nouveau passage
  ne le remplace que par une invalidation consignée.
- Sous `min_sample` observations : `INCONCLUSIVE`. Règle de futilité franchie : `FUTILE`, `NOT_SUPPORTED`.
- `MARKET` soutenue seulement si toutes les conditions tiennent : prudence d'exécution vérifiée ou sans objet, aucune
  donnée `SIMULATED`, scénarios majorés présents et non négatifs, témoin aléatoire battu de l'écart préenregistré,
  PBO sous le seuil dès que plusieurs configurations ont été essayées, Sharpe dégonflé au-dessus du seuil, aucune
  fenêtre déjà exposée. Chaque condition manquante est nommée dans les raisons.
- Le résultat de décision cite son résultat d'exécution (`decides_result_id`), reprend ses observations et ses
  scénarios, jamais l'ouverture d'un segment scellé. Il se consigne avec sa **propre** exécution (`ResearchRun` de
  décision) : la base lie chaque résultat mené à terme à une exécution unique (`lab.results.run_id`).
- `evidence_basis` : `HISTORICAL`, `SIMULATED` ou `PROSPECTIVE_XM`. Un résultat historique, même `SUPPORTED`, est
  une conclusion de recherche (`research_conclusion_only`) : il ne satisfait jamais la porte statistique du mandat
  (`is_qualification_evidence` faux) et n'autorise aucun trading. La porte appartient au contrôle et au propriétaire.

Limite de test : la branche positive de `is_qualification_evidence` demande l'étiquette `XM_DEMO`, confinée par
`tests/unit/test_xm_label_guard.py` à une liste fermée ; l'ajout d'un fichier relève de la revue de coordination et
n'a pas été fait. Seules les branches négatives sont testées.

Tests : `tests/unit/test_lab_backtest_walkforward.py` (de bout en bout, données `SIMULATED`, témoin aléatoire),
`tests/unit/test_lab_validation_walkforward.py`, `tests/unit/test_lab_validation_decision.py`,
`tests/unit/test_lab_backtest_runner.py`.
