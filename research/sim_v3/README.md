# sim_v3 — Simulations multi-horizons, sans échéance imposée au trading

Ce dossier complète `../sim_v2` sans en modifier les résultats. Il répond à une question : allonger l'horizon
d'évaluation (1 semaine, 2 semaines, 1, 2 ou 3 mois) donne-t-il de meilleures distributions de rendement sans les
niveaux de risque extrêmes étudiés pour des cycles d'une semaine ?

**Provenance.** Toutes les données sont un historique externe (`EXTERNAL_HISTORICAL`) : barres M1 exportées d'un terminal
MT5 connecté à un courtier tiers, du 2 janvier 2025 au 15 mai 2026, mêmes fichiers et mêmes empreintes SHA-256 que
sim_v2. Aucun résultat ne provient de XM. Aucune stratégie n'est validée : les chiffres décrivent ce passé, pas l'avenir.

> **Source abandonnée (décision du propriétaire du 2026-12-07)** : droits non établis sur ces données FTMO ; voir
> l'avertissement de `../sim_v2/README.md` et `docs/lab/donnees.md` §5. Ces résultats ne sont jamais une preuve de
> qualification, et leurs périodes et instruments sont déjà exposés pour le laboratoire.
>
> **Tous les résultats de `results/` dépendent des données FTMO**, directement ou par les trades de sim_v2 :
> `trend_trades.csv.gz`, `per_trade_stats_v3.csv`, `horizons.csv`, `dependence_sensitivity.csv`,
> `profit_policies.csv`, `year_cycles.csv`, `breakeven_capital.csv` (tiré de `horizons.csv`), `SUMMARY.md` et
> `run_info.json` (trace). Ils sont **non utilisables comme preuve de qualification ou de rentabilité**. Déclarations
> du registre : `research/declarations/cadrage-ftmo.yaml`.

## Reproduire

```bash
pip install "numpy>=2" "pandas>=2.2" pyyaml
python ../sim_v2/fetch_data.py --data-dir ../sim_v2/data   # vérifie une copie locale ; aucun téléchargement
python run_all.py --data-dir ../sim_v2/data                 # environ 35 s ; écrit results/
python report.py                                            # results/SUMMARY.md, tableaux lisibles
```

Graines fixes dans `params.yaml` : deux exécutions donnent des fichiers identiques. `run_all.py` refuse de tourner si
une empreinte de données diffère.

## Méthode

- **Stratégies.** Les cinq configurations intrajournalières pertinentes de sim_v2, règles et coûts inchangés : XAU-ORB
  (meilleure, non validée), son témoin XAU-ORB-RND, SPX-ORB, XAU-REV, EUR-MOM. Plus un suivi de tendance quotidien
  (canal de Donchian 20/10, stop 2 ATR, positions tenues plusieurs jours ou semaines, swaps compris) sur l'or, l'EUR/USD
  et le S&P 500, avec ses témoins à direction aléatoire, et une variante XAU-TREND-W qui ferme tout le vendredi pour
  mesurer l'effet d'une échéance hebdomadaire. Holm est recalculé sur les 17 configurations testées depuis sim_v2.
- **Trajectoires.** Jour de trading par jour de trading, de 100 USD de départ, capital composé, sans dépôt ni retrait ni
  remise à niveau, sans clôture forcée en fin de période : la valeur de fin inclut les positions ouvertes, valorisées à
  la clôture. Mêmes règles de compte que sim_v2 : risque f par trade, marge plafonnée à 50 % du capital, pas et taille
  minimale du compte Micro, plus aucune entrée sous 10 USD.
- **Dépendance temporelle.** Méthode principale : bootstrap stationnaire par blocs de jours consécutifs (Politis et
  Romano, 1994), longueur moyenne 10 jours, 10 000 trajectoires, mêmes tirages pour toutes les stratégies. Contrôles :
  trajectoires historiques continues (une fenêtre par jour de départ, très chevauchantes : environ 5,6 périodes
  indépendantes de 3 mois seulement) et blocs de 1 jour (jours indépendants, l'hypothèse naïve), 5 et 21 jours.
- **Stratégies tenues plusieurs jours.** Représentées par la variation quotidienne de valorisation de la position
  ouverte (coûts et swaps compris), pour qu'une trajectoire puisse commencer pendant une position, comme un agent qui
  gère en continu. La taille est recalculée chaque jour sur le capital : approximation d'une gestion par risque constant.
- **Mesures.** Probabilité d'atteindre +25, +50, +100, +200 et +300 % au moins une fois pendant la période, et d'en finir
  au-dessus ; délai médian pour y parvenir (parmi les trajectoires qui y parviennent) ; fin en perte ; fin sous −50 % ;
  perte quasi totale (10 % du départ ou moins) ; rendement moyen et médian ; repli maximal ; couverture des frais du
  projet (95 et 215 USD par mois).
- **Gestion des bénéfices.** Après +100 % : poursuite proportionnelle, dimensionnement plafonné au capital de référence,
  sécurisation de la moitié du gain, arrêt des entrées, ou risque divisé par deux.
- **Un an.** 4 000 trajectoires de 252 jours : capital continu (avec ou sans plafond de dimensionnement), ou cycles
  financiers hebdomadaires, mensuels ou trimestriels à capital fixe, où vous retirez le gain et rechargez la perte à
  chaque fin de cycle (décisions du propriétaire, jamais automatiques). Apports, retraits, résultat net, frais du projet.

## Principaux résultats

Tableaux complets : `results/SUMMARY.md`. Chiffres du bootstrap par blocs de 10 jours, sauf mention.

1. **Un horizon plus long atteint +100 % avec bien moins de risque, si l'avantage existe.** XAU-ORB finit au-dessus de
   +100 % dans 10,9 % des semaines à 33 % de risque par trade, contre 19,0 % des périodes de 3 mois à 5 % ; la fin sous
   −50 % tombe de 54,9 % à 30,2 %. Le témoin au hasard, lui, se dégrade avec l'horizon : 4,9 % au-dessus de +100 % et
   82,3 % de fins en perte sur 3 mois à 5 %.
2. **La médiane reste une perte au-delà de 2 % de risque.** Sur 3 mois : rendement médian +1,7 % à 2 %, −18 % à 5 %,
   −68 % à 10 % ; le rendement moyen (+14, +40, +81 %) repose sur quelques trajectoires très favorables.
3. **Le risque élevé détruit les horizons longs.** À 20 % par trade, la fin au-dessus de +100 % tombe de 12,5 % sur 1 mois à
   5,9 % sur 3 mois, et la perte quasi totale monte à 83 %.
4. **Atteindre n'est pas finir.** Sur 3 mois à 5 % : +100 % atteint dans 35,2 % des trajectoires, conservé en fin dans
   19,0 % ; délai médian 25 jours de trading.
5. **Protéger les gains change la distribution.** À 10 % sur 3 mois, arrêter les entrées après +100 % porte la fin
   au-dessus de +100 % de 17,1 à 43,2 % et la fin en perte de 72,1 à 54,2 % ; plafonner le dimensionnement au capital de
   référence donne 29,8 % et 59,5 %. Le témoin en profite aussi : l'effet est surtout mécanique.
6. **La dépendance temporelle change peu les probabilités de cette stratégie** (blocs de 1 à 21 jours : 18,0 à 19,7 % de
   fins au-dessus de +100 % sur 3 mois à 5 %), mais les moyennes à risque élevé dépendent de quelques trajectoires
   extrêmes et ne sont pas stables.
7. **Le suivi de tendance tenu plusieurs semaines** gagne +0,84 R net par trade sur l'or, mais sur 9 trades seulement
   (p = 0,17, Holm 1) ; fermer chaque vendredi le ramène à +0,09 R. Les swaps coûtent 0,28 R par trade tenu 25 jours en
   moyenne. Négatif sur l'EUR/USD ; sur le S&P 500, la taille minimale de 0,1 unité impose 12 à 42 USD de risque par trade
   (18 USD en médiane) : avec 100 USD, aucun trade n'est possible sous ces niveaux.
8. **L'horizon ne règle pas l'économie du projet.** Sur un an, le résultat de trading médian de XAU-ORB est de +17 USD à
   2 % de risque en capital continu (+37 USD avec dimensionnement plafonné) ; il ne couvre le budget Lancement
   (1 140 USD par an) dans aucun cas médian. Couvrir 95 USD par mois avec le rendement moyen à 2 % demanderait environ
   2 200 USD de capital, et le rendement médian mensuel, négatif, ne les couvre jamais.

## Limites

Une seule source de prix, qui n'est pas XM ; 17 mois de données, dont une forte tendance haussière de l'or ; très peu de
trades de tendance ; trajectoires historiques très chevauchantes ; swaps du courtier tiers, triplés le mercredi par
hypothèse ; dimensionnement quotidien des positions longues approché. Les mesures XM prospectives remplaceront ces
estimations ; seules elles peuvent qualifier une stratégie (porte statistique, ADR 0009).

## Fichiers

| Fichier | Contenu |
| --- | --- |
| `params.yaml` | Horizons, objectifs, risques, bootstrap, politiques, frais, règles du suivi de tendance |
| `simlib3/trend.py` | Suivi de tendance quotidien, stops vérifiés en M1, swaps, variantes témoin et vendredi |
| `simlib3/paths.py` | Moteur de trajectoires, bootstrap stationnaire, fenêtres historiques, mesures, cycles d'un an |
| `run_all.py` | Toutes les simulations ; `report.py` : tableaux de `results/SUMMARY.md` |
| `results/horizons.csv` | Stratégie × horizon × risque × méthode : toutes les mesures |
| `results/dependence_sensitivity.csv` | Effet de la longueur des blocs |
| `results/profit_policies.csv` | Politiques de gestion des bénéfices |
| `results/year_cycles.csv` | Un an : cycles, apports, retraits, résultat net, frais |
| `results/per_trade_stats_v3.csv`, `results/trend_trades.csv.gz` | Suivi de tendance, Holm sur 17 essais |
| `results/breakeven_capital.csv` | Capital couvrant les frais du projet |
