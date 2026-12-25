# Moteur de backtest du laboratoire (jalon 2.3)

Paquet `traderia.lab.backtest`. Moteur événementiel sur les barres du catalogue du laboratoire (Parquet lu par
DuckDB) ou générées, sans MT5 ni modèle d'IA. Plan validé par le propriétaire le 2026-12-07 :
`docs/lab/jalon-2.3-plan.md`.

Un backtest mesure le passé avec une **exécution simulée**. Il n'est jamais une mesure XM de l'exécution, jamais une
qualification prospective, et ses indicateurs restent descriptifs jusqu'à la validation statistique du jalon 2.4.

## 1. Organisation

| Module | Rôle |
| --- | --- |
| `feed` | séries de barres, agrégation vers des unités plus longues, vue arrêtée à l'instant (`MarketView`), lecture bornée du catalogue, trous de données |
| `strategy` | interface `BacktestStrategy` : lit la vue et le livre (`BookView`), rend des `TradeIntent` et `ManagementIntent` |
| `instruments` | paramètres d'instrument et de coûts **propres au laboratoire**, valeur par valeur sourcées |
| `costs` | scénarios brut, réaliste et majorés |
| `engine` | exécution simulée : ordres, stops serveur, tailles, marge, swaps, exécutions partielles, fin des données |
| `records`, `metrics` | trades, sort des intentions, indicateurs en R et en monnaie, journal Parquet, empreinte des trades |
| `runner` | expérience préenregistrée de bout en bout, liée au registre du jalon 2.2 |
| `witnesses` | stratégies témoins (cassure, aléatoire) : outils de vérification, jamais des stratégies de la bibliothèque |

Importations : ni `traderia.mt5`, ni `traderia.vault`, ni `traderia.control`, ni `traderia.models_gateway`
(contrats `import-linter`). Toute modélisation du risque, du dimensionnement ou de la conformité est propre au
laboratoire et n'est jamais présentée comme une décision du Risk Engine ou du Compliance Engine.

## 2. Déroulement

Pour chaque instant de clôture `c` de l'unité d'exécution, tous symboles confondus :

1. pour chaque symbole dont une barre `[o, c)` se clôt à `c` :
   - les ordres au marché et les fermetures décidés avant `o` s'exécutent à l'ouverture `o` ; sans barre avant
     l'échéance de l'intention, l'intention expire (données manquantes) ;
   - les ordres en attente actifs sont confrontés au plus haut et au plus bas de la barre ;
   - les stops serveur et les objectifs des positions sont confrontés à la barre ;
   - les swaps des positions restées ouvertes sont comptés aux passages de jour de la barre ;
2. l'équité est marquée aux clôtures (perte maximale depuis un sommet) ;
3. la stratégie reçoit la vue arrêtée à `c` et rend ses intentions, **datées de `c`**.

## 3. Aucune information future

- Une barre n'est connue qu'à sa clôture (`available_at`, comme dans le magasin de marché) ; une série refuse une
  disponibilité antérieure à la clôture (`LookAheadError`).
- La vue ne rend que les barres closes à son instant. Une barre d'une unité plus longue, agrégée depuis l'unité
  d'exécution, n'est connue qu'à la fin de sa période, même s'il y manque des barres.
- Une intention datée d'un autre instant que la décision arrête l'exécution (`LookAheadError`) ; une intention rendue
  deux fois, ou sous une autre référence de stratégie, aussi.
- La vue rend aussi une cotation exécutable (`MarketView.quote`, source `BacktestEngine.quotes`) : offre = clôture de la
  dernière barre close de l'unité d'exécution, demande = offre + spread du scénario × point, datée de cette clôture.
  Jamais l'ouverture suivante : l'ordre au marché s'y exécute ensuite, et l'écart entre clôture et ouverture compte
  comme glissement. Sans barre close, aucune cotation. Une stratégie ancrée sur l'exécution (`trend-breakout` 1.1.0)
  y compte ses distances de stop et d'objectif.
- Une cotation datée après l'instant de la décision arrête l'exécution (`LookAheadError`, levée par
  `MarketView.quote`). La stratégie ancrée accepte une cotation datée de l'instant ou après, car en direct le tick
  qui suit la clôture est le bon prix. La vue du backtest est donc la seule frontière contre un prix futur servi par
  une source (`tests/unit/test_lab_backtest_quote_lookahead.py`).
- Tests dédiés (`tests/unit/test_lab_backtest_lookahead.py`) :
  - données piégées : prix multipliés après une coupure ;
  - futur remplacé par une autre trajectoire ;
  - dans les deux cas, aucune intention antérieure à la coupure ne change, pour les deux témoins ;
  - stratégie espion : rien n'est lu au-delà de l'instant ;
  - lecture du catalogue bornée aux barres entièrement comprises dans la fenêtre.

## 4. Exécution simulée : règles prudentes

L'ordre des prix dans une barre est inconnu (H-BT-05). Les règles choisissent toujours l'issue la moins favorable.

- Prix : barres en cours acheteur (bid), cours vendeur = bid + spread × point (H-BT-01). Achat au vendeur, vente à
  l'acheteur ; un stop d'achat se déclenche sur le bid, un stop de vente sur le vendeur.
- Stop et objectif touchés dans la même barre : le stop d'abord.
- Un ordre en attente exécuté dans une barre peut y être stoppé, jamais y atteindre son objectif. Un ordre au marché,
  exécuté à l'ouverture, peut atteindre les deux (le stop d'abord).
- Écart d'ouverture au-delà du stop : exécution à l'ouverture, moins le glissement.
- Ordre limite : exécuté seulement si le cours le **dépasse** d'au moins un pas de cotation, spread compris
  (H-XM-LIMIT-TICK). Un ordre seulement touché reste en attente : d'autres étaient peut-être servis avant lui. Un pas
  est un minimum prudent, pas une mesure. Avant le 2026-12-14, un simple contact suffisait : aucun résultat persistant
  n'en dépend. La règle est écrite dans chaque résultat concerné (`limit_orders`).
- Objectif : même règle depuis le moteur `1.3.0` (H-XM-TARGET-TICK), pour toute expérience **enregistrée** à partir du
  2026-12-15 à 0 h UTC, instant compris. Un objectif seulement touché laisse la position ouverte, donc exposée à son
  stop. Avant cette date, un simple contact suffit : l'expérience garde son numéro (`1.0.0` ou `1.1.0`) et se rejoue à
  l'identique. Ni l'appelant ni l'horloge de l'exécution ne choisissent la règle (`target_rule_for`). Cette date
  précède l'arrivée de la règle sur `main` : aucun résultat persistant n'est connu entre les deux, et toute expérience
  enregistrée dans cet intervalle se rejouerait avec la nouvelle règle.
- Le numéro `1.3.0` couvre les deux règles, ordres limite et objectifs, quel que soit le jour du serveur
  (`metrics["server_day"]` dit lequel). Il est écrit dans tout résultat qu'il produit, interrompu ou walk-forward
  compris, avec les hypothèses H-XM-LIMIT-TICK et H-XM-TARGET-TICK.
- La version admise se déduit de la date d'enregistrement et du jour du serveur, en un seul endroit
  (`registry.required_engine_version`), que le moteur emploie. `registry.engine_version_refusals` refuse un résultat
  de backtest qui porte une autre version. Une clé absente est refusée, sauf pour `1.0.0`, qui ne l'écrivait pas dans
  un résultat interrompu. Un essai abandonné, une invalidation et les autres types d'expérience ne sont pas concernés.
  `PgLabRegistry.record_result` applique cette règle à l'écriture, avec la spécification telle qu'enregistrée ; les
  résultats déjà consignés ne sont ni relus ni modifiés. Limite : une copie du code antérieure à cette règle écrit
  dans le registre sans ce contrôle ; seule une garde dans la base l'en empêcherait.
- Ordres limite et objectifs au prix demandé, sans amélioration. Ancienne et nouvelle règle côte à côte :
  `docs/lab/objectifs-un-pas.md`.
- Ordres au marché, ordres stop et stops serveur avec glissement défavorable.
- Prix d'exécution non arrondis au tick.
- Ordres en attente : refusés s'ils sont du mauvais côté du marché ou plus proches que la distance minimale. Placés à
  la barre suivante si la commande n'est pas échue, actifs jusqu'à `pending_expires_at` (jamais d'ordre sans
  échéance).
- Stops : un stop ne s'élargit jamais. Une demande d'élargissement est refusée et consignée
  (`REFUSED_STOP_WIDENING`) ; un rapprochement est appliqué s'il respecte la distance minimale.
- Fermetures et fermetures partielles à l'ouverture suivante. Le volume fermé et le volume restant respectent le
  minimum.
- Fin des données : les positions ouvertes sont fermées à la dernière clôture (`END_OF_DATA`, comptées à part) et les
  ordres en attente annulés. Aucune fin de période ne ferme une position d'elle-même (règle absolue 12).

### Dimensionnement simulé (`SizingPolicy`)

- Le risque est fixe sur le capital de dimensionnement : le solde réalisé, plafonné par `sizing_capital_cap`. Le
  capital de référence est de 100 USD.
- La fraction vaut celle souhaitée par l'intention, sinon la fraction par défaut, toujours plafonnée par la fraction
  maximale.
- Le volume est calculé à l'exécution (distance au stop réelle) :
  - arrondi vers le bas au pas ;
  - refusé sous le minimum ;
  - plafonné au maximum ;
  - réduit par la liquidité déclarée : exécution partielle, le reste est annulé.
- La marge totale reste au plus à 50 % de l'équité (plafond non réglable au-delà).
- Le risque ne monte jamais pour rattraper une perte : il suit le solde.

## 5. Coûts et niveaux de performance

| Niveau | Où | Contenu |
| --- | --- | --- |
| Brut | `metrics["gross"]` | aucun coût : spread nul, ni commission, ni glissement, ni swap. Mesure du signal seul, jamais un résultat atteignable |
| Net | `cost_scenarios` `REALISTIC` | coûts estimés par les paramètres d'instrument |
| Coûts défavorables | `SPREAD_STRESS`, `COST_MARKUP`, `COMBINED_STRESS` | spreads × 1,5 au moins ; tous les coûts + 25 % au moins (spread, commission, glissement, swap débiteur ; un swap créditeur est diminué d'autant, jamais inversé) ; les deux |

- Chaque scénario est une simulation complète. Un spread plus large peut déclencher un stop plus tôt ou laisser un
  ordre limite non exécuté. La stratégie ne voit jamais les coûts.
- Spread appliqué : celui de la barre, au moins le plancher des paramètres, multiplié et majoré selon le scénario.
- Commission à l'ouverture et à la fermeture.
- Swap en points par lot et par nuit, au passage de jour, du lundi au vendredi, triple le jour déclaré (H-BT-04).
- Pour une sortie dans la barre, un débit est compté, jamais un crédit. Pour une entrée dans la barre par un ordre en
  attente, aucun crédit n'est compté.

## 6. Paramètres d'instrument (`InstrumentParameters`)

Type **propre au laboratoire**, jamais une `SymbolSpec`, jamais étiqueté XM (plan 2.3, condition 2). Chaque valeur
est un `Sourced` (valeur, provenance, référence) :

- `DECLARED_ASSUMPTION` : hypothèse déclarée pour un test technique, avec sa justification ; jamais présentée comme
  une observation du courtier. Les champs déclarés sont rappelés dans chaque résultat (`metrics["instruments"]`) et
  dans son analyse.
- `XM_SYMBOL_SPEC` : caractéristique du symbole rendue par `symbol_info` sur un compte de démo XM, lue par le code, et
  conservée soit dans une `SymbolSpec` `XM_DEMO` (`from_symbol_spec`), soit dans un rapport de lecture `XM_DEMO` cité
  par son empreinte (`from_histo_report`). La référence nomme le symbole, le compte et l'heure du relevé, jamais le
  serveur. N'y entre pas : une valeur calculée, relevée à l'œil, recopiée d'une page web, ou lue sur un autre symbole
  ou un autre compte.
- `XM_MEASURED_COSTS` : coût mesuré en démo (`MeasuredXmCosts`), pour **un compte et un symbole**. Des coûts mesurés sur
  un autre compte ou un autre symbole sont refusés, à la construction des paramètres comme au lancement du backtest.

Règles :

- Sur un historique XM (provenance `XM_DEMO`, ou source `xm-…`), règle précisée par la coordination le 2026-12-07
  (`check_parameters_for_origin`) :
  - tirées de la `SymbolSpec` `XM_DEMO` ou des mesures, **sans repli déclaré** : caractéristiques du contrat, pas et
    bornes de volume, distance minimale des stops, commission, taux de marge, passage de jour, swaps, plancher de
    spread. Le spread de chaque barre vient des données XM de la période backtestée ;
  - **déclarables tant qu'aucune mesure n'existe** : les seules valeurs propres à l'exécution
    (`EXECUTION_ONLY_FIELDS` : glissement, liquidité par exécution), qu'aucune `SymbolSpec` ne donne. Une hypothèse
    est déclarée explicitement, versionnée avec les paramètres et prudente ;
  - dès qu'une mesure XM_DEMO existe (`BacktestRequest.xm_measurements`), une hypothèse plus favorable qu'elle est
    refusée (`execution_prudence_issues`) : glissement plus faible, liquidité plus grande ou illimitée ;
  - le résultat porte `metrics["execution_costs"]` : `MEASURED` (aucune valeur déclarée), `PARTIALLY_DECLARED`
    (historique XM avec des hypothèses d'exécution) ou `DECLARED` (aucune valeur XM : données simulées), avec
    `metrics["declared_values"]` (valeurs et justifications) et `metrics["xm_measurement_references"]`.
  - **échec fermé** (H-BT-07) : avec une valeur d'exécution déclarée sur historique XM, la demande fournit soit la
    dernière mesure XM_DEMO (`xm_measurements`), soit la déclaration explicite et vérifiable qu'aucune n'existe
    (`xm_measurement_absences`, `NoXmMeasurement` : source de mesures consultée, version ou date, et instant de la
    consultation, jamais postérieur à l'exécution). Ni l'une ni l'autre, ou les deux : refus avant tout effet. Le
    silence ne vaut jamais absence de mesure ;
  - `metrics["execution_prudence"]` : `VERIFIED` (hypothèses jugées contre une mesure), `UNVERIFIED` (absence de
    mesure déclarée) ou `NOT_APPLICABLE` (aucune valeur d'exécution déclarée sur historique XM). Un résultat
    `UNVERIFIED` reste **exploratoire** : le registre refuse de l'enregistrer comme conclusion (`SUPPORTED` ou
    `NOT_SUPPORTED`) d'une affirmation `MARKET` (`conclusion_refusals`, `PgLabRegistry.record_result` ; contrainte de
    la base avec la migration `0006`) tant qu'il n'est pas recalculé avec une mesure. Il ne fonde ni une
    connaissance `MARKET` confirmée ni un modèle de régime validé : chaque expérience citée a un résultat non
    invalidé `SUPPORTED` de **prudence justifiée par le type de preuve** (`has_evidence_prudence`,
    `knowledge_refusals`, `regime_refusals` ; base au jalon 2.4). Seuls deux couples
    (`execution_prudence`, `execution_costs`) écrits dans le résultat sont justifiés : `VERIFIED` avec
    `PARTIALLY_DECLARED` (historique XM, chaque valeur déclarée jugée contre une mesure) et `NOT_APPLICABLE` avec
    `MEASURED` (rien de déclaré, tous les coûts mesurés ou observés chez XM, exécution prospective comprise).
    `NOT_APPLICABLE` avec `DECLARED` (données simulées : rien à juger) n'est jamais une preuve ; une clé absente,
    nulle, inconnue ou un couple incohérent non plus (échec fermé). Les résultats du walk-forward écrivent les deux
    clés. Une admission en démo exige ce couple de chaque expérience citée (ADR 0036, amendement 1).
  Tant que la commission, la marge, le plancher de spread et le passage de jour XM ne sont pas mesurés, aucun backtest
  ne tourne sur un historique XM : un coût non mesuré n'a pas de valeur, jamais zéro. Seule exception, demandée
  explicitement : la voie exploratoire ci-dessous.
- **Voie exploratoire à coûts déclarés** (décision du propriétaire, 2026-12-22 ; `BacktestRequest.declared_xm_costs`).
  Elle explore des barres lues sur un compte de démo XM avant toute mesure de coût. Elle n'admet aucune stratégie.
  - Les sept coûts de `DECLARED_XM_COST_FIELDS` (marge, plancher de spread, commission, glissement, swap à l'achat, swap
    à la vente, minute du passage des swaps) sont **tous** déclarés. La référence de chacun commence par
    « déclaré, non mesuré : », suivi de sa source. Un coût oublié, mesuré ou sans mention est refusé.
  - Aucun coût n'est nul. Un swap inconnu est un **débit de prudence**, à l'achat comme à la vente, jamais plus
    favorable que le swap annoncé par le terminal le jour de la lecture.
  - Les caractéristiques du symbole restent lues chez XM (`read_characteristics`, `from_declared_costs`).
  - `XM_DEMO` seulement, exploration seulement.
  - La voie se ferme quand l'appelant fournit la mesure des coûts du symbole. Sinon il déclare par écrit une absence de
    mesure ; rien ne vérifie cette déclaration (H-BT-07).
  - Une mesure **partielle** ne ferme rien : `MeasuredXmCosts` exige quatre coûts à la fois. Si la marge et le spread
    sont mesurés seuls, un spread déclaré plus favorable que le spread mesuré passerait. À comparer à la main d'ici là.
  - Seul `from_declared_costs` compare le swap déclaré à celui du terminal. Des paramètres construits autrement restent
    soumis au débit strictement négatif, sans cette comparaison.
  - Le résultat garde la provenance `XM_DEMO`, porte `costs_basis = DECLARED_NOT_MEASURED`,
    `admissibility = NOT_ADMISSIBLE` et trois mentions : « coûts déclarés, non mesurés », « exécution simulée, pas une
    mesure XM », « non admissible ». Il est `UNVERIFIED` et ne conclut rien. La porte 2 ne peut pas être tenue (G5).
  - Le rapport exploratoire et celui de la porte 2, en texte, portent ces mentions. Sur toute barre XM, ils ne donnent
    que le nombre de trades s'il y en a moins de 30 dans un scénario ou dans un tiers (`porte2.md`, § 7).
  - Limite : des coûts supposés en 2026 s'appliquent à des barres plus anciennes. Un gain ne prouve aucune rentabilité.
- **Rapport d'une lecture HISTO-XM** (`from_histo_report`). Entrées : le rapport et l'empreinte SHA-256 que l'appelant
  cite, le manifeste de la même lecture, les coûts mesurés, les hypothèses d'exécution déclarées. Le rapport donne les
  caractéristiques ; le manifeste, vérifié par l'empreinte que le rapport en donne, donne le compte et la source de prix
  (`<compte>-bid`). Refus, sans valeur de remplacement : provenance autre que `XM_DEMO`, lecture non publiée, empreinte
  différente, champ absent, `null` ou hors bornes (nommé dans le refus), swap autre qu'en points. Le rapport ne donne
  aucun des quatre coûts : `margin_initial` et `margin_maintenance` ne sont pas un taux de marge.
  **Limite :** le rapport ne donne pas la devise du compte. `account_currency` reste déclarée par l'appelant et n'est
  pas vérifiée ; elle sera à établir avant le premier backtest sur un historique XM.
- **H-SPREAD** : la colonne `spread` d'une barre XM n'est pas une mesure de coût ; elle sert au moteur comme spread de
  la barre, et ne fonde ni un plancher ni une statistique de coût.
- Le mode de swap en points est converti. Le mode 0 n'est admis que par la voie à coûts déclarés (paragraphe suivant).
  Tout autre mode est refusé, jamais deviné.
- **Mode de swap 0** (`EURUSD#`, lecture du 2026-12-23 : -7,69 à l'achat, 1,55 à la vente). Dans MQL5, ce mode veut dire
  « pas de swap », et les deux valeurs n'ont alors aucune unité. Le coût de nuit est donc **inconnu, pas nul**.
  - Voie mesurée : refus.
  - Voie à coûts déclarés : un débit des deux côtés, au moins aussi lourd que la pire des deux valeurs lues. Le crédit de
    1,55 n'est pas retenu. Sans débit lu, refus : il n'y a pas de plancher.
  - La référence des deux swaps commence par « déclaré, non mesuré : swap_mode 0 au terminal, unité supposée en
    points ; », suivi de sa source.
  - Le résultat porte `swap_unit = ASSUMED_POINTS`. Son analyse et les rapports en texte disent « mode de swap 0 : coût
    de nuit inconnu, unité supposée en points ». Le fichier exploratoire n'a pas de champ pour cette réserve :
    sous le mode 0, il est refusé. Rien ne s'affiche donc à l'écran du laboratoire tant qu'il ne la porte pas.
  - Trois hypothèses à présenter ensemble (`cost_hypotheses.py`, § 8), toutes « déclaré, non mesuré ». **Aucune n'est
    mesurée, certaine ni maximale.**

    | Hypothèse | Swap, points par lot et par nuit, des deux côtés | Commission, USD par lot et par côté | Justification |
    | --- | --- | --- | --- |
    | 1, référence | -7,69 | 3,50 | swap : pire valeur lue au terminal ; commission : tarif publié d'un autre type de compte (Zero) |
    | 2, défavorable | -15,38 | 5,00 | swap doublé : écart de taux ou marge du courtier deux fois plus lourds ; commission : tarif le plus haut trouvé |
    | 3, très défavorable | -30 | 7,00 | swap : -7,69 lu comme un pourcentage annuel sur 360 jours donne moins de 30 points tant que le cours est sous 1,40 ; commission doublée |

    Les tarifs de commission viennent d'extraits de moteur de recherche, pas de pages lues. Le compte d'`EURUSD#`
    n'annoncerait aucune commission ; un coût non mesuré n'est pourtant jamais nul ici.
- Une hypothèse déclarée est au moins aussi prudente que la dernière mesure XM quand elle existe (`prudence_issues`).
- Aucune valeur n'est tirée des données FTMO (source abandonnée).
- Les paramètres sont versionnés. Leur empreinte entre dans `ExperimentSpec.cost_assumptions`
  (`cost_assumptions_text`), donc dans `spec_sha256`. Le moteur refuse de tourner avec d'autres paramètres que ceux
  de la spécification.

### Hypothèses d'exécution et caractéristiques observées chez XM

Un backtest **n'observe jamais** une exécution XM : chaque exécution est simulée (`execution_kind =
SIMULATED_BACKTEST`). Le résultat sépare ce qui vient du moteur, ce qui est déclaré et ce qui vient de XM :

- `metrics["execution_basis"]` (`execution_basis`) :
  - `fill_prices`, `gap_fills`, `data_gaps`, `partial_fills` : `ENGINE_ASSUMPTION` avec l'hypothèse nommée (prix des
    barres, ordre des prix dans la barre défavorable, exécution à l'ouverture au-delà du niveau, rien dans un trou,
    volume plafonné par la liquidité et reste annulé) ;
  - `per_symbol` : provenance de chaque valeur d'exécution, `slippage_points`, `liquidity_lots_per_fill`
    (`UNBOUNDED_ASSUMPTION` si absente : une liquidité illimitée est aussi une hypothèse), `spread_floor_points`,
    `contract` : `DECLARED_ASSUMPTION`, `XM_SYMBOL_SPEC` ou `XM_MEASURED_COSTS` ;
  - `xm_observed_fills = 0`, toujours.
- `metrics["execution_counts"]` (dans chaque scénario), nombre d'exécutions qui dépendent d'une hypothèse du moteur :
  - `gap_fills` : stop ou ordre stop exécuté à une ouverture au-delà de son niveau ;
  - `fills_after_data_gap` : exécution à la première barre après un trou (reprise de séance, données manquantes),
    période où la liquidité réelle est la plus incertaine ;
  - `liquidity_capped_fills` : exécution partielle due à la liquidité déclarée ou mesurée.

- `metrics["limit_orders"]` (dans chaque scénario, **seulement** si la stratégie a placé un ordre limite) : règle
  d'exécution, part exécutée (`fill_rate`), ordres placés, exécutés, refusés à l'exécution, manqués, et parmi ces
  derniers ceux que le cours a touchés sans les dépasser. Un résultat ne se lit jamais sans cette part : les seuls
  ordres exécutés ne représentent pas tous les signaux.

Ces compteurs disent **où** le résultat dépend des hypothèses : un résultat dont les gains viennent des exécutions
après un trou ou des exécutions partielles est fragile tant que ces conditions ne sont pas mesurées chez XM. Aucune
période de « liquidité faible » n'est inventée : le moteur ne la connaît que par les trous des données et par la
liquidité déclarée ou mesurée.

**Types de compte XM.** Le compte de démonstration A est Ultra Low Standard, B et C sont Standard (propriétaire,
2026-12-07). Leurs conditions d'exécution diffèrent (spreads, commissions, symboles). Une mesure XM ne vaut que pour
le type de compte où elle a été prise ; deux résultats ne se comparent scientifiquement que sur le même type de
compte, ou avec la différence déclarée comme variable de l'expérience. Le type de compte entrera dans les mesures
lues par le futur `MeasuredCostsReadPort` (ticket, chantier 1) et dans les paramètres d'instrument ; d'ici là, aucune
caractéristique d'un type de compte n'est supposée.

## 7. Hypothèses nommées

| Code | Hypothèse | Effet |
| --- | --- | --- |
| H-BT-01 | Barres en cours acheteur ; vendeur = bid + spread × point ; le spread de la barre vaut pour toute la barre | prix d'exécution et déclenchements |
| H-BT-02 | `tick_value` en devise du compte, constant sur la période (taux de conversion figé) | gains, risque, marge |
| H-BT-03 | Marge d'un lot = prix × `margin_rate` × `tick_value` / `tick_size` | contrôle de marge |
| H-BT-04 | Swap au passage de jour `rollover_utc_minute` (UTC), lundi à vendredi, triple le jour déclaré | swaps |
| H-BT-05 | Ordre des prix dans une barre inconnu : règles prudentes du § 4 | stops, objectifs, ordres en attente |
| H-BT-06 | Unités agrégées alignées sur l'époque UTC ; journée de 0 h à 24 h UTC par défaut, ou jour du serveur préenregistré (ci-dessous) ; celui de XM n'est pas mesuré | barres des unités plus longues |
| H-BT-07 | La dernière mesure XM_DEMO des coûts, ou la déclaration vérifiable de son absence, est fournie par l'appelant (`xm_measurements`, `xm_measurement_absences`) ; le silence est refusé. Le laboratoire n'a pas encore de lecteur des mesures du chantier 1 (port `MeasuredCostsReadPort` prévu). Leurs empreintes entrent dans la configuration de reproductibilité | prudence des hypothèses d'exécution ; résultat `UNVERIFIED` exploratoire |
| H-XM-LIMIT-TICK | Un ordre limite dépassé d'un pas de cotation est exécuté en entier | part exécutée des ordres limite ; à mesurer en démo |
| H-XM-TARGET-TICK | Un objectif dépassé d'un pas de cotation est exécuté en entier, à son prix | sorties sur objectif ; à mesurer en démo |

Elles valent pour les tests techniques. Les réponses XM (spread par barre, jour du serveur, passage de jour) iront
dans `docs/runbook/xm-facts.md` quand le chantier 1 les mesurera.

### Jour du serveur (`ServerDay`, `registry/server_day.py`)

`BacktestRequest.server_day` fixe le début des barres `D1` agrégées. `M15` et `H1` n'en dépendent pas.

- **Défaut `utc-midnight`** : le comportement d'origine. Seule la clé `server_day_measured` s'ajoute à ses indicateurs
  (règle ci-dessous) ; avant `1.3.0`, la version du moteur reste `1.0.0` et tout le reste se rejoue à l'identique
  (`tests/unit/test_lab_server_day.py`).
- **Autre jour** : identifiant, version, source de prix, débuts de journée avec leurs changements d'heure, nature
  (`DECLARED_ASSUMPTION` ou `XM_MEASURED`) et référence. `cost_assumptions_text(paramètres, jour)` l'ajoute au texte
  préenregistré, que le moteur relit strictement. Chaque résultat, interrompu ou walk-forward compris, porte la version
  `1.1.0` (`1.3.0` depuis la règle des objectifs, § 4) et `metrics["server_day"]`.
- **Disponibilité** : une barre `D1` est connue au plus tard de sa fin réelle et de son ouverture plus 24 heures. La
  journée de 25 heures n'est jamais lue avant sa fin ; celle de 23 heures l'est une heure en retard.
- **Refusés avant tout effet** : minute non multiple d'une heure, journée hors de 23 à 25 heures au changement d'heure,
  jour différent du préenregistrement, autre source de prix, fenêtre antérieure au premier début connu, exécution en `D1`.
- **Swaps** : leur heure (`rollover_utc_minute`, H-BT-04) est fixe. Un jour mesuré qui la contredit dans la fenêtre lue
  est refusé, donc toute fenêtre mesurée qui contient un changement d'heure l'est aussi. Pour un jour déclaré, le
  désaccord est écrit dans `rollover_disagreements`.
- **Minute des swaps avec le jour par défaut** : à une minute de passage tombant avant 14 h UTC, le moteur `1.0.0` lit le
  mauvais jour de la semaine ; à 0 h, la nuit triple tombe un jour trop tôt. Ce défaut reste dans `1.0.0`, car le corriger
  changerait d'anciens résultats. `check_rollover_minutes` refuse donc une telle minute pour toute expérience
  préenregistrée depuis le 2026-12-14 à 0 h UTC, instant compris ; une expérience plus ancienne tourne et se rejoue.
  Bornes : de 0 h 00 à 13 h 59 UTC (minutes 0 à 839), refus ; à 14 h 00 exactement (minute 840) et jusqu'à 23 h 59,
  accepté. Un autre jour du serveur n'est pas concerné.
  **Tout code qui construit une spécification doit appeler cette fonction avant `register_experiment`** : le registre ne
  voit que l'empreinte des paramètres. Sinon, `check_request` refuse l'expérience avant tout effet, mais elle est déjà
  enregistrée et compte comme un essai de sa famille ; elle n'en est jamais retirée.
- **Historique XM** : sans jour mesuré, tout résultat porte `metrics["server_day_measured"] = false`, jour par défaut,
  exécution en `D1` et exécution interrompue compris. La règle ne regarde ni les barres lues ni les positions gardées :
  l'heure des swaps dépend aussi de ce jour. Le registre refuse alors toute conclusion `MARKET`.
- **Clé toujours écrite** : le moteur écrit `server_day_measured` dans chaque résultat complet, vraie ou fausse ; une
  exécution interrompue ne l'écrit jamais vraie (fausse sur un historique XM sans jour mesuré, sinon absente). Seule la
  valeur `true` vaut une mesure ; une clé absente, nulle ou d'un autre type vaut « non mesuré » et interdit toute
  conclusion `MARKET` (une valeur inconnue n'est jamais favorable).
- **Témoins aléatoires** (version 2) : ils découpent leurs `D1` sur le même jour que la stratégie et le témoin de base.
- **Défaut de données ouvert** : même effet, avec `metrics["data_quality_resolved"] = false`. La clé suit la même règle
  que `server_day_measured` : toujours écrite sur un résultat complet, jamais vraie sur une exécution interrompue ; seule
  la valeur `true` vaut une résolution (`donnees.md`, § 3).
- **Famille** : changer de jour change la spécification, donc ajoute un essai, et cet essai **compte** dans la
  correction. Les résultats d'un même essai portent tous le même jour ; sinon, refus.
- **Instants en UTC** : le début d'une journée (`start_of`, `known_at`) et les passages des swaps (`rollover_moments`,
  minuit et jour de la semaine) se calculent sur l'instant converti en UTC ; un instant sans fuseau est refusé, jamais
  interprété. Le contrat `Bar` refuse tout décalage non nul, mais pas un fuseau autre qu'UTC dont le décalage est nul à
  cet instant : sans la conversion, une durée ajoutée à un tel instant se compterait en heure locale, et une barre `D1`
  du jour du changement d'heure serait connue une heure avant la fin de sa journée.
- **Fuseau de stockage ≠ jour du serveur** : le magasin et le moteur travaillent en UTC, quel que soit le fuseau de la
  machine ; c'est une convention de stockage. Le jour du serveur de XM (début de journée et changements d'heure) est
  une autre information, déclarée ou mesurée ci-dessus ; l'UTC du stockage n'en dit rien.

Ce n'est pas un réglage : aucune stratégie, aucun domaine de paramètres ni aucune variante ne nomme le jour du serveur
(test de liste fermée).

Limites :

- une exécution en `D1` refuse tout jour autre que celui par défaut : sur un historique XM, elle reste donc toujours
  exploratoire ;
- la base n'impose pas `server_day_measured` : seul le code du registre le fait. Une migration du laboratoire devra
  l'imposer **avant la première conclusion `MARKET` persistante** ;
- rien ne vérifie encore qu'un jour `XM_MEASURED` vient d'une vraie mesure. **Règle : il devra citer un enregistrement
  vérifiable (identifiant et empreinte), comme les mesures de coûts.** D'ici là, aucune conclusion `MARKET` ne peut
  s'appuyer sur un tel jour ; le code attend la forme de la mesure ;
- la probabilité de surajustement et le Sharpe dégonflé reçoivent des nombres : un mélange de jours n'y est pas détecté.
  Le contrôle appartient à la fonction, encore à écrire, qui lira le registre pour construire `FamilyTrials` et
  `cscv_matrix` : elle refusera des membres (`family_members`) de jours différents, sans en retirer aucun ;
- `cost_assumptions` porte le jour à titre provisoire : la prochaine version d'`ExperimentSpec` devra avoir un champ dédié.

### Mesure réalisée, mesure non nécessaire

Un indicateur de qualification vrai (`server_day_measured`, `data_quality_resolved`) dit qu'il ne reste rien d'inconnu
**pour cette expérience**. Il le dit pour l'une de deux raisons, qu'il ne faut pas confondre :

- **mesure effectivement réalisée** : un jour du serveur `XM_MEASURED` sur un historique XM ; un rapport de qualité sans
  défaut ouvert sur un historique réel ;
- **mesure non nécessaire** : un historique autre que XM, que le jour du serveur de XM ne concerne pas ; un jeu
  `SIMULATED`, dont le défaut ne compte pas, car il ne conclut jamais sur un marché.

Dans le second cas, rien n'a été mesuré : la valeur vraie ne prouve rien sur XM et ne se reporte jamais sur une autre
expérience. Le détail du résultat le dit (`metrics["server_day"]`, `data_origins`, `data_defects`). La règle ne change
pas : **un indicateur absent vaut « non qualifié »**, seule la valeur `true` qualifie, et une valeur vraie n'est jamais
une hypothèse.

## 8. Expérience de bout en bout (`run_backtest_experiment`)

Ordre imposé :

1. `check_request` vérifie la demande et refuse avant tout effet :
   - spécification `STRATEGY_BACKTEST` préenregistrée, `spec_sha256` recalculé ;
   - jamais de qualification prospective ;
   - scénarios majorés présents ;
   - paramètres d'instrument et jour du serveur identiques à ceux de la spécification ;
   - stratégie exécutée identique à celle de la spécification ;
   - phase cohérente avec le but : une confirmation lit son seul segment scellé, une exploration ne le lit jamais.
     Sur des données autres que `SIMULATED`, toute confirmation est refusée : le segment scellé est fermé
     (`docs/lab/validation.md`) ;
   - sources de prix et provenances des paramètres.
2. Exécution consignée (`ResearchRun`), avec ses empreintes de reproductibilité (commit, état de l'arbre, verrou des
   dépendances, configuration, jeux, graine).
3. Exposition des données consignée **avant** toute lecture (`DataExposure`, rôle `EXPLORATION` ou `CONFIRMATION`,
   jeux et ancêtres, instruments). Si elle est refusée : résultat `ABORTED`, rien n'est lu.
4. Lecture de la seule fenêtre permise :
   - exploration : `[split.start, split.validation_end)` ;
   - confirmation : `[split.validation_end, split.end)`, sans préchauffage antérieur (le walk-forward relève du
     jalon 2.4).
5. Simulations brute, réaliste et majorées, chacune avec une stratégie neuve et la graine de l'expérience. Journal
   Parquet par scénario, cité avec son empreinte dans `artifacts`.
6. Résultat consigné, quel qu'il soit. Une interruption donne un résultat `ABORTED` (segment scellé compté comme
   ouvert en confirmation), puis l'erreur remonte. Le résultat garde le type de
   l'erreur et la fonction où elle est survenue (`error_without_text`), jamais son texte : il peut citer un prix. Même
   règle pour un walk-forward. L'erreur qui remonte garde son texte : la commande qui lance un backtest sur des barres
   réelles ne doit pas l'afficher.

   Un Ctrl-C ou une sortie du programme clôt aussi l'exécution en `ABORTED`, avec le type seul, puis repart tel quel ;
   l'exposition consignée reste comptée. L'exécution reste pourtant ouverte dans trois cas :
   - le processus est tué sans exception Python : coupure du poste, fenêtre fermée, Ctrl+Pause, `taskkill` ;
   - la clôture échoue elle-même : registre injoignable, second Ctrl-C ;
   - l'arrêt tombe entre l'ouverture de l'exécution et la consignation de l'exposition.

   Le registre refuse alors tout nouvel essai de la même expérience tant qu'un résultat `ABORTED` ne l'a pas close.
   `PgLabRegistry.open_runs()` liste ces exécutions ; aucune commande ne les clôt encore.

Le résultat distingue la provenance des données de marché et la nature de l'exécution (ADR 0034 § 4 précisée) :

- `data_origins` : provenance des seuls jeux de données (un backtest sur `XM_DEMO` rend `(XM_DEMO,)`). L'étiquette
  `SIMULATED` des intentions n'y entre jamais.
- `metrics["execution_kind"] = "SIMULATED_BACKTEST"` et `metrics["market_data_origins"]`.
- L'analyse dit « mesure du passé, jamais une qualification prospective ».
- `decision = "INCONCLUSIVE"` jusqu'au jalon 2.4.
- `metrics["trades_sha256"]` (dans chaque scénario) fige les trades : un rejeu doit les redonner exactement
  (`replay_check` du jalon 2.2).

Les intentions d'un backtest restent en mémoire : jamais écrites dans une base opérationnelle.

### Lancement avec un écran sans prix (`backtest/launch.py`)

`launch_backtest` lance une exploration et n'affiche que des agrégats. Le résultat complet, les journaux de trades et le
texte d'une erreur vont dans un dossier de sortie, vide et hors de tout dépôt ; l'écran en donne le nom et l'empreinte.

- Sous 30 trades dans un seul scénario, seuls les nombres de trades s'affichent.
- Une erreur s'affiche par son type et sa fonction, jamais par son texte. Si le dossier de sortie ne s'écrit
  plus, ce texte est perdu : l'écran dit « Fichiers de sortie incomplets ».
- L'intégrité du jeu, sa correspondance avec la référence citée, son unité et la fenêtre sont vérifiées avant
  l'exposition : un jeu altéré ne consomme pas la période.
- Données `SIMULATED` seulement. Toute donnée de marché est refusée, sans option pour passer outre, tant que les coûts
  et la base qui garde la trace ne sont pas décidés.
- Une période qui touche les jours scellés a son propre refus, `SEALED_DAYS` (`docs/lab/validation.md` § 5).
- Deux lancements presque identiques permettent, par soustraction, de retrouver le gain d'un trade. La perte maximale
  cumulée peut être celle d'un seul trade. Aucun contrôle ne l'empêche.
- Aucune commande de la CLI ne l'appelle encore.

### Plusieurs hypothèses de coûts (`backtest/cost_hypotheses.py`)

Tant que les coûts XM ne sont pas mesurés, un résultat ne vaut que pour les coûts supposés. `compare_cost_hypotheses`
présente dans un même texte ce qu'il devient sous plusieurs hypothèses, dont des scénarios défavorables.

- **Une hypothèse = une expérience** préenregistrée. `with_declared_costs` change des coûts et rien d'autre ;
  `hypothesis_request` en fait une demande neuve, dont la référence est la parente. Chacune compte comme un essai de sa
  famille : ajouter des hypothèses consomme le budget d'essais.
- **La première est la référence**, suivie de deux autres au moins. Chaque autre est au moins aussi défavorable sur tous
  les coûts, et plus défavorable sur un au moins. Une hypothèse plus favorable se met en
  référence. L'heure des swaps ne se classe pas : la même pour toutes.
- **Refus** si autre chose change : données, stratégie, paramètres, fenêtre, taille, graine, jour du serveur, code ou
  environnement. Refus aussi d'un résultat interrompu ou produit par un code modifié depuis son commit.
- **Étiquettes** : chaque coût affiché porte « déclaré, non mesuré ». Une phrase fixe dit qu'aucun n'est mesuré, certain
  ni maximal. La source écrite avec un coût n'est pas recopiée.
- **Aucune admission** : exploration seulement. Données `SIMULATED`, ou barres `XM_DEMO` de la voie à coûts déclarés
  (§ 6) ; un historique externe est refusé, car la porte 2 en admet la source.
- **Montants** : ceux du rapport exploratoire. Sur des barres XM, s'ils sont retenus pour une hypothèse, ils le sont
  pour toutes.
- Limites : le texte seul existe, pas encore de fichier pour l'écran du laboratoire. `from_declared_costs`
  compare le swap de la première déclaration à celui du terminal ; `with_declared_costs` refuse ensuite tout débit plus
  favorable que celui de départ. Deux rapports presque identiques permettent, par soustraction, d'approcher
  un trade.

## 9. Préparation de l'automatisation (jalons 2.4 à 2.6)

Une expérience est entièrement décrite par des données (`BacktestRequest`) :

- spécification préenregistrée ;
- fabrique de stratégie et configuration ;
- paramètres d'instrument ;
- unité d'exécution ;
- dimensionnement ;
- phase.

Le registre est injecté (`ExperimentRecorder`, fourni par `PgLabRegistry`). L'exécution n'a aucun effet hors du
registre et du répertoire des journaux. L'agent de recherche pourra composer ces demandes ; la boucle elle-même
(hypothèses, variantes, budgets) relève des jalons 2.4 à 2.6.

## 10. Limites connues

- Barres seulement : pas de ticks, pas de spread intrabarre.
- Une seule unité d'exécution par expérience ; les autres unités sont agrégées.
- Aucun appel de marge en cours de position (chaque position a un stop serveur, la marge est contrôlée à l'ouverture).
- Conversion de devise figée (H-BT-02).
