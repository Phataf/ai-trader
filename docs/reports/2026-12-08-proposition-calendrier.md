# Proposition de politique du calendrier économique (chantier 1, jalon 1.6)

Date : 2026-12-08. Statut : **proposition, non fixée**, à soumettre au propriétaire par la coordination. Rien n'est
fixé ici.

Décision du propriétaire du 2026-12-08, citée par la coordination : « Conserve … les refus d'entrée sans calendrier
fiable ; propose une politique de calendrier MT5 en priorité si droits, interface, fraîcheur et couverture
vérifiables ; aucune connexion ni achat sur cette seule autorisation. Soumets les fenêtres d'annonces, seuils, fuseaux
et critères de fiabilité avant fixation ; les sorties protectrices restent indépendantes. »

Ce document ne connecte rien, n'achète rien et ne modifie aucune règle. Les valeurs ci-dessous sont des propositions,
chacune liée à une hypothèse nommée et à la preuve qui permettrait de la fixer.

## 1. État actuel du code (inchangé par cette proposition)

- Le Risk Engine refuse toute **entrée** si le calendrier manque (`risk.calendar` : « calendrier économique
  indisponible »), s'il est plus vieux que `calendar_max_age_hours` (24 h, bornes 1 à 48 h), si les devises du symbole
  sont inconnues, ou si une annonce d'importance au moins `news_min_importance` (MODERATE) touche une devise du symbole
  à moins de `holding.news_blackout_minutes` (15 min dans les mandats d'exemple ; une hausse est un resserrement).
- La règle n'existe que parmi les règles d'entrée. Fermetures, réductions, arrêt d'urgence, gardien et positions sans
  stop n'en dépendent pas : **les sorties protectrices restent indépendantes** et le resteront.
- Le contrat `CalendarEvent` (figé) prévoit l'export par le gardien MQL5 : `source = "MQL5_CALENDAR"`, heure en UTC
  (`time_utc`), `captured_at`, importance `NONE`, `LOW`, `MODERATE` ou `HIGH`. Lecture « à date » sans anticipation :
  `ContractStore.calendar_as_of`.

## 2. Interface : hypothèse H-CAL-01

**H-CAL-01** : le paquet Python officiel `MetaTrader5` n'expose aucune fonction de calendrier ; seul le MQL5 le fait,
donc l'export passe par le gardien (Expert Advisor), comme le prévoit `mql5/README.md`.

Vérification documentaire du 2026-12-08, sur les pages officielles de MetaQuotes :

- `https://www.mql5.com/en/docs/python_metatrader5` liste 32 fonctions : connexion, compte, terminal, symboles, ticks,
  barres, carnet, ordres, positions, historique. Aucune ne porte sur le calendrier.
- `https://www.mql5.com/en/docs/calendar` liste les fonctions MQL5 `CalendarCountryById`, `CalendarEventById`,
  `CalendarValueById`, `CalendarCountries`, `CalendarEventByCountry`, `CalendarEventByCurrency`,
  `CalendarValueHistoryByEvent`, `CalendarValueHistory`, `CalendarValueLastByEvent` et `CalendarValueLast`.
- `CalendarValueLast` suit les changements par un identifiant (`change_id`) : n'en rapporter que les nouveautés évite
  de relire tout le calendrier. Erreurs documentées : `ERR_CALENDAR_TIMEOUT` (5401), `ERR_CALENDAR_MORE_DATA` (5400).

Reste à prouver en démo (après le feu vert, jamais sur cette seule proposition) : que le terminal XM fournit bien le
calendrier au gardien, sans abonnement ni achat.

## 3. Droits et conditions d'utilisation : hypothèse H-CAL-02

Les pages lues **ne disent rien** des droits sur les données du calendrier ni de leur fournisseur. Les conditions du
site MQL5 (`/en/about/terms`) interdisent de copier, revendre ou redistribuer le contenu du site sans permission, et
d'y accéder par des moyens automatisés. Elles visent le site, pas les fonctions MQL5 du terminal, mais rien ne le dit
explicitement.

**H-CAL-02** : l'usage des fonctions `Calendar*` dans un terminal, pour un usage interne sans redistribution, est
couvert par l'usage normal de la plateforme.

Proposition :

- usage interne seulement ; jamais de redistribution ni de publication des valeurs ;
- jamais de lecture du site mql5.com ou tradays.com par un script (interdit par leurs conditions) ;
- le propriétaire confirme H-CAL-02, ou la fait confirmer par XM ou MetaQuotes, avant toute ingestion en démo.

## 4. Fuseaux horaires : hypothèse H-CAL-03

Les pages officielles indiquent que les heures du calendrier et les bornes des requêtes sont en **heure du serveur de
trading** (`TimeTradeServer`), pas en UTC.

**H-CAL-03** : heure du calendrier = heure du serveur XM, convertie en UTC par le décalage mesuré du serveur
(`ServerClockSample`, AC1-22), arrondi au quart d'heure.

Proposition :

- le gardien exporte l'heure brute du serveur et le décalage qu'il voit ; la conversion en `time_utc` se fait côté
  Python avec le décalage mesuré ;
- décalage inconnu, ou différent de plus de 15 min du dernier décalage mesuré : lot entier refusé, donc calendrier
  « indisponible », donc entrées refusées ;
- les changements d'heure (été, hiver) sont vérifiés sur l'ouverture hebdomadaire (H-CLK-03).

## 5. Fraîcheur : hypothèse H-CAL-04

**H-CAL-04** : un export par le gardien à chaque changement (`CalendarValueLast`) plus un export complet quotidien
suffisent pour que `captured_at` ne dépasse jamais quelques minutes en séance.

À fixer par le propriétaire :

| Réglage | Actuel | Proposé | Bornes du code |
|---|---|---|---|
| `calendar_max_age_hours` | 24 | 24 au départ, puis 2 une fois l'export au changement prouvé en démo | 1 à 48 |
| Horizon couvert par l'export | (aucun) | de J-1 à J+7 en heure serveur | proposé |
| Délai maximal entre deux exports au changement | (aucun) | 15 min en séance | proposé |

## 6. Couverture : hypothèse H-CAL-05

**H-CAL-05** : le calendrier couvre toutes les devises des symboles pilotes. Pour XAUUSD, il s'agit de USD (XAU n'a
pas de pays).

Proposition :

- Une entrée n'est permise que si chaque devise du symbole est soit couverte par un pays du calendrier, soit déclarée
  « sans pays » dans une liste versionnée (XAU, XAG).
- Une devise non couverte et non déclarée refuse l'entrée.
- Seuil d'importance : `news_min_importance` reste à MODERATE (valeurs possibles LOW, MODERATE, HIGH ; NONE est ignoré).
- Les événements à heure inconnue (`time_mode` DATE, NOTIME ou TENTATIVE dans MQL5) sont traités comme couvrant toute
  la journée serveur de leur date.

## 7. Critères de fiabilité (tous requis, sinon calendrier « indisponible » et entrées refusées)

1. Provenance `MQL5_CALENDAR`, exportée par le gardien du même terminal que le compte (même session vérifiée).
2. Décalage du serveur connu et cohérent (H-CAL-03).
3. `captured_at` dans la fraîcheur fixée (H-CAL-04).
4. Export complet sur l'horizon proposé : aucune erreur `ERR_CALENDAR_TIMEOUT` ou `ERR_CALENDAR_MORE_DATA` non
   résolue.
5. Couverture des devises du symbole (H-CAL-05).
6. Valeurs absentes conservées comme absentes : `LONG_MIN` côté MQL5 devient `None`, jamais zéro. Valeurs divisées
   par 10^6 selon la documentation.
7. Lecture à date seulement (`calendar_as_of`) : une valeur publiée ou révisée après l'instant de décision n'est jamais
   visible.

## 8. Fenêtres et seuils proposés (à fixer par le propriétaire)

| Paramètre | Valeur proposée | Où il vit | Preuve qui permettrait de le fixer |
|---|---|---|---|
| Fenêtre avant et après une annonce | 15 min de chaque côté (`news_blackout_minutes`) | mandat signé | études d'événements du laboratoire sur les spreads XM autour des annonces (démo) |
| Importance minimale | MODERATE | `RiskSettings` | même étude, par importance |
| Événements à heure inconnue | journée serveur entière | proposé | fréquence observée dans l'export en démo |
| Fraîcheur | 24 h, puis 2 h | `RiskSettings` | délais d'export mesurés en démo |

Une fenêtre plus longue ou un seuil plus bas resserrent les entrées. L'inverse est un relâchement et suit la règle des
mandats.

## 9. Comportement en cas d'échec (inchangé)

- Calendrier absent, périmé, incohérent ou non couvrant : **entrées refusées**, avec motif journalisé.
- Aucune fermeture forcée à cause du calendrier. Les positions ouvertes restent sous leurs stops et règles de
  détention.
- Sorties protectrices (arrêt d'urgence, gardien, stop manquant, règle de détention) jamais conditionnées au calendrier.
- Aucune source de remplacement automatique : une autre source (payante ou web) exigerait une décision du propriétaire,
  une ADR et les sources du lot 3.

## 9 bis. Couverture déclarée : l'absence d'événement n'est pas une sécurité (proposition, non fixée)

Constat sur `main` (7198b5b) : `check_calendar` (`src/traderia/control/risk/rules.py`) accepte une capture fraîche
dont la liste d'événements est vide. Le propriétaire refuse « absence d'événement = sécurité » : une liste vide peut
venir d'un export incomplet, d'une erreur de délai ou d'une devise non interrogée.

Proposition, suggérée par le chantier 3 et relayée par la coordination. C'est un changement de règle de contrôle :
rien n'est implémenté avant la décision du propriétaire, et aucune modification du Risk Engine n'accompagne ce rapport.

1. **L'export déclare sa couverture.** Chaque lot exporté par le gardien porte :
   - la période couverte, de… à…, en heure du serveur et en UTC ;
   - les pays ou devises interrogés ;
   - le nombre d'événements ;
   - le code d'erreur MQL5 du dernier appel (`ERR_CALENDAR_TIMEOUT` 5401, `ERR_CALENDAR_MORE_DATA` 5400, ou aucun).

   Le contrat `CalendarEvent` est figé et ne porte que des événements. Une couverture par lot demanderait donc un
   contrat de lot à part (ADR, version et export des schémas), à proposer après la décision.
2. **Le Risk Engine refuse une entrée dont la fenêtre d'annonces ou l'une des devises du symbole sort de la couverture
   déclarée.**
3. **Une capture vide sans couverture déclarée est un « calendrier non fiable »** : entrées refusées. « Vide et
   couvert » passe ; « non couvert » refuse.
4. **Sorties et réductions protectrices non concernées** : fermetures, réductions, arrêt d'urgence, gardien, stop
   manquant et règle de détention restent indépendants du calendrier.

Paramètres à fixer par le propriétaire :

| Paramètre | Question | Proposition de départ |
|---|---|---|
| Période minimale couverte | Combien de temps avant et après l'instant de décision la couverture doit-elle s'étendre ? | de J-1 à J+7 en heure du serveur, et au moins la fenêtre d'annonces de part et d'autre de la durée de détention maximale du jour |
| Devises exigées | Quelles devises le lot doit-il avoir interrogées ? | toutes les devises des symboles du mandat, hors liste versionnée « sans pays » (XAU, XAG) |
| Compte nul sur un jour couvert | Un jour ouvré couvert sans aucun événement est-il accepté ? | accepté pour une seule devise ; refusé si toutes les devises exigées sont à zéro un jour ouvré, ce qui signale probablement un export vide |
| Codes d'erreur MT5 | Lesquels rendent le lot non fiable ? | tout code autre que succès ; 5400 (`MORE_DATA`) accepté seulement si le gardien a relu jusqu'à épuisement et le déclare |
| Relecture après erreur | Un lot en erreur peut-il être remplacé dans la fraîcheur ? | oui, par un lot complet plus récent ; jamais complété à la main |

## 9 ter. Réponses aux questions du chantier 3 (gardien et MQL5)

- **État** : rien n'est implémenté. `mql5/` ne contient que `README.md`, et aucun collecteur de calendrier n'existe
  dans `collect` ni `mt5`. L'export appartient au gardien (jalon 1.8), avec l'ingestion et la vérification AC1-23.
  Rien n'a été vérifié sur le terminal de démo.
- **Voie unique** : le gardien, puisque le paquet Python n'expose pas le calendrier (H-CAL-01).
- **Lecture** : aujourd'hui `storage.db.records.ContractStore.calendar_as_of(at, start, end)`, une lecture à date sans
  anticipation. Le contrôle reçoit le calendrier déjà assemblé dans `RiskContext`. Proposition : un port de lecture du
  noyau (par exemple `CalendarReadPort.as_of(at, start, end)` qui rend événements et couverture), implémenté par le
  stockage, pour que l'agent ne dépende que du noyau. La coordination décide qui l'écrit et quand.
- **Sources gratuites** (`EconomicEvent`, projet d'ADR 0038) : elles ne remplacent jamais le calendrier MT5 dans le
  Risk Engine. Au mieux, elles servent de recoupement.

## 10. Ce que le propriétaire est invité à décider

1. Confirmer H-CAL-02 (droits) ou demander une confirmation à XM ou MetaQuotes.
2. Fixer la fraîcheur, l'horizon de l'export et le délai entre exports (section 5).
3. Fixer la fenêtre, le seuil d'importance et le traitement des heures inconnues (section 8).
4. Valider la liste des devises sans pays (XAU, XAG) et la règle de couverture (section 6).
5. Trancher la couverture déclarée (section 9 bis) : période minimale, devises exigées, compte nul sur un jour
   couvert, codes d'erreur MT5.
6. Autoriser, plus tard et séparément, le test en démo de l'export par le gardien (jalon 1.8). Aucune connexion ni
   aucun achat ne découle de cette proposition.
