# ADR 0039 — Décision de risque dédiée à la gestion des positions (`ManagementRiskDecision`)

Statut : **proposée**, texte final du 2026-12-13, à valider par le propriétaire. Rédigée par le chantier 1 (jalon 1.6),
numéro attribué par la coordination. Elle intègre les conditions du propriétaire du 2026-12-08 : lien signé au compte,
au mandat, à la position et à la photographie de l'état ; réévaluation à l'exécution ; durée de vie de 60 s ; usage
unique ; documents v1 lisibles ; sorties d'urgence indépendantes. Aucun contrat, schéma ni migration ne change avant
cette validation.

## Contexte

- `ManagementCommand` (figé, C1 de l'ADR 0022) exige, pour `reason = INTENT`, un `management_intent_id`, un
  `risk_decision_id` et un `compliance_decision_id`.
- `RiskDecision` a été conçu pour l'**entrée** : une décision `APPROVED` ou `REDUCED` exige `volume_lots`,
  `risk_amount`, `risk_fraction` et `margin_required`, tous strictement positifs.
- Une décision de gestion ne s'y représente pas honnêtement :
  - rapprocher le stop au prix d'entrée laisse un risque restant nul (ou un gain verrouillé) ;
  - une fermeture, partielle ou totale, ne demande aucune marge et libère du risque ;
  - une annulation d'ordre en attente n'a ni volume exécuté ni risque.
- Remplir ces champs par des valeurs conventionnelles produirait des enregistrements faux, contraires à la règle des
  données honnêtes ; cette voie est exclue.
- Le Risk Engine dispose déjà des règles de gestion pures : détention minimale (`check_min_holding`), réduction de
  risque (`is_risk_reduction`), fermeture avant le week-end (`weekend_close_reason`), échéance de détention
  (`holding_expired`). Il lui manque un contrat de décision.

## Décision

### 1. Nouveau contrat `ManagementRiskDecision` (`core/contracts/orders.py`, version 1)

| Champ | Type | Rôle |
| --- | --- | --- |
| `decision_id` | `UUID` | identifiant (`uuid7`) |
| `management_intent_id` | `UUID` | intention de gestion évaluée |
| `decided_at` | `UtcDatetime` | horloge injectée |
| `status` | `RiskDecisionStatus` | `APPROVED` ou `REJECTED` ; `REDUCED` interdit (une gestion ne se réduit pas, elle passe ou non) |
| `account_ref`, `symbol` | contrats existants | cible |
| `position_ticket` / `order_ticket` | `Ticket \| None` | exactement l'un des deux, selon l'action (même règle que `_check_management_parameters`) |
| `action` | `ManagementAction` | `MOVE_STOP`, `PARTIAL_CLOSE`, `CLOSE`, `CANCEL_PENDING` |
| `position_side` | `Side \| None` | côté lu, absent pour `CANCEL_PENDING` |
| `volume_before_lots`, `volume_after_lots` | `PositiveDecimal \| None`, `NonNegativeDecimal \| None` | volume de la position avant et après |
| `stop_before`, `stop_after` | `PositiveDecimal \| None` | stop lu et stop visé |
| `risk_before`, `risk_after` | `NonNegativeDecimal \| None` | perte si le stop est touché, avant et après, coûts estimés compris |
| `risk_reduction_reason` | `ManagementReason \| None` | motif retenu par `is_risk_reduction` (protection de marge : `RISK_ENGINE`) |
| `mandate_id`, `mandate_version` | `Slug`, `int ≥ 1` | identité du mandat |
| `mandate_sha256` | `Sha256Hex` | empreinte de l'enveloppe signée du mandat (obligatoire : lien au mandat) |
| `snapshot_at` | `UtcDatetime` | instant de la photographie de l'état sur laquelle la décision repose |
| `snapshot_sha256` | `Sha256Hex` | empreinte canonique de cette photographie : position (ticket, côté, volume, stop, prix d'ouverture) ou ordre en attente, prix de référence, état du compte utile au risque |
| `checks` | `tuple[CheckResult, ...]`, au moins un | règles vérifiées, motifs de refus compris |

### 2. Invariants (validateur du contrat, repris par le Risk Engine et par la passerelle)

- Un refus cite au moins une règle en échec ; une approbation n'en contient aucune.
- **Le stop ne fait que se rapprocher** : pour `MOVE_STOP`, `stop_after` est strictement plus proche du prix que
  `stop_before` (au-dessus pour un achat, au-dessous pour une vente) ; un stop absent se traite par `MISSING_STOP`,
  jamais par `MOVE_STOP`.
- **Volume** : `PARTIAL_CLOSE` vérifie 0 < volume fermé < `volume_before_lots` ; `CLOSE` vérifie
  `volume_after_lots = 0` ; `MOVE_STOP` vérifie `volume_after_lots = volume_before_lots`. Aucune action n'augmente le
  volume.
- **Risque** : pour une approbation, `risk_after ≤ risk_before`, quelle que soit l'action. Un pur rapprochement du stop
  le vérifie de lui-même ; la clause n'admet aucune exception qui permettrait une hausse.
- `CANCEL_PENDING` ne décrit aucune position (côté, volumes, stops et risques absents).
- **Risque connu** : toute approbation autre que `CANCEL_PENDING` porte `risk_before` et `risk_after`. Un risque
  inconnu donne un refus, jamais une approbation sans valeur.
- `status = REDUCED` est refusé.

### 2 bis. Validité et usage unique

- Une décision n'est utilisable que dans une fenêtre bornée après `decided_at` : réglage
  `management_decision_max_age_seconds`, **60 s au plus** (condition du propriétaire), réglable seulement vers le
  bas (1 à 60 s), donc toujours sous `MAX_COMMAND_TTL` (5 minutes). La `ManagementCommand` est créée dans cette
  fenêtre ; la passerelle refuse une commande dont la décision est plus ancienne. Aucune durée de validité n'existe
  aujourd'hui pour `RiskDecision` : le même réglage lui sera proposé pour aligner les deux chemins, sans changement
  de contrat (vérification par la passerelle).
- **Usage unique** : une décision autorise au plus une `ManagementCommand`. L'anti-rejeu passe par
  `storage/db/records.py` : contrainte d'unicité sur `management_commands.management_risk_decision_id`, en plus de
  celle qui existe déjà sur `management_intent_id`. Une décision périmée ou déjà utilisée est refusée.

### 2 ter. Hors de ce contrat : contraintes de l'instrument

Les contraintes de l'instrument sont vérifiées par le Compliance Engine (`ComplianceDecision`), et non par ce
contrat :

- `stops_level` (distance minimale du nouveau stop) ;
- `freeze_level` (aucune modification près du prix) ;
- `volume_step` et `volume_min` du volume fermé et du **volume restant** après un `PARTIAL_CLOSE` ;
- mode de négociation du symbole (`trade_mode`).

La `ManagementRiskDecision` ne porte que le risque et le mandat.

### 2 quater. Lien signé et réévaluation à l'exécution (conditions du propriétaire)

- **Lien signé.** La `ManagementCommand` v2 porte `management_risk_decision_id`, `mandate_id`, `mandate_version` et
  `snapshot_sha256`, en plus du compte et du ticket qu'elle portait déjà ; tous entrent dans les données signées par
  HMAC (ADR 0023). La passerelle refuse une commande dont l'un de ces éléments diffère de la décision enregistrée :
  une décision prise pour une position, un compte ou un mandat ne sert jamais à un autre.
- **Photographie.** La décision n'est valable que pour l'état photographié. `snapshot_at` est au plus tôt 60 s avant
  `decided_at` ; une photographie plus ancienne donne un refus.
- **Réévaluation à l'exécution.** Juste avant l'envoi, la passerelle relit l'état MT5 de la cible. Un refus n'envoie rien
  et appelle une nouvelle décision, jamais un ajustement automatique.

  | Écart constaté depuis la photographie | `MOVE_STOP` | `PARTIAL_CLOSE` | `CLOSE` |
  | --- | --- | --- | --- |
  | Position disparue, côté ou volume différent | refus | refus | refus |
  | Stop différent | refus | passe | passe |
  | Risque recalculé supérieur au `risk_after` de la décision | refus | passe | passe |

  - `MOVE_STOP` dépend du stop lu : si celui-ci a changé, le nouveau stop pourrait l'élargir.
  - `CLOSE` ferme tout, quel que soit le stop. Un stop modifié ne doit jamais retenir une sortie (décision du
    propriétaire : « aucune sortie bloquée »).
  - `PARTIAL_CLOSE` suit `CLOSE` : à stop égal, moins de volume fait toujours moins de risque, où que soit le stop. Le
    volume, lui, doit être celui de la photographie, car le volume restant en dépend. L'écart de stop est journalisé.
    Si le stop a disparu, la fermeture de la position sans stop s'applique en plus (AC1-13).
  - `CANCEL_PENDING` est refusé seulement si l'ordre n'existe plus.

### 3. Contrats et versions

| Contrat | Version | Changement |
| --- | --- | --- |
| `ManagementRiskDecision` | nouveau, v1 | § 1 ; entre dans `FROZEN_V1` |
| `ManagementCommand` | 1 → 2 | Quatre champs ajoutés : `management_risk_decision_id: UUID \| None`, `mandate_id: Slug \| None`, `mandate_version: int \| None`, `snapshot_sha256: Sha256Hex \| None`. Les quatre sont obligatoires si `reason = INTENT`, interdits sinon. `risk_decision_id` reste dans la forme (aucune suppression silencieuse de champ) mais devient toujours interdit |

Pourquoi un champ explicite plutôt que réutiliser `risk_decision_id` avec un discriminant :

- un identifiant ne doit désigner qu'un seul type de document. Avec un discriminant, la passerelle, la
  réconciliation et la base devraient toutes interpréter le même champ selon un second champ : une erreur de lecture
  ferait passer une décision d'entrée pour une décision de gestion ;
- la clé étrangère de la base reste simple et vérifiable (une colonne, une table) ;
- le refus d'un mélange (commande de gestion citant une décision d'entrée) devient structurel, et non une
  convention.

### 4. Migration (numéro attribué à l'atterrissage ; 0001 n'est jamais modifiée)

Le DDL est soumis à la coordination avant d'être écrit.

- Nouvelle table `tia.management_risk_decisions`, en ajout seul, droits alignés sur `tia.risk_decisions` (écriture
  `tia_control`) ; clé étrangère vers `tia.management_intents`.
- `tia.management_commands` :
  - `contract_version smallint NOT NULL` : 1 pour les lignes existantes, sans valeur par défaut ensuite. Aujourd'hui la
    base n'enregistre pas la version d'un contrat ; sans cette colonne, une commande v1 serait relue comme une v2 ;
  - `management_risk_decision_id uuid UNIQUE REFERENCES tia.management_risk_decisions (decision_id)` (usage unique ;
    les fermetures d'urgence, qui n'en ont pas, ne sont pas concernées par l'unicité) ;
  - contraintes `CHECK` pour la version 2 : `risk_decision_id` nul ; `management_risk_decision_id` présent si et
    seulement si `reason = 'INTENT'`. Les lignes v1 gardent leur `risk_decision_id`.
- Aucune ligne existante n'est réécrite (tables en ajout seul). Aucune commande de gestion n'a jamais été émise hors
  des tests ; un comptage sur `traderia_dev` le vérifie avant la migration, sur un créneau PostgreSQL.

### 5. Documents v1 et tests

- **Une commande v1 reste lisible et vérifiable, jamais exécutable** (condition du propriétaire). Constat fait dans le
  code : `hmac_verify` recalcule la signature avec la version **courante** du modèle et avec tous ses champs. Après le
  passage en v2, une commande v1 authentique serait donc jugée fausse. Il faut une vérification d'archive, sur le
  modèle de `verify_archived_envelope` : elle refait le calcul sur le contenu canonique enregistré et la version sous
  laquelle il a été signé, dans une liste fermée, en lecture seule. Elle n'autorise rien. La passerelle n'envoie
  qu'une commande v2.
- Aucune commande v1 n'est convertie en v2, réécrite ni signée de nouveau.
- Schémas : `uv run python scripts/export_schemas.py`, puis `npm run contracts:gen` dans `ui/` (tâche `ui` de la CI).
- Tests :
  - contrat : chaque invariant, accepté et refusé ; chaque exemple v1 existant se relit à l'identique et sa signature
    se vérifie par la voie d'archive ; une v1 présentée à la passerelle est refusée sans envoi ;
  - Risk Engine : évaluation de gestion, stop éloigné refusé, détention minimale, réduction de risque toujours permise ;
  - passerelle : `FakeBroker`, refus d'une commande qui cite une décision d'entrée ;
  - réévaluation : chaque case du tableau du § 2 quater, dont une fermeture qui part malgré un stop modifié ;
  - intégration : la nouvelle table et la clé étrangère, sur un créneau PostgreSQL.
- `CHANGELOG.md` et la version du paquet suivent la règle de l'ADR 0022.

### 6. Sorties d'urgence indépendantes (condition du propriétaire)

- Les fermetures sans intention (`KILL_SWITCH`, `RISK_ENGINE`, `MISSING_STOP`, `HOLDING_RULE`, `PENDING_EXPIRY`) ne
  demandent aucune `ManagementRiskDecision`, ni décision de l'agent, ni durée de vie de décision.
- Elles ne dépendent pas de l'agent, du laboratoire ni de la passerelle de modèles. Le verrou de fichier se pose sans
  PostgreSQL ; le gardien MQL5 (ADR 0027, jalon 1.8), encore à écrire et à éprouver en démo, fermera les positions sans
  Python ni PostgreSQL. Le verrou seul ne ferme rien.
- Aucune décision absente ou périmée ne bloque une sortie d'urgence. Base coupée, Python n'envoie plus rien : seuls le
  stop du courtier et le gardien protègent les positions. L'arrêt d'urgence se demande sans la base. Un test le
  vérifiera : base coupée, le verrou se pose, et rien n'est envoyé par Python.

### 7. Ce que cette ADR ne change pas

- `RiskDecision`, `ComplianceDecision`, `ManagementIntent`, `OrderCommand` et `ExecutionReport` : ni forme ni version.
- Les règles et les seuils du Risk Engine : la détention minimale, la réduction de risque, le week-end et les plafonds
  gardent leurs valeurs. Cette ADR donne un contrat à leur résultat.
- Les motifs et le fonctionnement des fermetures d'urgence (§ 6), le gardien MQL5 et l'arrêt d'urgence.
- La provenance : comme `RiskDecision` et `ManagementIntent`, le contrat ne porte pas `data_origin`. La barrière reste
  le refus de démarrer d'un service dont le port ne correspond pas au type de la base (ADR 0034, migration 0003).
- Le mode réel, toujours refusé par le contrat (ADR 0026).

## Conséquences

- Les décisions d'entrée et de gestion ont chacune un contrat qui dit vrai. Le journal de contrôle montre, pour
  chaque gestion, le risque avant et après et la règle qui l'a permise ou refusée.
- Le Risk Engine reçoit une seconde méthode, `evaluate_management(intent, context) -> ManagementRiskDecision`. La
  gestion reste permise en pause, en intégrité dégradée et en `PAUSE_ENTRIES`, et elle n'est jamais bloquée quand elle
  réduit le risque.
- La réévaluation à l'exécution compare le risque recalculé au `risk_after` de la décision. Sur un symbole dont le
  profit n'est pas en USD, une variation du change peut suffire à faire refuser un resserrement pourtant utile : il
  faut alors une nouvelle décision. Le stop déjà posé au serveur protège la position pendant ce temps.
- Coût : une migration, deux contrats versionnés, la régénération des schémas et des types de l'interface.
- Les fermetures sans intention restent sans décision de risque, comme aujourd'hui (§ 6). Leur traçabilité passe par
  leur motif et leur commande d'origine.

## Alternatives écartées

- **(a) Étendre `RiskDecision`** (champ `kind` `ENTRY` ou `MANAGEMENT`, volume, risque et marge admis à zéro ou
  absents pour la gestion) :
  - les invariants d'entrée (montants strictement positifs, `REDUCED`, fraction de risque) deviendraient
    conditionnels ;
  - toute lecture devrait tester `kind`, et un oubli affaiblirait le contrôle d'entrée ;
  - les champs propres à la gestion (stop avant et après, volume avant et après) resteraient vides pour toutes les
    entrées.
  Écartée : elle mélange deux documents dans un seul et dilue les garanties du plus sensible.
- **(c) Valeurs conventionnelles dans `RiskDecision`** (par exemple un risque de 0,01 pour une fermeture) : données
  fausses, contraires à la règle des données honnêtes. Exclue.
- **Réutiliser `risk_decision_id` avec un discriminant** : voir le point 3.
