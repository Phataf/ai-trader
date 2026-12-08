# Jalon 2.4 — Validation statistique : plan proposé

Statut : **validé par le propriétaire le 2026-12-07** (réponses à la fin du document), après approbation de la
coordination avec compléments. Le jalon 2.3 (PR #23) est fusionné ; développement sur `lot2/jalon-2.4`.
XM non requis.

## 1. Ce que demande le prompt (CHANTIER-2, § 3, ligne 2.4)

- Séparation chronologique : entraînement, validation, test scellé.
- Hors échantillon ; walk-forward ancré et glissant ; purge et embargo ; sous-périodes.
- Probabilité de surapprentissage (CSCV/PBO) et Sharpe dégonflé.
- Corrections de comparaisons multiples : Holm pour la confirmation, Benjamini-Hochberg pour l'exploration.
- Contrôle séquentiel et futilité.
- Reproduction de `research/sim_v2` et `sim_v3` en tests de non-régression.
- Témoin aléatoire.

Ce qui existe déjà et sert de socle :

- Contrats figés (ADR 0035) : `ChronologicalSplit` (embargo en jours de trading), `SealedSegment`, `PrimaryTest`
  (statistique, alternative, `alpha`, correction imposée par le but), `ExperimentSpec.family`, `min_sample`,
  `futility_rule`.
- Registre (2.2) : expositions consignées avant toute lecture, segment scellé ouvert une seule fois, résultats
  positifs, négatifs et inconclusifs conservés, rejeu vérifié.
- Moteur (2.3) : phases `EXPLORATION` et `CONFIRMATION`, résultats en R, scénarios de coûts, témoins de cassure et
  aléatoire, décision `INCONCLUSIVE` en attendant ce jalon.

## 2. Conception proposée : `src/traderia/lab/validation/`

| Module | Contenu |
| --- | --- |
| `splits.py` | Fenêtres chronologiques en jours de trading. Walk-forward **ancré** (entraînement croissant) et **glissant** (longueur fixe). Purge des observations dont l'horizon de détention chevauche la frontière, embargo de `embargo_trading_days`. Sous-périodes (années, régimes déclarés). Refus de tout chevauchement avec le segment scellé. |
| `statistics.py` | Statistiques du test principal (`mean-r-t-test`, `paired-diff-t-test`, `block-bootstrap-mean` à graine fixe). Sharpe par trade en R. Sharpe probabiliste et **dégonflé** (asymétrie, aplatissement, nombre d'essais de la famille lu dans le registre). **Holm** et **Benjamini-Hochberg** sur la famille. **CSCV/PBO** (partitions combinatoires symétriques). |
| `sequential.py` | Contrôle séquentiel à regards préenregistrés : dépense d'alpha de type O'Brien-Fleming, frontières figées avant le premier regard. Futilité : puissance conditionnelle sous l'effet préenregistré. Résultat `FUTILE` dès que la règle est franchie. |
| `decision.py` | Passage de `INCONCLUSIVE` à `SUPPORTED`, `NOT_SUPPORTED`, `INCONCLUSIVE` ou `FUTILE`, selon le seul test principal, ses seuils préenregistrés et la correction de sa famille. Conditions cumulées pour une conclusion `MARKET` : prudence d'exécution vérifiée (règle de la 2.3), aucune donnée `SIMULATED`, scénario de coûts majorés non négatif, témoin aléatoire battu, PBO sous le seuil préenregistré. |
| `walkforward.py` | Enchaîne les backtests de la 2.3 fenêtre par fenêtre, chacun avec son exposition consignée. Agrège hors échantillon seulement. Le segment scellé n'est lu qu'à la fin, une seule fois. |

Règles transversales :

- Chaque fenêtre, chaque essai et chaque regard est consigné dans le registre avant lecture. Le nombre d'essais du
  Sharpe dégonflé et la famille des corrections se lisent dans le registre, jamais dans la mémoire de l'agent : un
  essai abandonné compte.
- Les durées se comptent en jours de trading ou en trades (règle absolue 12) ; aucune fin de cycle financier ne touche
  une fenêtre d'évaluation.
- `futility_rule` reste un texte (contrat figé) : je propose une grammaire courte validée par le laboratoire à
  l'enregistrement, par exemple `conditional-power < 0.10 at 50% min_sample`. Une règle illisible est refusée. Aucun
  changement de contrat.
- Les expériences négatives, inconclusives et futiles restent consignées et alimentent la mémoire des connaissances.

## 3. Dépendances

Aucune nouvelle dépendance proposée. La bibliothèque standard suffit : `math`, `statistics.NormalDist`, `itertools`,
`random` à graine fixe. La loi de Student est calculée par la fonction bêta incomplète régularisée, en fraction
continue, et vérifiée contre des valeurs publiées. Si le propriétaire préfère `scipy`, ce sera une PR de dépendance
séparée, après accord, avec un seul chantier sur `uv.lock` à la fois.

## 4. Base de données

- **Ticket de la 2.3** : la règle des preuves (`knowledge_refusals`, `regime_refusals`) devient un déclencheur de la
  base, avec la décision statistique. Il faut une migration ; numéro à réserver auprès de la coordination, schéma
  soumis avant écriture.
- Les verdicts statistiques vivent dans `ExperimentResult.metrics` : aucune nouvelle table prévue.
- Revue de la `0006` (coordination) : le signalement des lignes sans marque (`PgLabReader`, `_UNMARKED`) parcourt
  tout l'historique à chaque lecture. Il devient un contrôle d'intégrité périodique, ou il est borné à une fenêtre
  récente, avant que les volumes croissent.

## 5. Reproduction de `sim_v2` et `sim_v3` : question au propriétaire

La source FTMO est abandonnée (2026-12-07). Tous les résultats de `sim_v3`, et ceux de `sim_v2` tirés des trades,
dépendent de ces données : ils ne sont pas reproductibles sans les fichiers FTMO, qu'il ne faut ni télécharger ni
importer. Proposition :

- reproduire **à l'octet près** les deux fichiers de `sim_v2` qui ne dépendent que de `params.yaml` :
  `theory_grid.csv` et `sample_sizes.csv` ;
- remplacer la non-régression des autres par des **jeux `SIMULATED` de référence** à graine fixe : mêmes calculs
  (cycles, séries de pertes, sensibilité aux spreads, horizons), empreintes figées ;
- laisser les résultats FTMO tels quels, comme trace du cadrage, jamais comme référence.

## 6. Préparation des données XM (situation du 2026-12-07)

Trois comptes de démonstration existent : A Ultra Low Standard (connecté, mode Hedging, `XMGlobal-MT5 9`), B et C
Standard. Le chantier 1 collectera les spécifications et les historiques.

- **Rien n'est importé** avant validation par le propriétaire des droits d'utilisation, de la provenance (reçu de
  provenance vérifié, jalon 1.5) et de l'intégrité (empreintes, contrôle qualité).
- Le laboratoire lira ces données par les interfaces de `storage` : `MarketStore` avec provenance nommée,
  `ContractStore.symbol_spec_as_of`. Il les enregistrera comme jeux du catalogue, avec leur rapport de qualité.
- Le **type de compte** devient une variable d'expérience. Une comparaison ne se fait que sur un même type, ou avec
  le type déclaré comme facteur. Il entrera dans les mesures de coûts (ticket `MeasuredCostsReadPort`, chantier 1).
- Les périodes et instruments déjà exposés (cadrage FTMO) restent exposés, quel que soit le courtier.

## 7. Découpage en incréments testés

1. `splits` : fenêtres, purge, embargo, refus du segment scellé.
2. `statistics` : tests, Holm, Benjamini-Hochberg, contre des valeurs de référence publiées.
3. Sharpe dégonflé et CSCV/PBO, contre des exemples publiés et des cas simulés.
4. `sequential` : frontières, futilité, grammaire de `futility_rule`.
5. `walkforward` et `decision`, de bout en bout sur données `SIMULATED`, avec le témoin aléatoire.
6. Non-régression `sim_v2` (deux fichiers) et jeux `SIMULATED` de référence.
7. Migration du déclencheur des preuves (après réservation), tests PostgreSQL dans un créneau de la coordination.
8. Documentation `docs/lab/validation.md`, suite complète, PR.

## 8. Questions

Au propriétaire :

1. La reproduction de `sim_v2` et `sim_v3` est-elle limitée comme au § 5 (deux fichiers à l'octet près, références
   `SIMULATED` pour le reste) ?
2. Bibliothèque standard seule, ou PR de dépendance `scipy` ?

À la coordination :

3. Réservation d'un numéro de migration pour le déclencheur des preuves.
4. Grammaire de `futility_rule` : validée par le laboratoire, sans changement de contrat, est-ce acceptable ?

### Réponses de la coordination (2026-12-07)

- **Migration du déclencheur des preuves** : plus de numéro réservé. Elle se développe contre la tête de `main` du
  moment, avec un numéro provisoire ; l'ordre d'arrivée fixe le numéro. Avant la demande de fusion : une seule tête,
  `integration-pg` verte, et un test sur une base fille `OPERATIONAL` en plus de `SIMULATION`
  (`COORDINATION.md` § 4 : « déclencheur des preuves (2.4), chantier 2, provisoire »).
- **Grammaire de `futility_rule`** : acceptée sans changement de contrat, à quatre conditions :
  - validée par le registre, avec un refus typé et un test par forme refusée ;
  - jamais de refus rétroactif d'une expérience déjà enregistrée (règle écrite, même si `traderia_dev` n'en a
    aucune) ;
  - grammaire documentée et versionnée : `grammar_version` consigné avec l'expérience ou dans les indicateurs, pour
    qu'un changement ultérieur ne réinterprète jamais une règle ancienne ;
  - évaluation déterministe, jamais une interprétation de texte libre.

  Un nouveau champ dans un contrat figé exigerait une ADR.
- **Questions 1 et 2** : transmises au propriétaire par la coordination, avec sa recommandation (bibliothèque
  standard et tests de précision contre des valeurs publiées, `scipy` seulement par une PR de dépendance si un écart
  apparaît ; reproduction limitée à ce qui ne demande pas les données FTMO). **Aucun code qui en dépend avant la
  réponse du propriétaire.**

### Compléments exigés par la revue complète de la coordination (2026-12-07, avant tout code)

1. **Conclusion de recherche et qualification** (ADR 0034 § 4, précision du propriétaire du 2026-12-07 : un backtest
   historique n'est pas une qualification prospective). Dans `decision.py`, un résultat `MARKET` `SUPPORTED` sur
   données `EXTERNAL_HISTORICAL` est une **conclusion de recherche** seulement ; il ne satisfait jamais la porte
   statistique du mandat offensif (ADR 0009), qui exige des mesures prospectives `XM_DEMO`. Le résultat le dit :
   `metrics["evidence_basis"] = "HISTORICAL"` ou `"PROSPECTIVE_XM"`. Test : aucun résultat `HISTORICAL` n'est lisible
   comme une qualification.
2. **Seuils préenregistrés sans changement de contrat.** Seuil de PBO, longueur des blocs et graine du bootstrap,
   calendrier des regards et frontières d'O'Brien-Fleming fixés avant la première lecture. `ExperimentSpec` n'a pas
   ces champs : configuration versionnée **`config/lab/validation.yaml`** (accordée au chantier 2 par la coordination
   le 2026-12-07 ; répertoire `config/lab/` à créer), dont l'empreinte sha256, calculée sur les octets canoniques du
   fichier, est consignée avec l'expérience à l'enregistrement. Conditions : aucun secret ; une ligne dans
   `config/README.md` ; lecture par un chargeur Pydantic typé qui refuse les champs inconnus ; la modifier ensuite ne
   change jamais une expérience déjà enregistrée (testé) ; tout changement d'un seuil est un changement de règle du
   laboratoire, dans une PR dont la description montre l'ancienne et la nouvelle valeur.
3. **Familles fermées.** L'appartenance à une famille (`ExperimentSpec.family`) est figée au premier regard
   confirmatoire ; une expérience ajoutée ensuite ouvre une nouvelle famille, jamais une famille élargie (sinon Holm
   et Benjamini-Hochberg seraient dégonflés après coup). Le nombre d'essais du Sharpe dégonflé compte tous les essais
   enregistrés de la famille, abandonnés, échoués et futiles compris. Testé.
4. **Unités.** Regards et fenêtres se comptent en jours de trading ou en trades seulement (règle absolue 12) ; le
   calendrier des regards consigne son unité.
5. **Walk-forward et expositions.** Chaque fenêtre consigne son exposition avant lecture ; de plus, un walk-forward ne
   lit jamais comme hors échantillon vierge une période déjà exposée à une autre expérience de la même famille : le
   journal global des expositions (`0002`) en décide.
6. **Précision de la bibliothèque standard.** Tests de référence : loi de Student pour de petits degrés de liberté (2
   à 5) et dans les queues lointaines (p < 1e-6) ; quantiles de la loi normale ; Holm et Benjamini-Hochberg avec
   ex aequo. Un échec va au propriétaire comme argument pour `scipy`, **jamais** comme une tolérance à élargir.
7. **Données XM** (§ 6) : accord ; le type de compte est un facteur d'expérience ; rien n'est importé avant le reçu
   de provenance du jalon 1.5 et la validation du propriétaire.

Plan approuvé par la coordination avec ces compléments. Les incréments du § 7 commencent après les réponses du
propriétaire aux questions 1 et 2.

### Décisions du propriétaire (2026-12-07)

- **Statistiques : bibliothèque standard pour commencer.** Calculs vérifiés contre des références publiées, en
  particulier pour les petits échantillons et les probabilités extrêmes. Les exigences d'exactitude ne baissent
  jamais pour éviter une dépendance. Si `scipy` apporte une meilleure fiabilité ou évite de réimplémenter un algorithme
  complexe, son ajout se propose par une PR dédiée.
- **Simulations** : reproduction à l'identique de `theory_grid.csv` et `sample_sizes.csv` (indépendants de FTMO) ;
  pour le reste, des données synthétiques de référence explicitement identifiées (`SIMULATED`). Aucun téléchargement
  ni nouvel import FTMO.
- **Développement** : commence après la fusion de la PR #23 (fusionnée le 2026-12-07). Sont validés : seuils
  préenregistrés, familles d'expériences fermées, corrections statistiques, walk-forward avec purge et embargo, règles
  d'arrêt anticipé, stratégie aléatoire de référence.
- **Tous les essais sont conservés**, échecs et abandons compris.
- **Une conclusion historique, même favorable, ne remplace jamais la qualification prospective sur XM**
  (`evidence_basis`, complément 1).
- **Contrôle d'intégrité de la visibilité** (`_UNMARKED`) : à optimiser quand les volumes augmenteront, **sans
  diminuer ses garanties**.
- Migrations et tests PostgreSQL coordonnés avec Principal. Aucune fusion automatique, aucun appel d'IA payant,
  aucune activation réelle.
