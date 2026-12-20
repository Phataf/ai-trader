# Porte 2 du laboratoire : évaluation des critères d'entrée en démo

Module `traderia.lab.backtest.gate2`. Il évalue, sur un résultat de backtest, les critères préenregistrés de la porte
2 (`docs/REFERENCE.md`, § 16), sans test de significativité. Il n'admet rien : l'entrée en démo (`DEMO_ADMITTED`)
reste une décision du propriétaire, qui cite ses expériences.

## 1. Critères

| Code | Critère | Lecture |
| --- | --- | --- |
| `G1_NET_AFTER_COSTS` | gain net positif après coûts | scénario `REALISTIC`, somme des `net_pnl`, devise du compte |
| `G2_SPREAD_STRESS` | encore positif avec des spreads multipliés par 1,5 | scénario `SPREAD_STRESS`, jugé sur ses propres trades |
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

## 3. Limites

- Le rapport ne voit pas les barres. Le moteur prend le spread de chaque barre, jamais sous le plancher de
  l'instrument : un jeu sans spread mesuré (source au cours acheteur seul) ne prouve pas G2. Le texte le rappelle
  toujours.
- Tant que le jour du serveur XM n'est pas mesuré et que les défauts de données ne sont pas levés, aucune conclusion
  de marché ne se tire d'un rapport.
- La profondeur nécessaire pour 150 trades n'est pas connue avant le premier jeu réel ; les fenêtres d'évaluation
  validées sont maintenues, sans accélération artificielle du nombre de trades.

## 4. Parcours de bout en bout (tests)

`tests/unit/test_lab_gate2_path.py`, sans base :

- chemin principal : jeu `SIMULATED` du catalogue, trend-breakout, scénarios réaliste et majoré, tiers lus dans les
  barres, évaluation et rapport ; G5 n'y est jamais tenu ;
- variante d'import : barres **fictives** passées par `import_mt5_csv` ; elle prouve le circuit d'import seulement.

Le branchement sur l'importeur commun des historiques externes viendra quand il sera publié.
