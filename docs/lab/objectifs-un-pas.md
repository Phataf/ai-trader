# Objectif touché ou dépassé d'un pas : ce que la nouvelle règle change (2026-12-20)

**Données `SIMULATED` seulement.** Une règle du moteur est mesurée, jamais une stratégie ni un marché.

## La règle

Jusqu'au moteur `1.1.0`, un objectif touché est exécuté. Depuis `1.3.0`, le cours doit le dépasser d'au moins un pas de
cotation, au prix acheteur pour un achat, au prix vendeur pour une vente. Sinon la position reste ouverte, exposée à son
stop. Détail et date d'application : `docs/lab/backtest.md`, § 4.

## Les deux règles côte à côte

Grille committée avant l'exécution (`e3e3eb9`, `research/target_rule/grid.json`) : 20 séries de 8 000 barres M15, sans
tendance, paramètres par défaut, scénario `REALISTIC` sans glissement. Les mêmes barres servent aux deux règles. Écart
de R moyen par trade : nouvelle règle moins ancienne, apparié par série, intervalle de Student à 95 %. Chaque essai est
dans `research/target_rule/results.json`.

| Stratégie | Décision | Pas | Objectifs atteints, avant → après | R moyen, avant → après | Écart de R moyen |
| --- | --- | --- | --- | --- | --- |
| `trend-breakout` | M15 | 0,00001 | 1 948 → 1 938 | −0,110 → −0,112 | −0,003 (−0,006 à +0,001) |
| `trend-breakout` | M15 | 0,0001 | 1 901 → 1 802 | −0,126 → −0,153 | **−0,026** (−0,034 à −0,019) |
| `trend-breakout` | H1 | 0,00001 | 450 → 449 | −0,045 → −0,047 | −0,002 (−0,006 à +0,002) |
| `trend-breakout` | H1 | 0,0001 | 445 → 434 | −0,056 → −0,068 | −0,012 (−0,027 à +0,004) |
| `mean-reversion` | M15 | 0,00001 | 3 579 → 3 562 | −0,097 → −0,099 | −0,002 (−0,006 à +0,001) |
| `mean-reversion` | M15 | 0,0001 | 3 702 → 3 470 | −0,099 → −0,131 | **−0,031** (−0,041 à −0,022) |
| `mean-reversion` | H1 | 0,00001 | 940 → 940 | −0,072 → −0,072 | 0,000 (−0,001 à +0,001) |
| `mean-reversion` | H1 | 0,0001 | 945 → 916 | −0,075 → −0,088 | −0,012 (−0,021 à −0,003) |

Les R moyens sont négatifs partout, ce qui est attendu : sur une marche au hasard, il ne reste que les coûts.

## Ce que cela apprend

1. L'ancienne règle embellissait les résultats, et **d'autant plus que le pas est grand face aux barres**. Avec un pas
   fin, l'écart reste dans le bruit : chaque intervalle contient zéro.
2. Sur un instrument à gros pas, en M15, elle ajoutait environ 0,03 R par trade. C'est assez pour fausser le jugement
   d'un avantage faible.
3. L'écart n'est pas toujours négatif : une sortie retardée change aussi les trades suivants. Avec un pas fin, de 1 à
   13 séries sur 20 donnent exactement les mêmes trades sous les deux règles ; avec un gros pas, aucune.

## Limites

- Un pas est un minimum prudent, pas une mesure (`H-XM-TARGET-TICK`). Le pas et l'exécution réels de chaque symbole XM
  restent à mesurer.
- Le simulateur forme chaque barre avec cinq points seulement, donc avec des extrêmes un peu trop resserrés.
- La règle s'applique aux expériences enregistrées depuis le 2026-12-15, date antérieure à son arrivée sur `main`.
  Hypothèse : aucune expérience persistante n'a été enregistrée dans cet intervalle. Elle n'est pas vérifiée sur les
  bases persistantes, qui n'ont pas été lues ; la vérification consiste à chercher, dans le registre de chaque base,
  les expériences enregistrées depuis cette date. Une telle expérience se rejouerait avec la nouvelle règle.

## Conséquence pour le swap au jour du serveur

La règle de swap au jour du serveur n'est pas codée. Une fois `1.3.0` en vigueur, elle devra porter un numéro
**supérieur** : sous un numéro inférieur, les objectifs suivraient encore l'ancienne règle.
