# Projet d'ADR 0039 — Décision de risque dédiée à la gestion des positions (`ManagementRiskDecision`)

Statut : proposée, 2026-12-08. Rédigé par le chantier 1 (jalon 1.6) à la demande de la coordination ; numéro 0039
attribué par la coordination, revu et soumis au propriétaire. Aucun contrat, schéma ni migration ne change avant sa
décision (contrat figé).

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
| `mandate_sha256` | `Sha256Hex \| None` | empreinte de l'enveloppe signée du mandat |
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
  `management_decision_max_age_seconds`, 60 s par défaut, borné de 1 à 300 s, jamais au-delà de `MAX_COMMAND_TTL`
  (5 minutes). La `ManagementCommand` est créée dans cette fenêtre ; la passerelle refuse une commande dont la décision
  est plus ancienne. Aucune durée de validité n'existe aujourd'hui pour `RiskDecision` : le même réglage lui sera
  proposé pour aligner les deux chemins, sans changement de contrat (vérification par la passerelle).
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

### 3. Impact sur `ManagementCommand` (contrat figé) : champ explicite

- Nouveau champ `management_risk_decision_id: UUID | None`, obligatoire si `reason = INTENT`, interdit sinon.
- `risk_decision_id` devient interdit sur une commande de gestion (il reste réservé à `OrderCommand`).
- `ManagementCommand` passe en **version 2** (ADR 0022 ; le champ entre dans les données signées par HMAC).

Pourquoi un champ explicite plutôt que réutiliser `risk_decision_id` avec un discriminant :

- un identifiant ne doit désigner qu'un seul type de document. Avec un discriminant, la passerelle, la
  réconciliation et la base devraient toutes interpréter le même champ selon un second champ : une erreur de lecture
  ferait passer une décision d'entrée pour une décision de gestion ;
- la clé étrangère de la base reste simple et vérifiable (une colonne, une table) ;
- le refus d'un mélange (commande de gestion citant une décision d'entrée) devient structurel, et non une
  convention.

### 4. Base de données (migration provisoire 0012, numéro définitif à l'atterrissage)

Le DDL est soumis à la coordination avant d'être écrit.

- Nouvelle table `tia.management_risk_decisions`, en ajout seul, droits alignés sur `tia.risk_decisions`
  (écriture `tia_control`).
- `tia.management_commands` :
  - ajout de `management_risk_decision_id uuid REFERENCES tia.management_risk_decisions (decision_id)` ;
  - contrainte d'unicité sur cette colonne (usage unique) ;
  - contrainte qui interdit `risk_decision_id` non nul.
- `storage/db/records.py` écrit et relit le nouveau contrat ; aucun registre concurrent.

### 5. Migration et compatibilité

- Aucune commande de gestion n'a encore été émise : aucun ordre n'a jamais été passé, et la chaîne signée de gestion
  n'existe qu'en tests. À vérifier par comptage sur `traderia_dev` (créneau PostgreSQL) avant la migration : une table
  `management_commands` vide n'a rien à convertir. Si elle n'était pas vide, la migration s'arrête et le cas revient à
  la coordination.
- Contrats :
  - `ManagementRiskDecision` entre au registre des contrats figés en version 1 ;
  - `ManagementCommand` passe en version 2 ; une donnée v1 qui cite `risk_decision_id` est refusée en lecture, faute
    de pouvoir être interprétée sans ambiguïté.
- Schémas : `uv run python scripts/export_schemas.py`, puis `npm run contracts:gen` dans `ui/` (tâche `ui` de la CI).
- Tests :
  - contrat : chaque invariant, accepté et refusé ;
  - Risk Engine : évaluation de gestion, stop éloigné refusé, détention minimale, réduction de risque toujours permise ;
  - passerelle : `FakeBroker`, refus d'une commande qui cite une décision d'entrée ;
  - intégration : la nouvelle table et la clé étrangère, sur un créneau PostgreSQL.
- `CHANGELOG.md` et la version du paquet suivent la règle de l'ADR 0022.

## Conséquences

- Les décisions d'entrée et de gestion ont chacune un contrat qui dit vrai. Le journal de contrôle montre, pour
  chaque gestion, le risque avant et après et la règle qui l'a permise ou refusée.
- Le Risk Engine reçoit une seconde méthode, `evaluate_management(intent, context) -> ManagementRiskDecision`. La
  gestion reste permise en pause, en intégrité dégradée et en `PAUSE_ENTRIES`, et elle n'est jamais bloquée quand elle
  réduit le risque.
- Coût : une migration, deux contrats versionnés, la régénération des schémas et des types de l'interface.
- Les fermetures sans intention (`KILL_SWITCH`, `RISK_ENGINE`, `MISSING_STOP`, `HOLDING_RULE`, `PENDING_EXPIRY`)
  restent sans décision de risque, comme aujourd'hui. Leur traçabilité passe par leur motif et leur commande d'origine.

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
