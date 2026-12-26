# ADR 0046 — Calendrier officiel intérimaire pour EURUSD (piste 2)

Statut : **proposée** le 2026-12-17. Le propriétaire a donné son accord de principe (« CAL-ADR : OUI pour la solution
intérimaire officielle EURUSD, sous réserve des précisions de couverture », texte du 2026-12-17 à 21:42, SHA-256
`bcef55edff8b8709b9905e3dd30f377fbcd42e39c3da14fa693a74ddae057087`). Ce texte reprend le projet v1 du chantier 5
(SHA-256 `8dcee35d52e05d4db5d41127f608a0337deec42dfe14259334c6a32bf815f5c7`) et y intègre ces précisions. Sa fusion
par le propriétaire vaut adoption.

Complète les ADR 0008 et 0023 (documents signés), 0010 et 0034 (provenance), 0022 (évolution des contrats), 0036
(précédent d'un nouveau document signé), 0038 (contrats des sources) et 0044 (racine de composition). Ne modifie pas
le contrat figé `CalendarEvent`.

## Contexte

- Le 2026-12-17 à 15:42, le propriétaire a retenu l'option (i) : une source de calendrier limitée au périmètre
  nécessaire, en commençant par EURUSD. Un calendrier absent ou invalide doit bloquer les entrées, jamais les sorties
  protectrices.
- À 21:42, il a fixé le cadre suivant :
  - provenance `EXTERNAL_HISTORICAL`, marquée explicitement `OFFICIAL_SCHEDULE` ;
  - vérification quotidienne signée ;
  - fraîcheur maximale de 24 heures ;
  - version trimestrielle de la liste ;
  - un document signé qui couvre la version de la liste et celle de la table d'importance ;
  - une couverture suffisante, y compris pour les publications importantes hors des quatre sources initiales et pour
    celles sans horaire précis ;
  - AC1-23 jamais déclaré entièrement qualifié par cette solution.
- État de `main` (ec447b1) :
  - `check_calendar` (`control/risk/rules.py`) ne lit que des `CalendarEvent` ponctuels. Une annonce refuse une entrée
    si `|time_utc - now| ≤ news_blackout_minutes` ;
  - `CalendarEvent` est figé, avec `source: Literal["MQL5_CALENDAR"]` et des identifiants MQL5 strictement positifs.
    Une liste officielle ne peut pas le remplir sans fausse provenance, ce qui est exclu ;
  - aucun producteur de `CalendarReading` n'existe ;
  - une capture fraîche dont la liste est vide passe la règle (`rules.py`, lignes 341 à 360) ;
  - `calendar_max_age_hours` vaut 24 ;
  - le calendrier ne figure que dans les contrôles d'entrée ;
  - AC1-23 dit, à la lettre : « Calendrier exporté par le gardien et ingéré chaque jour ».
- Précédent de provenance : les enregistrements officiels du gestionnaire de sources (`EconomicEvent`,
  `NormalizedProvenance`, ADR 0038) portent un `data_origin` externe, jamais XM, et restent `untrusted`.

## Décision

### 1. Provenance

La liste porte `data_origin = EXTERNAL_HISTORICAL` et `untrusted = True`. Chaque source déclarée porte un
`source_kind` :

- `OFFICIAL_SCHEDULE` : calendrier publié par un producteur public (administration, banque centrale, office
  statistique) ;
- `PUBLISHER_SCHEDULE` : calendrier publié par un éditeur privé de son propre indice (§ 6). Il n'est jamais marqué
  `OFFICIAL_SCHEDULE`.

Aucune valeur n'est ajoutée à `DataOrigin`. La liste n'entre dans aucun contrat de la chaîne d'exécution : elle ne sert
qu'à refuser des entrées. Aucune donnée de cette liste n'est présentée comme une mesure XM.

### 2. Contrats nouveaux, version 1, dans `core/contracts/market.py`

`CalendarEvent` reste inchangé. Trois modèles sont ajoutés, avec leurs tests de contrat et l'export des schémas
(`scripts/export_schemas.py`).

**`ScheduledRelease`**, une publication programmée :

| Champ | Contenu |
| --- | --- |
| `release_key` | `Slug` stable et unique dans la liste, par exemple `bls.cpi.2027-01` |
| `category` | une catégorie de la liste fermée du § 5 |
| `producer` | un producteur de la liste fermée du § 5 |
| `region`, `currency` | `US` et `USD`, `EA` et `EUR`, ou `DE` et `EUR` |
| `name` | libellé court |
| `importance` | `LOW`, `MODERATE` ou `HIGH`, égale à celle de la table d'importance pour la catégorie |
| `time_precision` | `EXACT`, `RANGE` ou `DAY` (§ 7) |
| `local_date`, `local_start`, `local_end`, `time_zone` | la date et les heures telles que publiées, dans le fuseau IANA de l'éditeur déclaré par sa source |
| `window_start_utc`, `window_end_utc` | la fenêtre en UTC (`UtcDatetime`) |

Le contrat exige :
- `window_start_utc ≤ window_end_utc` ;
- en `EXACT`, une heure seule et une fenêtre de durée nulle ;
- en `RANGE`, deux heures, `local_start < local_end` ;
- en `DAY`, aucune heure et une fenêtre d'un jour civil dans le fuseau de l'éditeur (§ 7).

La concordance entre les heures locales et l'UTC est vérifiée par le producteur (§ 8), avec `tzdata` épinglé.

**`ScheduledReleaseList`**, la liste :

| Champ | Contenu |
| --- | --- |
| `list_id`, `version` | `uuid7` et numéro de version ; toute correction crée une nouvelle version |
| `valid_from`, `valid_until` | `UtcDatetime` ; au plus 93 jours civils, soit un trimestre |
| `currencies` | devises couvertes : EUR et USD pour EURUSD |
| `importance_table_version`, `importance_table_sha256` | la table d'importance appliquée |
| `sources` | par producteur : `source_kind`, fuseau IANA de l'éditeur, titre du document, date de publication, date de lecture par le propriétaire, mention des droits |
| `coverage` | chaque catégorie de la liste fermée, une fois exactement, avec `COVERED` ou `RESIDUAL_RISK` |
| `releases` | les publications |
| `data_origin`, `untrusted` | `EXTERNAL_HISTORICAL`, `True` (§ 1) |

Le contrat exige :
- clés uniques ;
- chaque fenêtre dans [`valid_from`, `valid_until`] ;
- chaque devise dans `currencies` ;
- chaque producteur dans `sources`, avec une mention des droits non vide et un fuseau IANA connu ;
- le `time_zone` de chaque publication égal au fuseau déclaré par sa source ;
- aucune publication dans une catégorie `RESIDUAL_RISK` ;
- `UNSCHEDULED_STATEMENTS` toujours en `RESIDUAL_RISK`.

Une liste vide de publications sur une période couverte est valable : c'est la couverture déclarée, et non la
présence d'événements, qui fait la validité.

**`CalendarVerification`**, un document signé par une clé `owner-*`, transporté dans une `SignedEnvelope`, comme la
décision de statut de l'ADR 0036. Il porte :
- `verification_id` (`uuid7`) ;
- `verified_at`, l'instant de la vérification déclaré par le propriétaire ;
- `list_id`, `list_version`, `list_sha256` ;
- `importance_table_version`, `importance_table_sha256` ;
- `producers_checked`, égal à l'ensemble des producteurs de la liste ;
- une déclaration fixe : « J'ai vérifié ce jour cette version de la liste contre les pages des producteurs, et
  j'accepte les risques résiduels qu'elle déclare. »

Le document signé couvre donc, chaque jour, la version de la liste, celle de la table d'importance et les risques
résiduels déclarés dans la liste (§ 5). `SignedDocumentType` admet `CalendarVerification`, avec le rôle `owner`.
`SignedEnvelope` monte en version 3 ; le format signé ne change pas (`envelope_version` reste 1). `KNOWN_SIGNED_VERSIONS`
reçoit `CalendarVerification: {1}`. La table `SIGNABLE` de la CLI reçoit le nouveau type : le propriétaire signe sur
son poste avec `traderia doc sign`, jamais sur le VPS.

### 3. Vérification quotidienne : document signé, sans migration

- Chaque jour de trading, le propriétaire vérifie la liste contre les pages des producteurs, puis signe un
  `CalendarVerification`. Aucune table ni aucune migration ne sont créées : l'enveloppe est déposée dans un dossier de
  documents signés désigné par le runbook (`docs/runbook/calendrier.md`).
- `CalendarReading.captured_at` reçoit `verified_at`. La règle existante (`calendar_max_age_hours` = 24) s'applique
  sans relâchement.
- Le producteur applique aussi la borne de 24 heures, indépendamment du réglage : au-delà, il ne publie rien.
- Rapport à l'ADR 0023 : l'horloge du VPS reste le seul juge de « maintenant ». `verified_at` ne sert qu'à ouvrir une
  fenêtre d'au plus 24 heures, jamais à la prolonger. Une date postérieure à `now` (tolérance d'horloge comprise) est
  refusée.
- Un report de publication, par exemple lors d'une fermeture administrative, n'est capté que par cette vérification.
  Il donne une nouvelle version de la liste, puis une nouvelle signature.

### 4. Aucune capture sans validité ni vérification

Une capture fraîche dont la liste est vide passe la règle. Le producteur ne publie donc **aucune capture**, et rend
`None` avec un motif typé, dans les cas suivants :

- un fichier est absent ;
- un schéma est invalide ;
- l'empreinte SHA-256 de la liste ou de la table diffère de celle signée ;
- une conversion UTC est discordante ;
- la vraisemblance échoue ;
- `now` est hors de [`valid_from`, `valid_until`] ;
- aucune vérification n'est signée ;
- la signature est invalide ;
- la vérification date de plus de 24 heures, ou de l'avenir ;
- la vérification ne vise pas cette version de la liste ou de la table.

Sans capture, `RiskReadings.calendar` vaut `None` et l'entrée est refusée. Le producteur ne capture que ses propres
erreurs typées. Toute autre exception remonte, et l'entrée est refusée (test exigé, § 11).

### 5. Couverture par catégorie

Liste fermée des catégories. Le statut ci-dessous est celui de la version 1 ; la liste le déclare dans `coverage`, et
la signature quotidienne l'engage. Le seuil reste `news_min_importance` = MODERATE : HIGH et MODERATE bloquent les
entrées.

**Table d'importance, version 1.** Les onze premières lignes sont celles de la fiche CAL v1, § 1 (SHA-256
`0346ca5c7adfa5837dfd18813fda7972d7829bd03dc9055211c147bbf6ff731e`). Les suivantes répondent à la demande de
couverture du 2026-12-17 à 21:42 ; elles sont toutes au
niveau MODERATE, donc bloquantes.

| Catégorie | Producteur | Importance | Statut v1 |
| --- | --- | --- | --- |
| `US_EMPLOYMENT` (emplois non agricoles, chômage, salaires) | BLS | HIGH | Couvert |
| `US_CPI` | BLS | HIGH | Couvert |
| `US_PPI` | BLS | MODERATE | Couvert |
| `FOMC_DECISION` (communiqué ; conférence de presse) | FED | HIGH | Couvert |
| `FOMC_MINUTES` | FED | MODERATE | Couvert |
| `FED_CHAIR_TESTIMONY` (audition semestrielle) | FED | MODERATE | Couvert |
| `ECB_DECISION` (décision ; conférence de presse) | ECB | HIGH | Couvert |
| `ECB_ACCOUNT` (compte rendu de réunion) | ECB | MODERATE | Couvert |
| `EA_HICP_FLASH` | EUROSTAT | HIGH | Couvert |
| `EA_GDP_FLASH` | EUROSTAT | MODERATE | Couvert |
| `EA_UNEMPLOYMENT` | EUROSTAT | MODERATE | Couvert |
| `US_PCE` (revenus et dépenses, PCE) | BEA | MODERATE | Couvert |
| `US_GDP` (estimations du PIB) | BEA | MODERATE | Couvert |
| `US_RETAIL_SALES` | CENSUS | MODERATE | Couvert |
| `US_JOBLESS_CLAIMS` (inscriptions hebdomadaires) | DOL | MODERATE | Couvert |
| `DE_CPI_PRELIMINARY` | DESTATIS | MODERATE | Couvert si le propriétaire confirme les droits, sinon risque résiduel signé |
| `DE_GDP_FLASH` | DESTATIS | MODERATE | Couvert si le propriétaire confirme les droits, sinon risque résiduel signé |
| `US_ISM_MANUFACTURING`, `US_ISM_SERVICES` | ISM | MODERATE | Risque résiduel signé tant que les droits ne sont pas confirmés (§ 6) |
| `PMI_FLASH_US`, `PMI_FLASH_EA` | SPGLOBAL | MODERATE | Risque résiduel signé tant que les droits ne sont pas confirmés (§ 6) |
| `DE_IFO` | IFO | MODERATE | Risque résiduel signé tant que les droits ne sont pas confirmés (§ 6) |
| `DE_ZEW` | ZEW | MODERATE | Risque résiduel signé tant que les droits ne sont pas confirmés (§ 6) |
| `UNSCHEDULED_STATEMENTS` (déclarations non programmées de la Fed, de la BCE ou d'un gouvernement) | aucun | sans objet | Non couvert : risque résiduel signé, toujours |

Changer une importance, ajouter une catégorie ou en retirer une crée une nouvelle version de la table. Cette version
prend effet par la signature quotidienne qui la vise ; une catégorie nouvelle demande en plus une révision du contrat
(liste fermée).

### 6. Indices privés (ISM, PMI, Ifo, ZEW)

- On ne retient que la date et l'heure de publication, jamais les valeurs. Elles sont saisies à la main à partir du
  calendrier public de l'éditeur, avec `source_kind = PUBLISHER_SCHEDULE`.
- On ne passe une catégorie en « Couvert » que si le propriétaire confirme que les conditions d'utilisation de
  l'éditeur le permettent. La mention figure alors dans `sources`, et la liste passe à une nouvelle version.
- Sans cette confirmation, la catégorie reste `RESIDUAL_RISK`. La signature quotidienne de la liste vaut alors
  acceptation signée de ce risque.

### 7. Publications sans horaire précis

- `EXACT` : une heure publiée. La fenêtre a une durée nulle.
- `RANGE` : une plage publiée, par exemple une conférence de presse ou une publication échelonnée. La fenêtre
  s'étend à toute la plage.
- `DAY` : une date publiée sans heure. La fenêtre couvre tout le jour civil dans le fuseau de l'éditeur de la
  publication (fuseau IANA déclaré par sa source), de 00:00 à 24:00, converti en UTC. Le fuseau du VPS n'intervient
  jamais.

Fuseau inconnu : une source sans fuseau IANA reconnu par `tzdata`, ou une publication dont le fuseau diffère de
celui de sa source, rend la liste invalide. Il n'y a alors aucune capture, et les entrées sont refusées (§ 4). Aucune
fenêtre n'est devinée.

Pour les entrées, une publication refuse une entrée si `now` appartient à
[`window_start_utc - news_blackout_minutes`, `window_end_utc + news_blackout_minutes`]. Pour une publication `EXACT`,
cette règle est identique à la règle actuelle. Les sorties ne sont jamais bloquées (§ 10).

### 8. Producteur, dans `traderia.collect.calendar` (chantier 5)

- Il charge `config/calendar/eurusd-official.yaml` (la liste) et `config/calendar/importance-eurusd.yaml` (la table).
  Ces fichiers ne contiennent aucun secret. La liste est saisie à la main, à partir des pages des producteurs lues par
  le propriétaire.
- Aucune récupération par le réseau, aucun téléchargement, aucune lecture de page par le code. Aucune lecture effective
  d'EURUSD.
- Il vérifie :
  - les schémas des deux fichiers ;
  - les empreintes SHA-256 contre celles du document signé ;
  - pour chaque publication, la conversion des heures locales en UTC (`zoneinfo`, `tzdata` déclaré en dépendance
    directe et épinglé, pour un résultat identique sous Windows et sous Linux) ;
  - l'importance de chaque publication contre la table ;
  - la vraisemblance : pour chaque mois civil entièrement compris dans la validité, au moins une publication en
    `US_EMPLOYMENT`, en `US_CPI` et en `EA_HICP_FLASH`, si ces catégories sont couvertes ;
  - la signature du `CalendarVerification` (`open_envelope`, clés publiques du propriétaire) et son âge (§ 3).
- Il n'importe pas `control` (contrat d'import existant). Il rend une liste validée avec son instant de vérification,
  ou `None` avec un motif typé, journalisé sans aucun contenu externe.
- La racine de composition (ADR 0044), qui implémente `ControlFactsPort`, passe ce résultat à la fonction du § 9.
- Les jeux de test restent dans `tests/`, en `SIMULATED` ou dans des fichiers de test explicitement fictifs.

### 9. Lecture par `control.risk` (chantier 1), sans changement de comportement

- Une fonction pure de `control.risk` reçoit la liste validée, `verified_at`, `now` et `news_blackout_minutes`. Elle
  rend un `CalendarReading` ou `None`.
- Elle rend `None` si [`now - news_blackout_minutes`, `now + news_blackout_minutes`] sort de la validité de la liste.
- `CalendarReading.captured_at` = `verified_at`.
- `CalendarReading.events` contient des fenêtres en lecture seule (devise, importance, début UTC, fin UTC).
  - Une publication y entre avec sa fenêtre.
  - Un `CalendarEvent` MQL5 y entre avec une fenêtre de durée nulle sur `time_utc`.
- `check_calendar` garde un comportement identique pour un `CalendarEvent` existant : il l'accepte encore tel quel.
  Les fenêtres `RANGE` et `DAY` sont la règle prudente approuvée par CAL-ADR (§ 7).
- Aucun test existant ne change. Tout test existant touché est soumis à la coordination avec son diff, avant le
  commit (V22).
- Cette adaptation est un changement de règle de contrôle, couvert par l'accord du propriétaire sur cette ADR. Le
  chantier 1 l'écrit, tests d'abord.

### 10. Sorties protectrices

Le calendrier ne figure que dans les contrôles d'entrée (`_entry_checks`). Fermetures, réductions, arrêt d'urgence,
gardien et stop manquant ne le lisent jamais. Aucune fermeture n'est forcée à cause du calendrier.

### 11. AC1-23

La piste 2 ne satisfait pas la lettre d'AC1-23 (export par le gardien, ingestion quotidienne). Elle en satisfait
l'exigence de contrôle : un calendrier absent, périmé, invalide ou non vérifié refuse les entrées et laisse les sorties
libres. AC1-23 est noté « **intérimaire, piste 2** » et n'est jamais déclaré « qualifié » par elle. Sa qualification
reste liée à la piste 1.

### 12. Fin de l'intérim

La piste 1 (export du calendrier MQL5 par un programme tenu par le chantier 1, ingestion par le chantier 5, conversion
par le décalage mesuré du serveur après D3) remplace la piste 2 sur décision du propriétaire. La piste 2 devient alors
un recoupement. Le traitement d'un désaccord entre les deux pistes fera l'objet d'une ADR ultérieure.

### Amendement 1 (2026-12-20) : catégories à couvrir et horizon de détention

Statut : **accepté par le propriétaire** le 2026-12-20 à 14:04 UTC (« CAL-AM : OUI aux deux règles proposées »), sur
le projet v1.2 du chantier 5 (SHA-256 `7553e4e7f39a99610660442f1a019bb237bfb2bde96ea95c9be85ee8fab68535`). Sa fusion
vaut adoption. Il ne change aucun comportement de sortie (§ 10 inchangé) et ne lève aucune protection. Le code vient
ensuite, tests d'abord.

#### A1. Catégories qui doivent être couvertes (complète les § 4, 5 et 6)

1. `RESIDUAL_RISK` n'est admis que pour les catégories suivantes, qui sont celles que le § 5 prévoit ainsi :
   - `DE_CPI_PRELIMINARY` et `DE_GDP_FLASH` (Destatis), tant que le propriétaire n'a pas confirmé les droits ;
   - `US_ISM_MANUFACTURING`, `US_ISM_SERVICES` (ISM), `PMI_FLASH_US`, `PMI_FLASH_EA` (S&P Global), `DE_IFO` (Ifo) et
     `DE_ZEW` (ZEW), tant que les droits ne sont pas confirmés (§ 6) ;
   - `UNSCHEDULED_STATEMENTS`, toujours.
2. Toute autre catégorie de la liste fermée doit être déclarée `COVERED`. Cela vaut notamment pour `US_EMPLOYMENT`,
   `US_CPI`, `US_PPI`, `FOMC_DECISION`, `FOMC_MINUTES`, `FED_CHAIR_TESTIMONY`, `ECB_DECISION`, `ECB_ACCOUNT`,
   `EA_HICP_FLASH`, `EA_GDP_FLASH`, `EA_UNEMPLOYMENT`, `US_PCE`, `US_GDP`, `US_RETAIL_SALES` et `US_JOBLESS_CLAIMS`.
   Sinon, la liste est refusée : **aucune capture**, et les entrées sont refusées (§ 4). Le nouveau motif typé est
   `COVERAGE_INSUFFICIENT`.
3. Le contrôle est fait par le producteur (`collect/calendar`), pas par le contrat. Le contrat `ScheduledReleaseList`
   v1 reste inchangé : resserrer son validateur après son gel demanderait une montée de version (ADR 0022).
4. Conséquence sur la vraisemblance du § 8 : les trois catégories qu'elle vérifie (`US_EMPLOYMENT`, `US_CPI`,
   `EA_HICP_FLASH`) sont désormais toujours couvertes. Elle s'applique donc à toute liste acceptée.
5. La liste des catégories admises en `RESIDUAL_RISK` ne change que par un nouvel amendement de cette ADR. Une
   confirmation de droits par le propriétaire fait passer une catégorie à `COVERED`, par une nouvelle version de la
   liste, sans amendement.

#### A2. La liste doit couvrir la détention possible (complète les § 7 et 9)

**Ce que les règles approuvées imposent**, d'après `control/risk/rules.py` et `HoldingRules` sur `main` :

- **`max_holding_days` renseigné.** L'échéance est `opened_at + max_holding_days` jours **calendaires**
  (`holding_deadline`, `timedelta(days=…)`, `rules.py` l. 551), week-ends et jours fériés compris. À cette
  échéance, la gestion émet une fermeture `HOLDING_RULE`. Les mandats de démo d'exemple fixent 10 jours. Le modèle
  admet 0 (`ge=0`) : la position est alors fermée dès le passage suivant de la gestion.
- **Sans détention le week-end** (`weekend_positions_allowed = false`). `weekend_close_reason` force la fermeture
  de toute position à l'heure limite du vendredi (`friday_cutoff_utc_minute`, en UTC, H-XM-SESSION-FRI-CUTOFF). Si
  cette heure ou le décalage du serveur est inconnu, la fermeture intervient dès le vendredi 00:00 UTC.
  `check_weekend` refuse en plus `SWING` et `POSITION`, et toute entrée après l'heure limite du vendredi.
- **Aucune autre borne.** Rien ne ferme une position `SCALP` ou `INTRADAY` au bout de 24 heures. Aucune stratégie
  ne déclare de durée chiffrée : `mean_reversion` et `trend_breakout` déclarent seulement l'horizon `INTRADAY`.
  Une position ouverte le lundi peut donc vivre jusqu'à la fermeture du vendredi.

**Règle.** Soit `required_coverage_hours` la durée, en heures, pendant laquelle une position ouverte maintenant peut
rester ouverte au plus selon les règles ci-dessus :

- sans détention le week-end : les heures entre `now` et la prochaine fermeture forcée du week-end. Elles se
  calculent avec les mêmes réglages et le même décalage du serveur que `weekend_close_reason` (heure limite du
  vendredi si elle et le décalage sont connus, sinon vendredi 00:00 UTC) ;
- avec `max_holding_days` : 24 × `max_holding_days` heures. Si les deux bornes existent, on prend la plus petite ;
- avec `max_holding_days` = 0 : `required_coverage_hours` = 0, et la fenêtre se réduit à ± `news_blackout_minutes`
  autour de `now`. C'est cohérent avec la fermeture immédiate par la gestion ;
- détention le week-end permise et aucun `max_holding_days` : `required_coverage_hours` est **inconnu**.

Une entrée est refusée si l'intervalle [`now - news_blackout_minutes` minutes,
`now + required_coverage_hours` heures `+ news_blackout_minutes` minutes] n'est pas compris dans la couverture de la
liste, qui va de `valid_from` à `covered_until`. Elle est aussi refusée si `required_coverage_hours` est inconnu.

**Fraîcheur et couverture : deux contrôles distincts.**

- **Fraîcheur.** `calendar_max_age_hours` continue de s'appliquer à `CalendarReading.captured_at`. Pour la
  piste 2, `captured_at` = `verified_at`, l'instant de la dernière vérification quotidienne signée par le
  propriétaire (§ 3 et 9). Ce n'est ni la date d'import ni l'âge de la liste. Une liste valable trois mois reste donc
  fraîche tant qu'une vérification de moins de 24 heures la vise. Sans vérification récente, l'entrée est refusée
  comme périmée.
- **Couverture.** `covered_until` = `valid_until` de la liste validée. Ce contrôle est indépendant de la fraîcheur.

**Où se fait le contrôle.** Par `control.risk` (chantier 1), dans la fonction pure du § 9 et dans `check_calendar`,
avec les tests d'abord.

- `CalendarReading` et `RiskContext` sont des structures internes de `control.risk`, pas des contrats figés. Elles
  reçoivent `covered_until` :
  - c'est un champ **obligatoire**, un instant UTC à fuseau explicite, ou `None` pour un `CalendarEvent` MQL5 de la
    piste 1 ;
  - il est obligatoire pour la même raison que `RegisterFacts.mandate_expired` : un oubli d'assemblage échoue à la
    construction au lieu de laisser passer une entrée ;
  - il est comparé à `ctx.now`, l'horloge injectée, avec le blackout aux deux bouts.
- `required_coverage_hours` se calcule depuis `Mandate.holding` et `TradeIntent.horizon`, qui existent déjà, ainsi
  que depuis les réglages et le décalage du serveur déjà lus pour le week-end.
- Le refus reste sous la règle `risk.market.calendar` (`RULE_CALENDAR`), avec un détail distinct : « liste du
  calendrier hors de la détention possible » ou « détention possible inconnue ». Aucune règle nouvelle n'est créée,
  ce qui évite toute propagation aux registres de décision et à l'interface.
- Pour un `CalendarEvent` existant (piste 1), le comportement est identique.
- Les tests existants que ce code touchera sont soumis, diff à l'appui, à une relecture avant le commit. Le chantier 1
  les a repérés : `test_risk_engine`, `test_risk_assemble`, les supports `control_service_support` et
  `control_path_support`, et le test d'intégration de la recette verticale.
- C'est un changement de règle de contrôle. Cet amendement le couvre une fois adopté.

**Ce que le calendrier ne fait jamais.** Les sorties ne sont jamais bloquées, et le calendrier ne **ferme** jamais une
position. Aucune sortie, aucune gestion, aucun arrêt d'urgence ne le lit (§ 10 inchangé, vérifié sur `main`). Il n'a
aucun lien avec le `CycleCalendar` des registres.

**Conséquences pour le propriétaire.**

- **Sans détention le week-end**, la liste doit couvrir au moins jusqu'à la fermeture du vendredi suivant. Une
  liste qui expire un mercredi refuse donc les entrées dès le lundi qui précède.
- **Avec `max_holding_days` = 10**, la borne retenue est la plus petite des deux : avec la fermeture du week-end
  active, c'est au plus le vendredi suivant. Si la détention le week-end est permise, les entrées sont refusées
  pendant les 240 dernières heures de la liste. Le propriétaire signe alors la version suivante au moins
  `max_holding_days` jours calendaires avant `valid_until`. Le runbook `docs/runbook/calendrier.md` le dira.
- **Détention le week-end permise sans `max_holding_days`** : `required_coverage_hours` est inconnu, et **toute
  entrée est refusée**, quel que soit l'horizon. La seule façon d'en sortir est de fixer `max_holding_days` dans le
  mandat signé.

**Questions tranchées par l'adoption.** Sans détention le week-end et sans `max_holding_days`, la couverture exigée
va jusqu'à la prochaine fermeture forcée du week-end, la détention réellement possible ; l'hypothèse d'une borne de
24 heures est écartée. Détention le week-end permise et sans `max_holding_days`, toute entrée est refusée.

**Ordre de travail.** Chantier 5 : `COVERAGE_INSUFFICIENT` dans le producteur, tests d'abord, puis le runbook.
Chantier 1 : lecture par `control.risk`, horizon compris, tests d'abord (protection financière). Aucune migration,
aucune dépendance nouvelle, aucun contrat figé changé, aucun type ajouté dans `core/contracts`.

### Amendement 2 (2026-12-23) : durée de détention et fermeture du vendredi quand l'heure du serveur est en doute

Statut : **approuvé** le 2026-12-23, décision du propriétaire du même jour. Documentation seule : le code vient ensuite,
essais rouges d'abord. Complète l'amendement 1, dont le § A2 décrit la durée de détention et la fermeture du week-end.

#### Contexte

- L'heure du serveur se convertit en UTC avec un écart **mesuré**, confirmé par deux mesures concordantes. Sans écart
  confirmé, l'heure est **en doute** : rien n'est converti ni deviné.
- **Préalables.** Sur `main`, une seule heure d'ouverture refusée retient toutes les sorties, arrêt demandé compris,
  et une heure plus ancienne que la première mesure peut être convertie avec une heure d'erreur. La branche
  `lot1/sorties-heure-refusee` (`a76d9700`) corrige le premier défaut, la branche `lot1/heure-serveur-par-compte` le
  second. Ce qui suit décrit l'état **avec** les deux.
- Une phrase du § A2 est remplacée : « Si cette heure ou le décalage du serveur est inconnu, la fermeture intervient
  dès le vendredi 00:00 UTC. » Elle reste vraie pour une heure limite inconnue. Pour un décalage en doute, A4
  s'applique.
- **Durée.** Un mandat peut fixer `max_holding_days`. Si l'heure d'ouverture d'une position est refusée, sa durée
  n'est plus suivie : alerte critique, mais aucune fermeture. Le retard n'a pas de limite.
- **Vendredi.** Sans détention permise le week-end, toutes les positions sont fermées à la première seconde de doute.
  Or l'heure est en doute après chaque démarrage : un simple redémarrage le vendredi fermerait tout, sans retour.

**Début d'un doute.** Le premier de ces instants : le démarrage du service ; la première mesure discordante ; 15
minutes après la dernière mesure retenue. Jamais l'instant où le programme le remarque. **Fin d'un doute** : un écart
confirmé par deux mesures concordantes, à 60 secondes au moins et 15 minutes au plus l'une de l'autre. Une seule
mesure ne suffit pas, même récente.

#### A3. Durée maximale de détention

S'applique seulement si le mandat fixe `max_holding_days`, et seulement aux positions ouvertes par le programme.

**1. D'où part la durée.** Le premier de ces cas qui s'applique :

| Cas | Départ de la durée | Erreur possible |
| --- | --- | --- |
| a. L'heure d'ouverture se convertit, ou la base la contient déjà : relevé du compte, ou transaction d'ouverture | cette heure | aucune |
| b. Sinon, l'ordre signé qui a ouvert la position est retrouvé, sans ambiguïté | l'heure UTC de cet ordre | fermeture en avance ; jamais en retard si l'horloge du poste est juste |
| c. Ni l'un ni l'autre | aucun : la durée n'est **plus suivie** | voir le point 3 |

Dans le cas a, le relevé se compare par le ticket, seul numéro qu'il garde, et la transaction par l'identifiant de la
position. Si le ticket a changé, le relevé n'est pas retrouvé, et l'on passe à la transaction, puis au cas b.

Après un redémarrage, l'heure d'une position plus ancienne que la première mesure reste refusée, même quand l'écart
est confirmé. Le cas b sera donc courant s'il n'existe aucun relevé.

**Lien entre la position et l'ordre.** Il passe par le commentaire de l'ordre, lu sur la position ou, à défaut, sur la
transaction d'ouverture du courtier qui porte le même identifiant de position, puis comparé aux commandes du compte en
base. Le ticket seul ne suffit jamais, car il peut changer. Si le courtier efface ou coupe ce commentaire, ou si deux
commandes correspondent, l'ordre n'est pas retrouvé. **Le cas c peut donc toucher une position normale.** La façon
dont XM garde ce commentaire se mesure avant tout emploi sur un compte XM.

**2. Avance du cas b.** On retient toujours l'heure de l'ordre. Pour un ordre au marché, l'avance est d'environ **5
minutes**, durée de vie maximale d'une commande, plus son délai d'exécution. Un ordre en attente peut attendre 31
jours : **la position peut être fermée dès qu'elle s'ouvre.** Un relevé plus récent, sans la position, ne raccourcit
pas cette avance : il ne garde pas les ordres en attente, et la liste des positions peut être vide juste après une
connexion (`H-XM-POSITIONS-SYNC`). Il n'y a pas de retard si l'horloge du poste est juste.

**3. Retard limité du cas c.** La position est fermée sous le motif `HOLDING_RULE` au plus **15 minutes** après la
perte du suivi (`HOLDING_UNTRACKED_MAX_MINUTES = 15`). C'est une fermeture nouvelle.
- La perte de suivi commence au premier passage où les cas a et b échouent. Cet instant est écrit une seule fois en
  base, **par identifiant de position**, et ne bouge plus. Un redémarrage ne le remet pas à zéro. S'il est illisible,
  non écrit ou incohérent (voir A4, point 4), il n'y a aucun délai.
- Juste avant d'inscrire la fermeture, les cas a et b sont relus. Elle n'est inscrite que s'ils échouent encore. Si
  l'heure redevient connue avant la limite, la durée exacte reprend.
- Avec `max_holding_days = 0`, la fermeture est due aussitôt, sans lire aucune heure.

**4. Alertes.**
- Cas b : avertissement, avec l'heure de l'ordre retenue.
- Cas c : alerte **critique** dès la perte du suivi, avec le ticket et l'heure de fermeture prévue, répétée toutes les
  5 minutes, puis à la fin. L'écran affiche « Durée non suivie, fermeture prévue à HH:MM UTC ».

**5. Sans effet ailleurs.** L'arrêt demandé, l'arrêt d'urgence et la fermeture du week-end ne lisent aucun de ces cas.
Un défaut ici ne les retient pas, ne les retarde pas et ne les annule pas. Une durée non suivie n'autorise aucune
entrée.

#### A4. Fermeture du vendredi

S'applique seulement si le mandat interdit la détention le week-end. « Vendredi » s'entend en UTC.

**1. Entrées.** Refusées dès la première seconde de doute, jusqu'à ce que l'écart soit confirmé.

**2. Fermeture.** Dans le doute, toutes les positions du programme sont fermées au **premier** de ces instants :
- **5 minutes** après le début du doute (`FRIDAY_DOUBT_MAX_MINUTES = 5`) ;
- dès que les doutes de ce vendredi totalisent **15 minutes** (`FRIDAY_DOUBT_TOTAL_MINUTES = 15`) ; tout nouveau doute
  du même vendredi ferme alors aussitôt ;
- à l'heure limite du vendredi, et **jamais après 18:00 UTC** (`FRIDAY_DOUBT_LATEST_UTC = 18:00`), même si le réglage
  de l'heure limite est plus tardif. Un doute né après cet instant ferme aussitôt.

Une position apparue pendant le doute n'a pas de délai propre : elle suit le doute en cours.

**3. Redémarrages.** Le début et la fin de chaque doute, ainsi que la dernière mesure retenue, sont gardés en base. Le
début est écrit avant toute autre action.
- Doute déjà ouvert en base : le délai **continue** depuis son début, temps d'arrêt compris. Redémarrer ne le remet
  jamais à zéro.
- Aucun doute ouvert, car l'écart était confirmé avant l'arrêt : si le service repart moins de 15 minutes après la
  dernière mesure retenue, un nouveau doute commence à ce démarrage. Sinon, le doute a commencé 15 minutes après cette
  mesure, pendant l'arrêt.
- Aucune trace en base, par exemple au tout premier démarrage : aucun délai.
- Écart confirmé, puis panne avant que la fin du doute soit écrite : le doute paraît encore ouvert, et la fermeture
  vient plus tôt.
- Conséquence : un service arrêté le jeudi soir avec une position ouverte, puis relancé le vendredi, ferme tout au
  démarrage.
- Démarrages répétés avec, chaque fois, une courte confirmation : la limite totale de 15 minutes s'applique.
- Doute commencé le jeudi : il compte depuis son vrai début. S'il a déjà 5 minutes le vendredi à 00:00 UTC, la
  fermeture est immédiate.

**4. Mémoire absente.** Si ces instants ne peuvent être ni lus ni écrits, ou sont incohérents (début dans le futur ou
recul de l'horloge, au-delà de 2 secondes), il n'y a **aucun délai**. Si la base était indisponible et revient pendant
un doute, la fermeture est inscrite aussitôt.

**5. Inchangé.** Heure limite inconnue : fermeture dès le vendredi 00:00 UTC. **Hors du doute** : fermeture à l'heure
limite réglée, 18:00 UTC par défaut, réglable de 12:00 à 20:00. Samedi et dimanche : fermeture due. Une fermeture
inscrite n'est jamais retirée, même si l'heure revient. La couverture du calendrier (§ A2) ne change pas.

**6. Alerte.** Dès le début du doute, un avertissement donne l'heure de fermeture prévue. La fermeture est journalisée
avec son motif : délai, total, heure limite ou mémoire absente.

##### Exemples, un vendredi, heure limite 18:00 UTC

| Situation | Effet |
| --- | --- |
| Démarrage à 10:00 après un arrêt bref, écart confirmé à 10:02 | aucune fermeture ; entrées refusées pendant 2 minutes |
| Doute à 10:00, redémarrages à 10:01 et à 10:03, aucune confirmation | fermeture à 10:05 |
| Doute à 10:00, service arrêté de 10:01 à 10:20 | fermeture au redémarrage de 10:20 |
| Écart confirmé, dernière mesure à 10:00, service arrêté de 10:01 à 10:40 | fermeture au redémarrage de 10:40 |
| Quatre doutes de 4 minutes chacun, séparés par une confirmation | fermeture à la 3e minute du quatrième |
| Doute à 17:58 | fermeture à 18:00 |

La fermeture est inscrite au premier passage de la boucle à partir de l'instant indiqué, pas à la seconde exacte.

#### Ce que ces règles ne garantissent pas

- **Décider n'est pas exécuter.** Une fermeture inscrite demande encore une connexion et un marché ouvert. En
  simulation, elle demande aussi un prix vivant. Elle reste due et part dès que possible. D'ici là, seul le stop posé
  chez le courtier protège la position.
- **Week-end traversé.** Si le service s'arrête avant d'inscrire la fermeture et ne repart que le lundi, cette règle
  ne ferme plus rien : la position a passé le week-end avec son seul stop. Une règle pour ce cas serait à proposer à
  part.
- **Arrêt d'urgence.** Aujourd'hui, il refuse les entrées, mais le service n'émet encore aucune fermeture sous ce
  motif.
- **Base indisponible.** Aucune fermeture ne peut être inscrite, comme aujourd'hui : alerte critique, entrées
  refusées.
- **Mandat absent, multiple ou illisible.** Ni A3 ni A4 ne décide rien : alerte critique. L'arrêt demandé, lui, ferme.
- **Alertes.** Aujourd'hui, une alerte critique est une ligne de journal ; rien ne l'envoie au propriétaire. Cet
  amendement exige l'alerte dans le journal et à l'écran. Un envoi serait à proposer à part.
- **Entrées bloquées plus longtemps que le doute.** Après un redémarrage, une position dont l'heure reste refusée
  empêche tout nouveau relevé du compte : aucune entrée n'est possible tant qu'elle est ouverte, jusqu'à 10 jours avec
  les mandats d'exemple. D'anciennes transactions peuvent avoir le même effet, sans position ouverte. C'est prudent ;
  en sortir demanderait une décision à part.
- **Fermetures inutiles.** Un marché très calme, une connexion lente au démarrage ou une coupure de plus de 20 minutes
  environ peuvent tout fermer un vendredi. Un redémarrage ordinaire demanderait un peu plus d'une minute : calculé,
  pas mesuré chez XM.
- **18:00 UTC est une hypothèse** (`H-XM-SESSION-FRI-CUTOFF`). Un vendredi férié ou une clôture avancée, comme les
  25/12 et 01/01, ne sont pas couverts. Ces deux points se règlent **avant** le premier ordre en démo XM.

#### Portée et réalisation

- Simulation d'abord. La mesure de l'écart n'est encore appelée par aucun service, et la session simulée a toujours un
  écart nul : seuls les essais montreront un doute, tant que cette étape n'est pas construite. L'emploi sur un compte
  XM demande un accord distinct. Le mode réel reste verrouillé.
- Aucun stop élargi, aucune limite de perte relevée, aucune entrée permise dans le doute. **Assouplissement
  voulu :** un doute levé à temps ne ferme plus rien, et la position peut rester jusqu'à l'heure limite. Aujourd'hui, elle
  serait fermée à la première seconde.
- Les quatre nombres sont des plafonds écrits dans `control/risk`. Un réglage ne peut que les réduire.
- Garder ces instants en base demande une **migration**, soumise à part. Elle porte aussi le droit de lecture dont
  l'écran a besoin. Tant qu'elle n'est pas appliquée, A3-c et A4 ferment sans délai.
- Aucun contrat figé ne change. Tout essai existant à modifier est soumis au propriétaire par son diff exact.
- Rien n'est fusionné avant la fin de l'essai simulé.

#### Essais exigés, en échec d'abord

1. **A3** : cas a, b et c ; commentaire effacé, coupé, ou deux commandes qui correspondent ; ordre en attente, y
   compris quand un relevé plus récent ne montre aucune position ; ticket changé, dans chacun des cas a, b et c ;
   `max_holding_days = 0` ; aucune fermeture à 14 min 59 s, fermeture à 15 minutes ; retour de l'heure avant la limite
   ; cas a et b relus avant de fermer ; alerte au début, répétée et à la fin ; redémarrage pendant le cas c ; mémoire
   illisible.
2. **A3 sans effet ailleurs** : l'arrêt demandé et le week-end ferment alors que le calcul de durée échoue. Un arrêt
   d'urgence actif le reste et refuse les entrées, pendant un doute comme après sa fin. Dès que l'arrêt d'urgence émet
   ses fermetures, elles partent aussi alors que ce calcul échoue : essai exigé avant tout ordre en démo XM.
3. **A4** : entrée refusée à la première seconde ; aucune fermeture à 4 min 59 s, fermeture à 5 minutes ; total à 14
   min 59 s puis 15 minutes ; une seule mesure ou un échantillon récent ne suffit pas ; doute à 17:58, doute né après
   18:00, réglage à 19:00 ; position apparue pendant le doute ; mandat absent.
4. **Redémarrages et mémoire** : chaque ligne des exemples ; dix redémarrages rapprochés ; premier démarrage sans
   aucune trace ; panne avant l'écriture de la fin d'un doute ; doute venu du jeudi ; mémoire illisible, non écrite ou
   dans le futur ; recul d'horloge de 1 seconde puis de 3 secondes ; base de retour pendant le doute ; arrêts de moins
   de 15 minutes, de 15 à 20 minutes, puis de plus de 20 minutes ; redémarrage le lundi, pour fixer la limite dite
   plus haut.
5. **Réglages** : augmenter un des quatre nombres est refusé.
6. Une fermeture inscrite reste due après le retour de l'heure. Aucune position d'un autre programme n'est fermée.
7. **En CI sur PostgreSQL** : écriture, relecture après redémarrage et droits.

##### Précision du 2026-12-24, approuvée par le propriétaire

Le doute commence dès que l'une des deux horloges du poste, celle de l'heure ou celle qui ne recule jamais, a compté 15
minutes depuis la dernière mesure retenue. La seconde ne peut que raccourcir l'attente, jamais l'allonger.

## Critères de réalisation, preuves attendues

1. **Contrats.** Tests de contrat de `ScheduledRelease`, `ScheduledReleaseList` et `CalendarVerification`. Montée de
   `SignedEnvelope` en version 3. Schémas exportés. Suite complète sur jeton au SHA final (contrat et schémas).
2. **T1, producteur (chantier 5), tests d'abord.** Chacun des cas suivants rend `None`, avec son motif :
   - fichier absent ;
   - schéma invalide ;
   - empreinte de la liste ou de la table différente de celle signée ;
   - conversion discordante ;
   - mois couvert sans `US_EMPLOYMENT` ;
   - `now` hors validité ;
   - vérification absente, mal signée, signée par une clé autre qu'`owner-*`, de plus de 24 heures, datée de
     l'avenir, ou visant une autre version.

   Autres cas :
   - une liste vide de publications, couverte et vérifiée, donne une lecture valable ;
   - les changements d'heure donnent les heures UTC attendues : passage américain le 2027-03-14, européen le
     2027-03-28, européen le 2027-10-31, américain le 2027-11-07, avec les semaines de décalage ;
   - une fenêtre `DAY` couvre exactement le jour civil dans le fuseau de l'éditeur ;
   - une source au fuseau inconnu, ou une publication au fuseau différent de sa source, rend `None`.
3. **Règle (chantier 1), tests d'abord.**
   - `RANGE` et `DAY` refusent une entrée dans la fenêtre élargie et l'acceptent hors d'elle.
   - Un événement ponctuel garde le comportement actuel.
   - Aucun test existant n'est modifié sans un diff V22 approuvé avant le commit.
4. **T2, flux, dans la recette verticale sur FakeBroker.** Un calendrier absent, puis périmé, puis invalide, puis non
   vérifié refuse l'entrée (`risk.calendar`). Une fermeture protectrice est acceptée et exécutée.
5. **Exception.** Une exception inattendue dans la lecture des faits refuse l'entrée.
6. **Qualité.** `ruff`, `mypy` strict, `lint-imports` et `gitleaks` passent. Aucune donnée sensible.
7. **Documentation.**
   - `docs/runbook/calendrier.md` : saisie de la liste, vérification quotidienne, signature, dépôt, changement de
     version.
   - Hypothèses nommées dans `docs/runbook/xm-facts.md`.
   - AC1-23 noté « intérimaire, piste 2 ».

## Conséquences

- L'obstacle « calendrier » au premier ordre technique peut être levé sans rattachement MT5, sans programme MQL5 et
  sans D3.
- Le dépôt reçoit trois contrats nouveaux en version 1, un type de document signé et une montée de `SignedEnvelope`.
  Les schémas sont réexportés. Aucune migration.
- `tzdata` devient une dépendance directe, épinglée et justifiée (aujourd'hui transitive, et sous Windows seulement).
- La charge du propriétaire est d'une vérification signée par jour de trading et d'une saisie de liste par trimestre,
  plus les corrections. Sans signature du jour, les entrées sont refusées.
- Risques résiduels, acceptés par la signature quotidienne :
  - déclarations non programmées ;
  - indices privés tant que leurs droits ne sont pas confirmés ;
  - Destatis tant que ses droits ne sont pas confirmés ;
  - erreur de saisie, atténuée par la double relecture, l'empreinte et la vraisemblance ;
  - report non signalé entre deux vérifications.

## Alternatives écartées

- Élargir `CalendarEvent.source` : cela modifierait un contrat figé conçu pour MQL5 et inventerait des identifiants
  MQL5.
- Étiqueter la liste `MQL5_CALENDAR`, ou marquer un indice privé `OFFICIAL_SCHEDULE` : ce serait une fausse
  provenance.
- Une valeur nouvelle de `DataOrigin` : non retenue par le propriétaire. Elle toucherait l'énumération, les contraintes
  de la base et le cloisonnement (ADR 0034).
- Une vérification inscrite par une commande dans une table d'audit : elle exige une migration, écartée par le
  propriétaire.
- Une fraîcheur à la semaine : ce serait un relâchement de règle.
- Un agrégateur mondial, un calendrier commercial ou une récupération automatique des pages : exclus.
