# Proposition de schéma : migration 0005, grand livre des budgets d'IA et journal des appels (chantier 3)

Date : 2026-12-07. Statut : **approuvée par la coordination le 2026-12-07, avec les modifications de la section
« Revue de la coordination », qui priment sur le schéma d'origine ; colonne de `lab.experiments` accordée par écrit
par le chantier 2 (section finale).** Rien n'est écrit. Numéro réservé au chantier 3
le 2026-12-07 (ADR 0037).

Règle de numérotation convenue le 2026-12-07 avec le chantier 2 et confirmée par le propriétaire :
- le développement se fait contre la tête de `main` (`down_revision = "0003"` aujourd'hui) ;
- l'ordre d'arrivée sur `main` fixe le numéro définitif ;
- avant la demande de fusion : rebase, une seule tête Alembic, passage vert de la suite PostgreSQL d'intégration.

## Objet

La passerelle de modèles (`traderia.models_gateway`) a un port `BudgetLedger` dont l'implémentation en mémoire est
testée au jalon 3.1. Ses opérations :
- `register_lab_experiment` ;
- `reserve` : atomique sur toutes les clés de la portée ;
- `settle` : coût réel, nul ou incertain ;
- `restore`.

La migration 0005 en donne une version PostgreSQL, pour qu'aucun plafond ne soit dépassé, ni par des appels
concurrents, ni par un second processus, ni par un redémarrage. Le modèle est celui de 0004 : verrous consultatifs
triés, horloge de la base, plafonds en table, bail avec jeton.

## Schéma proposé

```sql
-- Plafonds : écrits par tia_ops depuis config/models/budget.yaml au déploiement, lus par la fonction.
CREATE TABLE tia.model_budget_caps (
    budget_key text PRIMARY KEY
        CHECK (budget_key ~ '^(global|shadow|role:[A-Z_]{2,40}|experiment:[a-z0-9][a-z0-9-]{0,62})$'),
    window_kind text NOT NULL CHECK (window_kind IN ('UTC_DAY')),
    cap_usd numeric(18, 6) NOT NULL CHECK (cap_usd >= 0),
    alert_fraction numeric(4, 3) NOT NULL DEFAULT 0.800 CHECK (alert_fraction > 0 AND alert_fraction < 1),
    set_by text NOT NULL DEFAULT current_user,
    set_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Bail du service de passerelle, avec jeton de génération comme en 0004.
CREATE TABLE tia.model_gateway_leases (
    gateway_ref text PRIMARY KEY CHECK (gateway_ref ~ '^[a-z0-9][a-z0-9-]{0,62}$'),
    process_id uuid NOT NULL,
    generation bigint NOT NULL CHECK (generation >= 1),
    acquired_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    heartbeat_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Réservations : ajout seul, écrites AVANT l'appel au fournisseur.
CREATE TABLE tia.model_budget_reservations (
    reservation_id uuid PRIMARY KEY,
    call_id uuid NOT NULL UNIQUE,
    request_id uuid NOT NULL,
    gateway_ref text NOT NULL,
    process_id uuid NOT NULL,
    generation bigint NOT NULL,
    budget_keys text[] NOT NULL CHECK (cardinality(budget_keys) BETWEEN 1 AND 8),
    amount_usd numeric(18, 6) NOT NULL CHECK (amount_usd > 0),
    reserved_at timestamptz NOT NULL DEFAULT clock_timestamp(),   -- horloge de la BASE : fenêtre du jour UTC
    gateway_wall_at timestamptz NOT NULL                           -- horloge de la passerelle, pour le diagnostic
);
CREATE INDEX model_budget_reservations_keys ON tia.model_budget_reservations USING gin (budget_keys);
CREATE INDEX model_budget_reservations_day ON tia.model_budget_reservations (reserved_at);

-- Régularisations : ajout seul, au plus une par réservation (aucun UPDATE de la réservation).
CREATE TABLE tia.model_budget_settlements (
    reservation_id uuid PRIMARY KEY REFERENCES tia.model_budget_reservations (reservation_id),
    billing text NOT NULL CHECK (billing IN ('BILLED', 'NOT_BILLED', 'UNCERTAIN')),
    actual_usd numeric(18, 6) NOT NULL CHECK (actual_usd >= 0),
    reason text NOT NULL CHECK (reason IN ('CALL', 'RESTART', 'FENCED')),
    settled_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (billing <> 'NOT_BILLED' OR actual_usd = 0)
);

-- Journal des appels : métadonnées de ModelCallRecord, AUCUN contenu (empreintes seulement).
CREATE TABLE tia.model_calls (
    call_id uuid PRIMARY KEY,
    request_id uuid NOT NULL,
    attempt integer NOT NULL CHECK (attempt >= 1),
    role text NOT NULL, model_ref text, status text NOT NULL, billing text NOT NULL,
    experiment_id text, lab_experiment_id uuid, shadow boolean NOT NULL,
    started_at timestamptz NOT NULL, finished_at timestamptz NOT NULL,
    reserved_usd numeric(18, 6) NOT NULL, cost_usd numeric(18, 6) NOT NULL,
    data_origin text NOT NULL CHECK (data_origin IN ('EXTERNAL_HISTORICAL', 'XM_DEMO', 'SIMULATED')),
    payload text NOT NULL, payload_sha256 char(64) NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$'),
    recorded_at timestamptz NOT NULL DEFAULT now(),
    CHECK (finished_at >= started_at),
    CHECK (experiment_id IS NULL OR lab_experiment_id IS NULL)
);

-- CostEntry figé (ADR 0037) : deux colonnes nouvelles sur tia.costs.
ALTER TABLE tia.costs ADD COLUMN lab_experiment_id uuid, ADD COLUMN model_call_id uuid UNIQUE;
ALTER TABLE tia.costs ADD CHECK ((scope = 'LAB_EXPERIMENT') = (lab_experiment_id IS NOT NULL));
ALTER TABLE tia.costs ADD CHECK (model_call_id IS NULL OR category = 'AI_MODEL');
```

Les noms exacts des valeurs `scope` et `category` seront alignés sur `CostEntry` au moment d'écrire la migration.
`payload` de `tia.model_calls` est le `ModelCallRecord` sérialisé. Un test vérifie que ce contrat n'a aucun champ de
contenu.

## Fonctions (`SECURITY DEFINER`, `search_path = pg_catalog, tia`)

- **`tia.acquire_model_gateway_lease(gateway_ref, process_id) → generation`**
  - Elle prend le bail ou le reprend si le battement a plus de 30 s, en incrémentant `generation`.
  - Elle régularise en `UNCERTAIN`, au montant réservé entier et avec la raison `RESTART`, toute réservation sans
    régularisation d'une génération antérieure. C'est la règle « réservation non régularisée au redémarrage = imputée
    entière ».
- **`tia.heartbeat_model_gateway_lease(gateway_ref, process_id, generation)`.**
- **`tia.reserve_model_budget(gateway_ref, process_id, generation, reservation_id, call_id, request_id, keys text[],
  amount numeric, gateway_wall_at) → (refused_key text, reason text, alert_keys text[])`**
  1. Elle refuse si `(process_id, generation)` n'est pas le bail courant ou si le battement n'est pas frais. C'est la
     barrière : un processus figé puis réveillé ne réserve plus rien.
  2. Elle prend `pg_advisory_xact_lock(hashtextextended('model:' || key, 0))` sur chaque clé, dans l'ordre trié.
  3. Elle lit le plafond de chaque clé et refuse toute clé sans plafond. Les clés `lab:<uuid>` lisent
     `model_budget_usd` dans `lab.experiments`, plafond sur toute la vie, jamais relevé.
  4. Elle calcule l'engagé de la fenêtre :
     - réservations régularisées : `actual_usd` ;
     - réservations non régularisées : `amount_usd`.

     La fenêtre est le jour UTC de l'horloge de la base, ou toute la vie pour `lab:`.
  5. Si `engagé + amount > plafond` sur une clé, elle n'insère rien et rend la clé et le motif. Sinon, elle insère et
     rend les clés qui franchissent `alert_fraction`.
- **`tia.settle_model_budget(gateway_ref, process_id, generation, reservation_id, billing, actual)`**
  - Elle insère une seule régularisation. Une seconde est refusée par la clé primaire.
  - Elle refuse si le bail n'est plus le sien. Le successeur aura imputé la réservation entière, avec la raison
    `RESTART`.
  - Un coût réel supérieur au réservé (`overrun`) est enregistré tel quel, jamais masqué.
- **`tia.lab_model_budget_remaining(lab_experiment_id) → numeric`** : lecture pour le port de budget du laboratoire
  (chantier 2).

## Droits

- **Nouveau rôle de service `tia_models`** (passerelle) :
  - `EXECUTE` sur les fonctions de bail, de réservation et de régularisation ;
  - `INSERT` sur `tia.model_calls` et `tia.costs` ;
  - `SELECT` sur ses tables ;
  - ni `UPDATE` ni `DELETE`, ni `INSERT` direct sur les réservations et les régularisations.
- **`tia_ops`** : écriture de `tia.model_budget_caps` ; lecture de tout.
- **`tia_lab`** : `EXECUTE` sur `tia.lab_model_budget_remaining` seulement.
- **`tia_ui`** : lecture de `tia.model_calls` (métadonnées), des plafonds et de l'engagé.
- **`tia_agent`** : aucun droit. L'agent passe par la passerelle.
- Aucune purge en 3.x. Le volume reste faible (quelques milliers d'appels par jour au plus). Les clés `lab:` exigent
  l'historique entier. Une rétention se décidera plus tard, sur le modèle de 0004 : fonction dédiée, aucun `DELETE`
  direct.

## Tests exigés (intégration, CI PostgreSQL)

- 8 fils concurrents sur une clé ne dépassent jamais son plafond ; aucune réservation perdue.
- Une réservation sur plusieurs clés est tout ou rien.
- Un processus figé, puis reprise du bail par un autre : le premier, réveillé, est refusé à la réservation comme à la
  régularisation.
- Après un redémarrage, les réservations pendantes sont imputées en entier, en `UNCERTAIN` avec la raison `RESTART`.
- Une seconde régularisation est refusée. Un dépassement est enregistré.
- Une clé sans plafond est refusée. Une expérience du laboratoire non enregistrée, ou à plafond nul, est refusée.
- `tia_models` ne peut ni relever un plafond, ni modifier ni supprimer une ligne.
- Le jour UTC suit l'horloge de la base, non celle de la passerelle.
- Le port en mémoire et le port PostgreSQL passent la même suite de conformité.

## Questions à la coordination

1. **Plafond du laboratoire.** Le lire dans `lab.experiments.payload`, au moyen de `(payload::jsonb ->>
   'model_budget_usd')::numeric`, depuis la fonction `SECURITY DEFINER`, convient-il ? Faut-il plutôt une colonne
   dédiée, ajoutée par le chantier 2 ?
2. **Nom du rôle.** `tia_models` convient-il, ou un autre nom s'aligne-t-il mieux sur la liste `SERVICE_ROLES` ?
3. **Bail.** On l'impose dès le 3.x, alors que la passerelle reste une bibliothèque jusqu'au ticket B2. Le bail
   protège déjà contre deux processus appelants. Le garder ?
4. **Ordre.** Selon la règle de numérotation ci-dessus, 0006 (chantier 2) ne dépend plus de 0005 : la première
   arrivée sur `main` prend le numéro suivant, l'autre se rebase.

## Revue de la coordination (2026-12-07)

Le propriétaire a validé aujourd'hui la persistance des budgets d'IA. Les appels payants restent interdits.

Réponses aux questions :
1. **Plafond du laboratoire.** Pas d'analyse de `payload` dans la fonction. Une colonne typée et dérivée, source
   unique :
   `lab.experiments.model_budget_usd numeric(18,6) GENERATED ALWAYS AS ((payload::jsonb->>'model_budget_usd')::numeric) STORED`,
   avec `CHECK (model_budget_usd IS NULL OR model_budget_usd >= 0)`.
   - Elle entre dans la 0005.
   - `lab.experiments` appartient au chantier 2 : DDL envoyée, **accord écrit du chantier 2 requis avant
     l'écriture**.
   - `NULL` ou `0` signifie refus.
2. **Rôle.** `tia_models` retenu ; ajouté à `SERVICE_ROLES`. La passerelle appelle `check_startup` comme tout service.
3. **Bail.** Gardé dès maintenant.
4. **Numérotation.** Celle de l'en-tête.

Modifications exigées :
- **a) Garde d'environnement.** `tia.model_calls` porte `data_origin` mais reste hors garde, comme `tia.costs` : un
  appel d'IA coûte de l'argent réel quelle que soit la provenance des données, et les appels du laboratoire sur
  `EXTERNAL_HISTORICAL` s'exécutent dans la base opérationnelle.
  - Une constante `ENVIRONMENT_EXEMPT` dans `roles.py` porte cette justification.
  - `test_pg_environment` la lit, et un test vérifie que la liste vaut exactement `{costs, model_calls}`.
  - `XM_REAL` reste exclu par le `CHECK`.
- **b) Historique des plafonds.** `tia.model_budget_caps` passe en ajout seul :
  - clé `(budget_key, set_at)`, ni `UPDATE` ni `DELETE` pour personne ;
  - le plafond effectif est la dernière ligne, lue par la fonction ;
  - chaque ligne porte `config_sha256` de `config/models/budget.yaml` ;
  - sans ligne, c'est le refus ;
  - tant que le propriétaire n'autorise pas d'appel payant, la configuration livrée met tous les plafonds à 0.
- **c) Processus évincé et coût réel.** Le coût réel payé par un processus évincé n'est jamais perdu, surtout en cas
  de dépassement.
  - La régularisation tardive `FENCED` est enregistrée comme une observation.
  - Elle ne modifie pas l'imputation `RESTART` du successeur.
  - Le rapport montre l'écart.
  - Un test le prouve.
- **d) Horodatage.** `recorded_at` de `tia.model_calls` vaut `clock_timestamp()`, pas `now()`.
- **e) Espaces de verrous consultatifs.** `hashtextextended('model:'||key)` occupe l'espace à un `bigint`. La 0006
  utilise l'espace à deux `int4`, et la 0004 le préfixe `broker:`. Les espaces de noms sont déclarés dans `roles.py`,
  et un test vérifie qu'aucune migration n'en partage un préfixe.
- **f) Contrats.** `CostEntry` v1, figé, porte déjà `lab_experiment_id` et `model_call_id`
  (`src/traderia/core/contracts/portfolio.py`), avec les mêmes règles que les `CHECK` proposés. Aucune nouvelle
  version de contrat n'est nécessaire.

Exécution : la 0005 se teste contre une base fille `OPERATIONAL` (`pg_db.child(kind=EnvironmentKind.OPERATIONAL)`)
et contre une base `SIMULATION`. Le créneau PostgreSQL se demande à la coordination avant de lancer la suite.

## Accord écrit du chantier 2 (2026-12-07)

Le chantier 2 accorde la colonne `lab.experiments.model_budget_usd` dans la 0005, avec un changement.

- **Type.** `numeric` non borné, et non `numeric(18,6)`. Un `payload` à plus de 6 décimales serait arrondi, et un
  arrondi vers le haut relèverait le plafond au-dessus de la valeur signée (`1.0000005` donnerait `1.000001`). DDL
  retenue :
  `model_budget_usd numeric GENERATED ALWAYS AS ((payload::jsonb ->> 'model_budget_usd')::numeric) STORED`, avec
  `CHECK (model_budget_usd IS NULL OR model_budget_usd >= 0)`.
- **Format.** `ExperimentSpec` sérialise une chaîne décimale normalisée (`"1.5"`, `"0"` par défaut, jamais `null`).
  Le `payload` est toujours du JSON canonique, déjà vérifié par le déclencheur `lab.check_payload` (0002). La colonne
  générée n'ajoute aucun nouveau cas d'échec.
- **Réécriture.** `ADD COLUMN ... STORED` réécrit la table, vide dans `traderia_dev`. Les déclencheurs d'ajout seul
  ne se déclenchent pas lors d'une réécriture.
- **Nommage.** `<table>_<règle>`. `NULL` ou `0` vaut refus.
- **Numérotation.** La 0006 du chantier 2 est prête contre `"0003"` ; la seconde arrivée se rebase. Sa PR déplace
  les tests épinglés sur la tête (`test_pg_schema`, `test_pg_backup`) vers `"0006"`, et
  `test_0003_goes_down_and_up_again` monte désormais explicitement à `"0003"`.

**Conséquence pour les autres montants de la 0005.** Le même risque d'arrondi vaut pour `cap_usd`, `amount_usd` et
`actual_usd`. Ils passent en `numeric` non borné, et la valeur écrite est exactement le `Decimal` de la passerelle.
