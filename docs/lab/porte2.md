# Porte 2 du laboratoire : évaluation des critères d'entrée en démo

Module `traderia.lab.backtest.gate2`. Il évalue, sur un résultat de backtest, les critères préenregistrés de la porte
2 (`docs/REFERENCE.md`, § 16), sans test de significativité. Il n'admet rien : l'entrée en démo (`DEMO_ADMITTED`)
reste une décision du propriétaire, qui cite ses expériences. Depuis l'ADR 0036, amendement 1, cette décision est
refusée si aucune expérience citée ne satisfait la porte (§ 6).

## 1. Critères

| Code | Critère | Lecture |
| --- | --- | --- |
| `G1_NET_AFTER_COSTS` | gain net positif après coûts | scénario `REALISTIC`, somme des `net_pnl`, devise du compte |
| `G2_SPREAD_STRESS` | encore positif, spreads × 1,5 | scénario `SPREAD_STRESS`, jugé sur ses propres trades |
| `G3_SUBPERIODS` | positif sur au moins deux sous-périodes sur trois | gain net de chaque tiers de la région lue |
| `G4_MIN_TRADES` | au moins 150 trades | positions fermées (fermée en plusieurs fois : une seule) |
| `G5_DATA_SOURCE` | historique externe ou XM | provenance la plus faible du résultat |

Un gain net exactement nul n'est pas positif. Le R moyen est affiché, jamais jugé.

## 2. Règles

- **Sous-périodes** : `gate2_subperiods` découpe la région lue (fenêtre de l'exposition) en trois tiers contigus, au
  même nombre de jours de trading entiers, le reste allant au dernier. Elles sont fixées par la région seule, avant
  toute lecture des résultats. Une position compte dans le tiers de sa dernière fermeture. Moins de trois jours de
  trading, d'autres sous-périodes que ces trois tiers, ou un trade fermé hors de la région : refus (`Gate2Error`).
- **Multiplicateur** : lu dans le résultat (`cost_scenarios`), au moins 1,5 (`MIN_STRESS_SPREAD_MULTIPLIER`), et égal
  à celui de la simulation ; sinon refus.
- **Provenance (règle 8)** : la plus faible des `data_origins` du résultat. `assess_gate2` ne prend que le rapport et
  les sous-périodes : aucun appelant ne peut déclarer une provenance. Le texte du rapport la dit en première ligne.
  Un résultat `SIMULATED` est une preuve technique du circuit ; un résultat `EXTERNAL_HISTORICAL` n'est jamais une
  mesure XM.
- **Aucune admission** : `Gate2Report` constate ; aucune méthode ne change un statut.

## 3. Précondition de profondeur des données

Une précondition nouvelle et plus stricte, posée avant les critères : ce n'est pas un changement des critères
préenregistrés de REFERENCE § 16, et rien n'est relâché.

- **Région lue** : `gate2_region` prend le calendrier de trading du jeu importé (le même que celui des sous-périodes)
  et rend le bloc contigu qui va de son premier jour de trading jusqu'au 2025-01-01 (`GATE2_EXPOSED_FROM`), ou jusqu'à
  son dernier jour s'il finit avant. Les jours de la période déjà vue et ceux d'après ne s'y ajoutent jamais.
- **Profondeur** : au moins 520 jours de trading (`GATE2_MIN_DEPTH_TRADING_DAYS`, deux ans). En dessous, refus :
  « profondeur insuffisante pour la porte 2 : N jours de trading avant 2025-01-01, 520 au moins ». Un jeu trop court
  n'est jamais présenté comme complet.
- **Décompte** : `gate2_depth` compte les jours entiers du calendrier qui tombent du lundi au vendredi en UTC. Le
  marché ouvre le dimanche soir en UTC et ces heures appartiennent à la séance du lundi : les compter pour un jour
  donnerait 520 « jours » en vingt mois environ, pas deux ans. Mesure sur un jeu `SIMULATED` : 866 dates, dont 144
  dimanches de trois heures, donc 722 jours. Le seuil de 520, les bornes de la région et les tiers ne changent pas.
- **Source de la date** : la période déjà vue est déclarée pour EURUSD dans `research/declarations/cadrage-ftmo.yaml`
  (prix du 2025-01-01 au 2026-05-17, coûts jusqu'au 2026-05-25) ; un test relie la constante à cette déclaration.
  Elle ne change que par décision du propriétaire ; aucun paramètre ne la déplace.
- L'importeur ne juge pas cette profondeur : il ne connaît ni la période déjà vue ni l'embargo.

## 4. Limites

- Le rapport ne voit pas les barres. Le moteur prend le spread de chaque barre, jamais sous le plancher de
  l'instrument : un jeu sans spread mesuré (source au cours acheteur seul) ne prouve pas G2. Le texte le rappelle
  toujours.
- Tant que le jour du serveur XM n'est pas mesuré et que les défauts de données ne sont pas levés, aucune conclusion
  de marché ne se tire d'un rapport.
- Aucun chemin sur données réelles n'appelle encore `gate2_region` : le parcours de bout en bout ne tourne que sur
  un jeu `SIMULATED` et un jeu fictif. Règle : tout verdict de la porte 2 sur des données `EXTERNAL_HISTORICAL` ou
  `XM_DEMO` passe par `gate2_region` ; le premier chemin sur données réelles portera un test qui l'impose.
- La profondeur nécessaire pour 150 trades n'est pas connue avant le premier jeu réel ; les fenêtres d'évaluation
  validées sont maintenues, sans accélération artificielle du nombre de trades.

## 5. Parcours de bout en bout (tests)

`tests/unit/test_lab_gate2_path.py`, sans base :

- chemin principal : jeu `SIMULATED` du catalogue, trend-breakout, scénarios réaliste et majoré, tiers lus dans les
  barres, évaluation et rapport ; G5 n'y est jamais tenu ;
- variante d'import : barres **fictives** passées par `import_mt5_csv` ; elle prouve le circuit d'import seulement.

Le branchement sur l'importeur commun des historiques externes viendra quand il sera publié.

## 6. Mesure gardée dans le résultat, puis rejugée (ADR 0036, amendement 1)

Tout backtest terminé écrit `metrics["gate2"]`, une seule fois, dans le résultat de son exécution (`gate2_measure`).

| Champ | Contenu |
| --- | --- |
| `criteria_version` | version de cette forme, `1.0.0` |
| `region` | début et fin, écrits comme dans l'exposition consignée |
| `trading_days` | jours de trading du lundi au vendredi (`gate2_depth`) |
| `n_trades` | positions fermées |
| `net_realistic`, `net_spread_stress`, `subperiod_net` | gains nets **exacts**, en texte décimal, sans exposant |
| `spread_multiplier` | multiplicateur du scénario `SPREAD_STRESS` |

- **Aucun verdict n'est écrit, aucun ne serait cru.** `registry.gate2_record.gate2_refusals` recalcule les critères, et
  recoupe ces valeurs avec les scénarios du même résultat et avec l'exposition de son exécution.
- **Arrondi** : un critère se juge sur la valeur exacte. L'arrondi du journal (huit décimales, demi vers le pair) ne
  sert qu'à la comparer au scénario.
- **Motif d'un refus** : « porte 2 non satisfaite », avec au plus G4, G5 ou la profondeur. G1 à G3 diraient le signe
  d'un gain. Un refus sans détail peut aussi venir d'une valeur absente ou mal formée.
- Une région sans trois jours de trading entiers ne gêne pas la recherche : le résultat s'enregistre, la clé dit qu'il
  n'y a pas de mesure, et ce résultat ne satisfera jamais la porte.
- Un résultat enregistré avant cette règle, ou un walk-forward, n'a pas la clé : il ne satisfait pas la porte.
- Un rejeu d'un résultat plus ancien diffère de l'original par cette clé.

`registry.admission` emploie ce jugement avant d'enregistrer une admission, puis à chaque lecture de son statut. La base
applique les mêmes règles à une écriture directe (`registre-schema-admission.md`).

## 7. Rapport exploratoire, en texte et en fichier

`exploratory.explore` présente les mêmes mesures sans verdict, y compris sous la profondeur de 520 jours.
`exploratory_file.write_exploratory_file` les écrit dans un fichier `<result_id>.json`, que l'API de simulation
lira pour l'écran du laboratoire.

- Format `1.0.0` : données `SIMULATED` seulement. Format `2.0.0` : barres `XM_DEMO` de la voie à coûts déclarés
  seulement (`backtest.md`, § 6). Toute autre provenance est refusée.
- La `2.0.0` ajoute les trois mentions de la voie, le nombre de trades de chaque scénario et l'empreinte des coûts. Sous
  30 trades dans un scénario ou dans un tiers de la région, tous les montants valent `null`, jamais une partie.
- Les textes de `explore` et de `assess_gate2` suivent la même limite sur toute barre XM, même à coûts mesurés : ni
  montant, ni R moyen, ni l'état de G1 à G3, qui dirait le signe d'un gain. Les champs du rapport gardent les valeurs.
- `admissibility` vaut toujours `NOT_ADMISSIBLE` ; aucun champ ne porte de décision.
- Montants en chaînes décimales ; `mean_r` est nul sans aucun trade, jamais zéro.
- Refusés, sans rien écrire : résultat interrompu, code modifié depuis son commit, période déjà vue, rapport déjà écrit,
  dossier absent ou situé dans un dépôt.
- Une coupure peut laisser un fichier `.part` : il n'est jamais lu ni remplacé.
