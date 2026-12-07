# Simulations du cadrage — paquet reproductible (révision 3)

Ce dossier reproduit tous les chiffres de l'étude quantitative du cadrage : statistiques par trade des dix
configurations testées, cycles hebdomadaires de 100 USD, modèles de cycle sur 52 semaines, sensibilité aux coûts,
régimes, Monte-Carlo paramétrique et tailles d'échantillon.

Les simulations multi-horizons (1 semaine à 3 mois, trajectoires continues, bootstrap par blocs, politiques de
bénéfices, économie sur un an) complètent ce paquet dans [`../sim_v3/`](../sim_v3/README.md), qui réutilise ces données
et ces paramètres sans les modifier. Les résultats de ce dossier restent valables tels quels.

**Provenance des données : historique externe.** Les prix viennent d'un export public d'un terminal MetaTrader 5
connecté à un serveur FTMO (courtier tiers). Aucun résultat de ce dossier ne provient de XM. Chaque fichier de
résultats porte la mention `EXTERNAL_HISTORICAL` ; les mesures sur XM (démo puis réel) seront produites par le
système lui-même et étiquetées `XM_DEMO` ou `XM_REAL`.

> **Source abandonnée (décision du propriétaire du 2026-12-07).** Les droits sur ces données ne sont pas établis : le
> dépôt d'origine (commit `c00b90394dbaf0e51bbe1a9097094075d5487b45`) n'a pas de licence et les conditions de FTMO
> (clauses 5.2, 9.1, 9.3, 9.4.3, 9.4.5) réservent les cotations à la simulation et en excluent la copie. Détail et
> contradictions relevées (fuseau horaire, origine des spreads, collecte) : `docs/lab/donnees.md` §5.
>
> - Ne pas télécharger ni importer ces fichiers : `fetch_data.py` ne télécharge plus, il vérifie seulement une copie
>   locale existante ; l'adresse reste dans `params.yaml` pour la traçabilité.
> - Les résultats de ce dossier et de `../sim_v3/` restent l'étude du cadrage, conservée telle quelle. Ils ne sont
>   **jamais une preuve de qualification** d'une stratégie, ni une donnée du laboratoire.
> - Les périodes et instruments de ce dossier (US500, EURUSD, XAUUSD, du 2025-01-02 au 2026-05-15) sont **déjà
>   exposés** : ils ne peuvent servir d'échantillon confirmatoire vierge pour une affirmation sur le marché, quel que
>   soit le courtier (registre du laboratoire, jalon 2.2).

### Résultats qui dépendent des données FTMO

**Non utilisables comme preuve de qualification ou de rentabilité**, ni par le laboratoire, ni par la porte
statistique, ni dans un rapport au propriétaire autrement que comme trace du cadrage :

| Fichier de `results/` | Dépendance |
| --- | --- |
| `trades_spread_x1.csv.gz`, `per_trade_stats.csv` | Trades simulés sur les barres M1 FTMO |
| `spread_sensitivity_per_trade.csv`, `spread_sensitivity_weekly.csv` | Mêmes trades, spreads majorés |
| `weekly_cycles.csv`, `cycles_52_weeks.csv`, `fixed_capital_months_quarters.csv` | Tirages de ces trades |
| `regimes_periods.csv` | Trades et volatilité journalière des barres FTMO |
| `losing_streaks.csv` | Séries de pertes de ces trades |
| `summary.json` | Synthèse des fichiers ci-dessus |
| `run_info.json` | Empreintes des fichiers FTMO (trace seulement) |

Deux fichiers ne dépendent que de `params.yaml` (aucune donnée de prix) : `theory_grid.csv` (grille théorique) et
`sample_sizes.csv` (tailles d'échantillon d'après les seuils statistiques). Ils restent des hypothèses de travail, pas
des mesures.

Déclarations correspondantes dans le registre du laboratoire : `research/declarations/cadrage-ftmo.yaml`.

## Reproduire

```bash
python -m venv .venv && . .venv/bin/activate      # Windows : .venv\Scripts\activate
pip install "numpy>=2" "pandas>=2.2" pyyaml
python fetch_data.py --data-dir data              # vérifie une copie locale existante ; ne télécharge plus
python run_all.py --data-dir data                 # ~75 s ; écrit results/
```

`run_all.py` refuse de tourner si une empreinte de données diffère de `CHECKSUMS.sha256` : les résultats ne seraient
plus comparables. Toutes les graines aléatoires sont fixées dans `params.yaml` ; deux exécutions donnent les mêmes
fichiers. `results/run_info.json` enregistre les versions, les empreintes des données et celle de `params.yaml`.

## Contenu

| Fichier | Rôle |
| --- | --- |
| `params.yaml` | Tous les paramètres : coûts, compte, mandats, politiques, graines, stratégies, seuils statistiques |
| `CHECKSUMS.sha256` | Empreintes des cinq fichiers de données |
| `fetch_data.py` | Vérification d'une copie locale (téléchargement retiré : source abandonnée) |
| `simlib/engine.py` | Exécution simulée sur barres M1 avec spreads horaires et glissement |
| `simlib/strategies.py` | Les trois familles de règles (cassure d'ouverture, momentum, retour à la moyenne) et le témoin |
| `simlib/weekly.py` | Cycles hebdomadaires vectorisés, deux méthodes de tirage |
| `simlib/cycles.py` | Capital fixe, capitalisation et sécurisation sur 52 semaines |
| `simlib/theory.py` | Monte-Carlo paramétrique (avantage, fréquence, risque) |
| `simlib/stats.py` | Tests unilatéraux, Holm, Sharpe dégonflé, Kelly, tailles d'échantillon |
| `run_all.py` | Orchestration ; écrit tous les résultats |

| Résultat | Contenu |
| --- | --- |
| `per_trade_stats.csv` | Dix configurations : trades par semaine, gain brut et net en R, t, p unilatéral, p de Holm, Kelly |
| `spread_sensitivity_per_trade.csv` | Gain net par trade avec des spreads multipliés par 0,5, 1, 1,5 et 2 |
| `weekly_cycles.csv` | Dix configurations x sept niveaux de risque x trois politiques x deux méthodes |
| `spread_sensitivity_weekly.csv` | Probabilités hebdomadaires de la configuration de référence selon les spreads |
| `cycles_52_weeks.csv` | Modèles de cycle sur un an |
| `fixed_capital_months_quarters.csv` | Résultats sur 4 et 13 semaines à capital fixe |
| `theory_grid.csv` | Monte-Carlo paramétrique |
| `sample_sizes.csv` | Nombre de trades nécessaires selon l'avantage, la dispersion, le seuil et la puissance |
| `regimes_periods.csv` | Gain par régime de volatilité et par sous-période |
| `losing_streaks.csv` | Plus longues séries de pertes |
| `summary.json` | Chiffres clés des mandats et Sharpe dégonflé |
| `trades_spread_x1.csv.gz` | Tous les trades simulés, coûts de base |

## Hypothèses des simulations

1. **Prix moyens M1.** Chaque côté paie la moitié du spread ; le spread suit le profil horaire UTC du jeu de données,
   borné entre 0,8 et 3 fois sa médiane ; glissement fixe par côté sur les entrées au marché et les stops.
2. **Ordre intra-minute inconnu.** Si le stop et l'objectif sont touchés dans la même minute, le stop est retenu.
3. **Horodatage.** Les fichiers M1 annoncent l'UTC mais sont en heure du serveur (New York + 7 h) ; corrigé.
4. **Taille.** Risque f du capital courant du cycle, plafonné pour que la marge reste sous 50 % de ce capital
   (règle du Risk Engine), arrondi vers le bas au pas de volume ; pas de trade sous la taille minimale.
   Levier 1:1000 sur devises et or, 1:100 supposé sur l'indice ; tailles minimales du compte Micro.
5. **Solde négatif impossible** (protection de XM) ; ruine à 10 USD ou moins.
6. **Tirage des semaines, méthode « trades ».** Nombre de trades tiré dans la distribution historique des trades par
   semaine, puis trades tirés avec remise parmi tous ceux de la configuration. Cette méthode suppose les trades
   indépendants ; elle ignore les grappes de pertes et les régimes.
7. **Contrôle, méthode « semaines ».** Les 72 semaines historiques rejouées telles quelles. L'écart entre les deux
   méthodes mesure l'effet de l'hypothèse d'indépendance ; il reste de l'ordre de l'erreur d'échantillonnage
   de 72 semaines (environ 5 points sur une probabilité de 20 %).
8. **Précision.** 20 000 semaines par cas : erreur type d'une probabilité au plus 0,36 point ; les probabilités sont
   arrondies au point. Cycles : 4 000 trajectoires de 52 semaines ; erreur type d'une médiane de l'ordre de 2 %.
9. **Règles fixées d'avance.** Aucune optimisation des paramètres : chaque configuration est testée une fois.

## Seuils statistiques et justification

| Décision | Règle | Justification |
| --- | --- | --- |
| Entrée d'une stratégie en démo | Pas de test de significativité. Critères préenregistrés : gain net positif après coûts, encore positif avec des spreads x1,5, positif sur au moins deux sous-périodes sur trois, au moins 150 trades | La démo ne coûte rien et c'est elle qui fournit les données prospectives. Exiger la significativité sur l'historique éliminerait tout : pour détecter +0,1 R avec une dispersion de 2,8 R, il faudrait 4 848 trades |
| Remplacement d'une approche par une autre, en démo | Test unilatéral (apparié quand les approches font face aux mêmes situations), seuil de 10 %, au moins 150 trades chacune ; sans différence, la plus simple l'emporte | Décision réversible et sans argent réel : un seuil plus souple raccourcit la mesure |
| Porte statistique du mandat offensif réel | Test unilatéral du gain net moyen > 0 au seuil de 5 %, sur données prospectives XM uniquement, correction de Holm sur les candidats évalués ensemble, au moins 150 trades ; regards intermédiaires selon Haybittle-Peto (p < 0,001 avant la taille prévue) | La décision multiplie le risque par trade : une fausse découverte coûte de l'argent réel. 5 % unilatéral est le seuil d'usage ; Haybittle-Peto permet de regarder chaque semaine sans gonfler l'erreur |
| Arrêt pour futilité | Après 100 trades, borne haute de l'intervalle unilatéral à 90 % sous zéro | Évite de poursuivre une stratégie clairement perdante |
| Exploration en laboratoire | Taux de fausses découvertes de Benjamini-Hochberg à 10 % pour trier les hypothèses ; Sharpe dégonflé pour retenir la meilleure de N essais | Le laboratoire teste beaucoup : sans correction, il trouverait des avantages par hasard |

**Taille d'échantillon.** n = ((z(1-α) + z(puissance)) × σ / δ)², test unilatéral, puissance 80 % ;
σ = dispersion du gain par trade, δ = avantage minimal recherché. Exemples (`sample_sizes.csv`) au seuil de 5 % :
+0,2 R avec σ = 1,2 R demande 223 trades ; avec σ = 2,8 R, 1 212 trades. Le plancher de 150 trades garantit au moins
une trentaine de trades gagnants pour une stratégie convexe à 19 % de réussite : en dessous, la moyenne dépend de
quelques gros gains et l'approximation normale ne tient plus.

**Tests multiples dans cette étude.** Dix configurations testées. La meilleure (cassure d'ouverture sur l'or) a un
p unilatéral de 0,24 avant correction ; après correction de Holm, toutes les configurations sont à 1. Son ratio de
Sharpe dégonflé donne une probabilité de 8 % que son avantage dépasse ce qu'on attendrait du meilleur de dix essais
sans avantage (seuil d'usage : 95 %).

**Statut d'une stratégie non validée.** Ses probabilités sont inconnues. Le système n'affiche ni l'estimation
historique comme acquise, ni le témoin au hasard comme équivalent : il affiche l'estimation historique, marquée
« non validée », à côté de la référence du témoin mesurée dans les mêmes conditions.
