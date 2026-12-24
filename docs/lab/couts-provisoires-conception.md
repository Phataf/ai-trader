# Explorer avec des coûts provisoires : conception

Version 1, 2026-12-22. **Remplacée le même jour** par la décision du propriétaire d'explorer des barres `XM_DEMO` à coûts
déclarés : la règle en vigueur est dans `backtest.md`, § 6. Ce texte reste comme trace de la première étude.

## 1. En bref

- Cette voie sert à **explorer**, sur des barres générées `SIMULATED`, avec des coûts proches de ce qu'on croit savoir
  d'EURUSD. Ses résultats sont `SIMULATED`.
- Chaque coût porte sa source et la mention **« déclaré, non mesuré »**.
- Elle ne qualifie rien : aucune admission, aucune confirmation, aucune porte statistique.
- Elle ne lit **aucune barre XM**. Un backtest `XM_DEMO` attend toujours ses quatre mesures
  (`couts-xm-demo-conception.md`, § 4), et `check_parameters_for_origin` ne change pas.

## 2. Ce que porte chaque coût

| Coût | Source aujourd'hui | Statut | Règle de cette voie |
| --- | --- | --- | --- |
| Marge | Relevée à l'œil par le propriétaire | Déclaré, non mesuré | Le taux s'écrit avec la date et la nature du relevé. Il dit ce que la marge permet, jamais ce que le risque autorise |
| Swap, achat et vente | **Aucune : inconnu** | Inconnu | Jamais zéro, jamais un crédit (voir § 3) |
| Minute du passage des swaps | Aucune mesure | Déclaré, non mesuré | 17 h à New York, l'hypothèse des jeux simulés |
| Commission | Aucune mesure | Déclaré, non mesuré | Une commission inconnue ne s'écrit pas « nulle » : valeur prudente, avec sa raison |
| Plancher de spread | Aucune mesure ; le spread vient du jeu généré | Déclaré, non mesuré | Le résultat donne aussi le gain avec des spreads multipliés par 1,5 |
| Glissement | Aucune mesure | Déclaré, non mesuré | Au moins un point, toujours défavorable |

Aucune valeur n'est écrite dans cette page. Chacune sera proposée avec sa phrase de source, avant d'entrer dans le
dépôt.

## 3. Le swap inconnu

Le moteur exige un nombre. Mettre zéro dirait « pas de swap », ce que personne n'a constaté. La voie applique donc :

1. un **débit** strictement négatif, à l'achat comme à la vente ; un zéro ou un crédit est refusé ;
2. la mention « swap inconnu : débit de prudence, pas une observation » ;
3. dans le résultat, le nombre de nuits × lots, donc l'effet d'un point de swap de plus. Le lecteur voit ainsi si la
   conclusion dépend d'une valeur que personne ne connaît.

## 4. Ce qui sépare cette voie de la qualification

- **Provenance** : `SIMULATED` seulement. Un jeu `XM_DEMO`, `XM_REAL` ou `EXTERNAL_HISTORICAL` est refusé avant toute
  lecture de barre.
- **En tête de chaque rapport** : la provenance, « exploratoire, non admissible », « coûts déclarés, non mesurés » et
  « ne prouve aucune rentabilité réelle ».
- **Porte 2** : ses 150 trades, ses 520 jours et ses fenêtres ne changent pas ; elle ne reçoit aucun de ces résultats.
- **Risque** : la taille vient du budget de risque et du plafond de marge du mandat. Le nombre de positions que la marge
  permet n'apparaît nulle part comme un nombre autorisé.

## 5. Tests exigés, en échec d'abord

1. Une provenance autre que `SIMULATED` est refusée, sans aucune barre lue.
2. Un coût sans source, ou sans la mention « déclaré, non mesuré », est refusé.
3. Un swap nul ou positif est refusé, à l'achat comme à la vente.
4. Un glissement nul, ou une commission nulle sans raison écrite, est refusé.
5. Le rapport porte ses quatre mentions, les nuits × lots et le gain aux spreads × 1,5.
6. La porte 2 refuse un tel résultat.

## 6. Limites

- Les barres sont inventées : la voie éprouve le circuit et la sensibilité aux coûts. Elle ne dit rien du marché.
- Si le propriétaire veut un jour explorer sur des barres **XM** avec des coûts déclarés, c'est un autre choix : il
  change une règle actuelle. C'est la réponse 2 de la question du § 5 de `couts-xm-demo-conception.md`.
