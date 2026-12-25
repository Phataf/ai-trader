# Caractéristiques et coûts d'un backtest sur historique `XM_DEMO` : conception

Version 1.1, 2026-12-22. Conception du 2026-12-21, codée pour le § 2 (`from_histo_report`) et pour le compte et le
symbole des coûts mesurés (§ 6). Les quatre valeurs du § 4 restent à mesurer.

## 1. En bref

- Le rapport de la lecture unique d'`EURUSD#` donnera les **caractéristiques du symbole**. Un convertisseur du
  laboratoire les lira sans fabriquer de `SymbolSpec`.
- Il manquera encore **quatre valeurs** : taux de marge, commission, plancher de spread, minute du passage des swaps.
- Tant qu'une seule manque, **aucun backtest `XM_DEMO` ne tourne** : `check_parameters_for_origin` le refuse. Ce texte
  ne relâche pas cette règle.
- Un calcul ou un relevé à l'œil **n'est pas une mesure du code**. Aucune voie du § 4 n'est admise par défaut : le
  propriétaire choisit.

## 2. Le convertisseur

Entrée : le rapport de lecture, son empreinte SHA-256, le manifeste de la même lecture, les quatre valeurs du § 4 et
les hypothèses d'exécution déclarées. Le manifeste est nécessaire : le rapport ne porte ni l'étiquette du compte ni la
source de prix, mais il cite le manifeste par son empreinte. Sortie : des `InstrumentParameters`, comme avec
`from_symbol_spec`.

| Cas | Règle |
| --- | --- |
| Provenance autre que `XM_DEMO` | Refus |
| Empreinte différente de celle citée | Refus |
| Source de prix différente de `<compte du rapport>-bid` (`xm-demo-a-bid`) | Refus |
| Champ obligatoire absent, `null` ou hors bornes ; `trade_tick_value` nul | Refus, avec le nom du champ. Jamais de valeur de remplacement |
| `swap_mode` autre que 1 (points) | Refus. Le mode 0 ne passe que par la voie à coûts déclarés (`backtest.md`, § 6) |
| Une des quatre valeurs du § 4 manque | Refus |

**Champs obligatoires** : le nom du symbole (clé `symbol` du rapport), `digits`, `point`, `trade_tick_size`,
`trade_tick_value`, `trade_contract_size`, `volume_min`, `volume_max`, `volume_step`, `trade_stops_level`, `swap_mode`,
`swap_long`, `swap_short`, `swap_rollover3days`, heure UTC du relevé, provenance.

La référence de chaque valeur cite le symbole, le compte (`xm-demo-a`), l'heure du relevé et l'empreinte du rapport.
**Le nom du serveur n'y figure plus** : `from_symbol_spec` l'écrit aujourd'hui, il sera corrigé dans la même PR.

### Définition de `XM_SYMBOL_SPEC`

- **Aujourd'hui** : « lue dans une `SymbolSpec` `XM_DEMO` ».
- **Proposée** : « caractéristique du symbole rendue par `symbol_info` sur un compte de démo XM, lue par le code, et
  conservée soit dans une `SymbolSpec` `XM_DEMO`, soit dans un rapport de lecture `XM_DEMO` cité par son empreinte ».

Ce qui n'entre **pas** dans cette définition : une valeur calculée, relevée à l'œil, recopiée d'une page web, ou lue sur
un autre symbole ou un autre compte.

`XM_MEASURED_COSTS` garde son sens : un coût mesuré sur le compte de démo.

## 3. L'équivalence

Fichier `research/declarations/histo-xm.yaml`, écrit après la lecture, dans une petite PR à part. C'est le seul fichier qui
déclare cette équivalence ; celle du convertisseur n'en porte pas :

- `xm-demo-a-bid:EURUSD#` a pour sous-jacent `fx:EUR/USD` ;
- preuve `SYMBOL_SPEC`, avec `currency_base` et `currency_profit` lus dans le rapport, jamais déduits du nom ;
- un test vérifie qu'il concorde avec le nom déclaré pour le compte dans `config/demo/symbols.yaml`.

Conséquence voulue : la période déjà vue d'EURUSD (du 2025-01-01 au 2026-05-17) compte aussi comme vue pour `EURUSD#`.
Appliquer le fichier écrit dans la base : c'est une **autorisation distincte du propriétaire**.

**Condition avant toute exploration.** Aucun walk-forward ni aucune exploration sur les barres XM avant que ces deux
points soient vrais :

1. la comparaison des périodes vues par sous-jacent déclaré (`lot2/expositions-sous-jacent-v2`) est sur `main`. Sans
   elle, le walk-forward compare le nom exact et ne reconnaît pas, pour `EURUSD#`, la période déjà vue sur EURUSD ;
2. l'équivalence ci-dessus est déclarée **et appliquée** dans la base.

## 4. Les quatre valeurs manquantes

« Mesure » veut dire ici : lue par le code sur le compte de démo, avec l'heure et une trace vérifiable.

### 4.1 Taux de marge

| Voie | Ce qu'elle prouve | Ce qu'elle ne prouve pas | Mesure ? |
| --- | --- | --- | --- |
| A. `order_calc_margin` lu par le connecteur (calcul du terminal, aucun ordre) | La marge que le terminal annonce pour un lot, ce jour-là, à ce prix | La marge d'une autre date ou d'un autre palier de volume | **Oui** |
| B. Calcul à partir du levier du compte et de `trade_calc_mode` | Un taux théorique, si le courtier applique ce levier à ce symbole | Que le courtier l'applique vraiment | **Non, un calcul** |
| C. Levier affiché, lu à l'œil | Ce que l'écran affichait | Le taux propre au symbole | **Non** |

La voie A demande une nouvelle lecture du terminal : cette fonction n'est pas dans la liste de la lecture HISTO-XM.

### 4.2 Commission

| Voie | Ce qu'elle prouve | Ce qu'elle ne prouve pas | Mesure ? |
| --- | --- | --- | --- |
| A. Transactions des premiers ordres en démo (`DealRecord.commission`, à l'ouverture et à la fermeture) | Ce que le compte de démo a vraiment débité, pour ces volumes | La commission passée, ou celle d'un compte réel | **Oui** |
| B. Relevé à l'œil de la fiche du symbole ou des conditions du compte | Ce que le courtier annonce | Ce qu'il débite | **Non** |

`symbol_info` ne donne pas la commission. Un champ absent ne veut **pas** dire « commission nulle ».

### 4.3 Plancher de spread

Le moteur applique le spread de chaque barre, jamais moins que ce plancher. Un plancher trop bas rend le résultat trop
favorable.

| Voie | Ce qu'elle prouve | Ce qu'elle ne prouve pas | Mesure ? |
| --- | --- | --- | --- |
| A. Série de ticks (achat et vente) sur plusieurs jours de trading | La distribution du spread sur la période collectée, heure par heure | Le spread de 2022 à 2024 | **Oui**, pour la période collectée |
| B. Colonne `spread` des barres lues | Une valeur enregistrée par le serveur pour chaque barre | À quel instant de la barre elle correspond, et si elle est typique ou minimale | **Non** |
| C. Un relevé instantané (`symbol_info`, écran) | Un seul instant | Tout le reste | **Non** |

À fixer **avant** de voir les données si la voie A est choisie : durée en jours de trading, statistique retenue, heures
exclues. Je propose la médiane des heures de cotation normales, à confirmer dans la fiche de collecte.

La fiche HISTO-XM cite une règle « H-SPREAD » pour la colonne des barres. Je ne l'ai trouvée définie nulle part dans le
dépôt. Texte proposé : « la colonne `spread` d'une barre XM n'est pas une mesure de coût ; elle sert au moteur comme
spread de la barre, et ne fonde ni un plancher ni une statistique de coût ».

### 4.4 Minute du passage des swaps

| Voie | Ce qu'elle prouve | Ce qu'elle ne prouve pas | Mesure ? |
| --- | --- | --- | --- |
| A. Position de démo gardée une nuit, swap relevé avant et après | L'instant du débit, à la précision des relevés | L'autre saison (heure d'été ou d'hiver) | **Oui**, pour cette saison |
| B. Horloge du serveur lue par le gardien (`TimeTradeServer()` et `TimeGMT()`) | Le début de la journée du serveur | Que le swap est bien débité à cet instant | **Oui pour l'horloge**, hypothèse pour le swap |
| C. Base horaire prouvée sur les barres importées (New York + 7 h) | L'heure portée par les barres, sur toute la période | L'instant du débit | **Non, une déduction** |

**Aucune voie ne suffit seule** : le moteur prend une minute fixe. Avec un jour du serveur mesuré, il refuse toute
fenêtre qui contient un changement d'heure, donc toute fenêtre de deux ans. La version `1.4.0` du moteur, conçue mais
pas codée, lève ce refus.

## 5. Question à poser au propriétaire

> Pour lancer un backtest sur les barres XM, il manque quatre coûts. Comment les obtenir ?
>
> 1. **Les mesurer (recommandé).** Une collecte bornée sur le compte A, sans ordre, pour la marge et le spread. Puis les
>    premiers ordres de démo pour la commission et le swap. Chaque étape garde sa propre autorisation. Le premier
>    backtest XM attend ces mesures.
> 2. **Accepter des valeurs calculées ou relevées à l'œil, pour explorer seulement.** Elles porteraient une étiquette à
>    part, jamais « mesuré », et la porte 2 refuserait ces résultats. Le premier backtest XM viendrait plus tôt, mais ne
>    pourrait rien admettre. La règle actuelle l'interdit : il faudrait la changer.

Je recommande la première réponse : elle ne change aucune règle, et la collecte sert aussi à d'autres contrôles.

## 6. Limites, quelle que soit la réponse

- Swaps, valeur du tick, marge et commission relevés fin 2026 seraient appliqués à des barres de 2022 à 2024. Le
  résultat devra le dire.
- Glissement et liquidité restent des hypothèses déclarées tant qu'aucune campagne d'ordres ne les mesure : le résultat
  reste exploratoire (`UNVERIFIED`).
- Les coûts mesurés ne portent aujourd'hui ni compte ni symbole (`MeasuredXmCosts`). Ils devront porter les deux, et le
  backtest refuser tout écart. Des coûts mesurés sur A ne valent jamais pour B ou C.

## 7. Contenu prévu de la PR

1. Tests en échec d'abord : chaque refus du § 2, coûts d'un autre compte ou d'un autre symbole, nom du serveur absent
   des références.
2. Le convertisseur, le compte et le symbole dans les coûts mesurés, la référence corrigée de `from_symbol_spec`.
3. `docs/lab/backtest.md` : nouvelle définition de `XM_SYMBOL_SPEC` et règle sur la colonne `spread`.

Hors de cette PR : la version `1.4.0` du moteur, la collecte, et tout changement des seuils de la porte 2.
