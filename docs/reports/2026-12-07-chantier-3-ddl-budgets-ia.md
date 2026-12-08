# DDL finale soumise : persistance des budgets d'IA (chantier 3)

Date : 2026-12-07. Statut : **approuvée par la coordination le 2026-12-07 avec conditions, écrite le
2026-12-08** (branche `lot3/budgets-ia`, non poussée). Cette DDL complète la proposition
`2026-12-07-chantier-3-proposition-0005.md` et applique sa revue (a à f), l'accord écrit du chantier 2 et la liste de
contrôle `SECURITY DEFINER` de la coordination.

## Décisions de la coordination (2026-12-07) et mise en œuvre

Les cinq points ci-dessous ont été tranchés comme proposé, avec des conditions :

1. **Plafonds à zéro sans changement de contrat.**
   - Autorisation explicite du propriétaire dans `config/models/authorization.yaml` (livrée à `0`, décidée le
     2026-12-07 : aucun appel IA payant). Elle ne monte que par une PR fusionnée par le propriétaire.
   - Le déploiement écrit `min(plafond de la politique, autorisation)` pour chaque clé, avec l'empreinte des deux
     fichiers (`record_model_budget_caps`, historique en ajout seul).
   - Le montant réservé vient toujours du catalogue (`reservation_for`), jamais de l'appelant ; seul un modèle à prix
     nul au catalogue passe avec un plafond nul. Test : un modèle payant est refusé avec le plafond livré.
2. **`tia_models` hors de `SERVICE_ROLES`.** `MODEL_SERVICE_ROLE`, créé par la migration ; `ALL_SERVICE_ROLES` lu par
   le CLI et `set_login_passwords` ; les matrices de droits de cette migration parcourent `ALL_SERVICE_ROLES`. Si la
   migration du chantier 1 arrive avant, `tia_models` est ajouté à sa matrice au rebase.
3. **Clé sans plafond refusée**, en base comme en mémoire. Durcissement du 3.1, signalé dans la PR comme changement de
   comportement. Le déploiement écrit une ligne par `ModelRole`.
4. **Engagé** = `greatest(coût régularisé ou, à défaut, montant réservé ; coût tardif observé)`. La régularisation
   `RESTART` ne change jamais ; le rapport montre l'écart.
5. **`model_gateway_lease_events`** en ajout seul, cible de la clé étrangère `(gateway_ref, generation)`. Test : une
   réservation d'une génération inconnue est refusée par la clé étrangère.

Écarts et précisions apparus à l'écriture :

- Un budget déjà épuisé (plafond abaissé sous l'engagé du jour) refuse aussi un appel à prix nul, en base comme en
  mémoire (règle commune `engagé + montant > plafond`). Test dédié.
- Le grand livre en mémoire exige désormais l'autorisation explicite ; `settle` reçoit la facturation (`BILLED`,
  `NOT_BILLED`, `UNCERTAIN`), et une issue incertaine est régularisée au montant réservé.
- `MODEL_AMOUNT_MAX_USD` est un entier (`1_000_000`) ; `MODEL_TABLES` commence par le bail courant (ordre des clés
  étrangères). Au rebase sur la 0007 du chantier 1, l'espace `model:` est inscrit dans son `ADVISORY_NAMESPACES` ; le
  test vérifie aussi `lab.`, `ledger:` et `stream:`. Le code fait foi sur les extraits ci-dessous.
- **Renumérotation (2026-12-08).** La 0007 du chantier 1 (PR #27, budgets du courtier) est arrivée la première : cette
  migration devient `0008_model_budgets.py` (`down_revision = "0007"`). Les tests de tête (`test_pg_schema`,
  `test_pg_backup`) attendent `0008` ; ceux de la 0006 (`test_lab_visibility`) visent explicitement `0006`. La
  matrice du chantier 1 (`test_pg_budget`, par `service_roles()`) couvre `tia_models` : aucun `EXECUTE` sur les
  fonctions `broker_*`.

Revue de la DDL écrite par la coordination (2026-12-08) :

- **Ordre des verrous uniforme.** `settle_model_budget` prend la ligne du bail (`FOR SHARE`) avant les clés triées,
  comme `reserve_model_budget`. Deux tests à plusieurs sessions le couvrent : aucun `deadlock_detected`, une seule
  régularisation `CALL`, et la reprise d'un bail périmé attend la régularisation en cours sans la réimputer
  (`RESTART`). Une sonde sur PostgreSQL a montré qu'un `FOR SHARE` sur une ligne déjà partagée est accordé même
  derrière un `FOR UPDATE` en attente. Le cycle redouté ne se formait donc probablement pas, mais l'ordre est
  désormais le même partout.
- **Descente refusée** aussi quand l'historique des plafonds (empreinte de l'autorisation du propriétaire) ou des
  baux contient des lignes. Un test est paramétré sur les trois historiques.
- Écart accepté et signalé dans la PR : un budget épuisé refuse aussi un appel à prix nul.
- Numérotation : la migration du chantier 1 (PR #27) est devenue `0007` ; celle-ci est `0008`.

Décision du propriétaire du 2026-12-08 : limites de confiance de l'autorisation.

- Le budget payant reste à `0`.
- **Limite actuelle.** L'empreinte du YAML `config/models/authorization.yaml` est inscrite dans l'historique des
  plafonds par `tia_ops`. Rien ne prouve que le propriétaire a approuvé ce contenu. Une PR fusionnée par le
  propriétaire n'empêche pas une modification locale du fichier, et `tia_ops` peut écrire un jeu de plafonds sans
  passer par la commande de déploiement.
- **Avant toute activation future**, un lien vérifiable doit exister entre trois éléments :
  - une autorisation de dépense approuvée ;
  - la configuration déployée ;
  - l'identité du service.
  Modifier le fichier seul ne doit pas suffire.
- **Direction suggérée, non mise en œuvre maintenant** : une autorisation signée avec la clé du propriétaire
  (signature et vérification existantes de `traderia.config.signed`). Elle serait vérifiée au déploiement avant
  `record_model_budget_caps`, et l'historique conserverait l'empreinte du document signé au lieu de celle du YAML nu.
  Cela demande un contrat figé, donc un ADR. Les détails sont dans
  `2026-12-08-chantier-3-integrite-autorisation-ia.md`.
- Modèle distant sans prix déclaré : le contrat figé met 0 par défaut. La passerelle refuse donc au démarrage un modèle
  distant sans prix d'entrée, de sortie ou de cache annoncé (`pricing.price_unknown`). Un 0 ne vaut « gratuit » que
  sur le poste.

## Numérotation

Sur `main` (`d7c780a`), la chaîne est `0001 → 0002 → 0003 → 0006`. La migration du chantier 1 (budgets du courtier,
prévue en `0007`) prend le numéro suivant à son arrivée. Celle-ci est développée contre la tête de `main`
(`down_revision = "0006"`, numéro de travail `0007`), puis renumérotée au rebase si le chantier 1 arrive avant.

## Points à trancher par la coordination avant l'écriture

1. **Plafonds livrés à zéro et contrat figé.** La revue (b) demande que la configuration livrée mette tous les
   plafonds à 0. Or `ModelBudgetPolicy` (figé, ADR 0037) impose `global_daily_usd` et `per_request_max_usd`
   strictement positifs : un fichier `budget.yaml` à zéro ne se valide pas.

   Proposition, sans changer de contrat :
   - la table des plafonds est l'autorité, et accepte 0 ;
   - la commande de déploiement écrit, pour chaque clé, le minimum entre le plafond du fichier et l'autorisation du
     propriétaire ;
   - tant que les appels payants ne sont pas autorisés, cette autorisation vaut 0 : toutes les lignes livrées valent 0 ;
   - un appel à coût nul (fournisseur factice, modèle local) reste possible sur les clés `global`, `role:` et
     `experiment:` ;
   - les clés `shadow` et `lab:` refusent tout appel quand leur plafond est nul, comme le grand livre en mémoire.
2. **Rôle `tia_models` et `SERVICE_ROLES`.** La 0001 et la 0003 lisent `SERVICE_ROLES` à l'exécution :
   - la 0001 crée les rôles de cette liste ;
   - elle accorde `SELECT` sur toutes les tables `tia` à chacun ;
   - la 0003 étend des droits à toute la liste.

   Ajouter `tia_models` à cette constante donnerait donc à une base neuve des droits qu'une base migrée n'aurait pas.
   Proposition :
   - une constante distincte `MODEL_SERVICE_ROLE = "tia_models"`, dont le rôle est créé par cette migration ;
   - une union `ALL_SERVICE_ROLES`, lue par `migrate.set_login_passwords` et `traderia db` ;
   - `SERVICE_ROLES` reste figée.

   La passerelle appelle `check_startup` avec la provenance du port de son service hôte, comme tout service.
3. **Clé sans plafond.** En mémoire, une clé `role:` ou `experiment:` sans plafond propre n'a pas de limite propre :
   seul le plafond global s'applique. En base, « sans ligne, c'est le refus » (revue b). Proposition :
   - le déploiement écrit une ligne pour chacun des huit rôles de `ModelRole` (le plafond global quand le fichier n'en
     fixe pas) et pour chaque expérience configurée ;
   - le grand livre en mémoire est aligné : une expérience de trading sans plafond est refusée.

   C'est un changement de comportement du 3.1, couvert par la suite de conformité commune.
4. **Coût tardif d'un processus évincé (revue c).** La régularisation tardive est une observation séparée. La
   régularisation `RESTART` du successeur reste inchangée (ajout seul). Proposition pour l'engagé de chaque
   réservation :
   - régularisée : `greatest(coût régularisé, coût tardif observé)` ;
   - non régularisée : `greatest(montant réservé, coût tardif observé)`.

   Une observation tardive ne peut donc qu'augmenter l'engagé, jamais le réduire : un dépassement réel payé par un
   processus évincé compte dans les plafonds. Le rapport montre l'écart.
5. **Journal des baux.** Ajout d'une table d'événements de bail, en ajout seul, cible de la clé étrangère
   `(gateway_ref, generation)` des réservations. Elle trace qui tenait le bail et quand il a été repris.

## Constantes (`storage/db/roles.py`)

```python
MODEL_SERVICE_ROLE: Final = "tia_models"  # passerelle de modèles (svc-tia-models, lot 3)
ALL_SERVICE_ROLES: Final[Mapping[str, str]] = {**SERVICE_ROLES, MODEL_SERVICE_ROLE: "passerelle de modèles : ..."}

# Tables qui portent une provenance mais restent hors de la garde d'environnement (0003), avec leur justification.
ENVIRONMENT_EXEMPT: Final[Mapping[str, str]] = {
    "costs": "un appel de modèle sur des entrées simulées coûte de l'argent réel",
    "model_calls": "idem ; les appels du laboratoire sur EXTERNAL_HISTORICAL s'exécutent dans la base OPERATIONAL",
}

# Espaces de verrous consultatifs : aucun préfixe partagé entre migrations (test dédié).
ADVISORY_LOCK_NAMESPACES: Final[Mapping[str, str]] = {
    "lab.": "0002 : hashtext('lab.data_exposures'), une clé",
    "fence:": "0006 : paire int4 LAB_COMMIT_FENCE (espace à deux clés)",
    "model:": "budgets d'IA : hashtextextended('model:' || clé, 0), une clé bigint",
    # "broker:" : migration du chantier 1, ajoutée par elle
}

MODEL_LEASE_STALE_SECONDS: Final = 30
MODEL_AMOUNT_MAX_USD: Final = "1000000"  # borne des montants, en USD
MODEL_BUDGET_KEY_RE: Final = r"^(global|shadow|role:[A-Z_]{2,40}|experiment:[a-z0-9][a-z0-9-]{0,62}|lab:[0-9a-f-]{36})$"
MODEL_CAP_KEY_RE: Final = r"^(global|shadow|role:[A-Z_]{2,40}|experiment:[a-z0-9][a-z0-9-]{0,62})$"
MODEL_APPEND_ONLY: Final = (
    "model_budget_caps",
    "model_gateway_lease_events",
    "model_budget_reservations",
    "model_budget_settlements",
    "model_budget_late_settlements",
    "model_calls",
)
MODEL_TABLES: Final = (*MODEL_APPEND_ONLY, "model_gateway_leases")
```

## Tables

Toutes appartiennent à `tia_owner`. Les montants sont en `numeric` non borné en échelle, avec une borne de valeur.

```sql
-- Plafonds : historique en ajout seul. Le jeu effectif est le DERNIER jeu complet (max(set_at)) ;
-- une clé absente de ce jeu n'a pas de plafond : refus.
CREATE TABLE tia.model_budget_caps (
    budget_key text NOT NULL CHECK (budget_key ~ '<MODEL_CAP_KEY_RE>'),
    cap_usd numeric NOT NULL CHECK (cap_usd >= 0 AND cap_usd <= 1000000),
    policy_version integer NOT NULL CHECK (policy_version >= 1),
    config_sha256 char(64) NOT NULL CHECK (config_sha256 ~ '^[0-9a-f]{64}$'),
    set_by text NOT NULL CHECK (length(set_by) <= 63),
    set_at timestamptz NOT NULL,
    PRIMARY KEY (budget_key, set_at)
);
CREATE INDEX model_budget_caps_set_at ON tia.model_budget_caps (set_at);

-- Bail courant : une ligne par passerelle, modifiée par les fonctions seulement (aucun droit UPDATE).
CREATE TABLE tia.model_gateway_leases (
    gateway_ref text PRIMARY KEY CHECK (gateway_ref ~ '^[a-z0-9][a-z0-9-]{0,62}$'),
    process_id uuid NOT NULL,
    generation bigint NOT NULL CHECK (generation >= 1),
    acquired_at timestamptz NOT NULL,
    heartbeat_at timestamptz NOT NULL,
    CHECK (heartbeat_at >= acquired_at)
);

-- Événements de bail : ajout seul.
CREATE TABLE tia.model_gateway_lease_events (
    gateway_ref text NOT NULL REFERENCES tia.model_gateway_leases (gateway_ref),
    generation bigint NOT NULL CHECK (generation >= 1),
    process_id uuid NOT NULL,
    acquired_at timestamptz NOT NULL,
    previous_heartbeat_at timestamptz,
    PRIMARY KEY (gateway_ref, generation)
);

-- Réservations : ajout seul, écrites par la fonction AVANT l'appel au fournisseur, horloge de la base.
CREATE TABLE tia.model_budget_reservations (
    reservation_id uuid PRIMARY KEY,
    call_id uuid NOT NULL UNIQUE,
    request_id uuid NOT NULL,
    gateway_ref text NOT NULL,
    process_id uuid NOT NULL,
    generation bigint NOT NULL,
    budget_keys text[] NOT NULL CHECK (cardinality(budget_keys) BETWEEN 1 AND 5),
    amount_usd numeric NOT NULL CHECK (amount_usd >= 0 AND amount_usd <= 1000000),
    reserved_at timestamptz NOT NULL,
    reserved_day date GENERATED ALWAYS AS ((reserved_at AT TIME ZONE 'UTC')::date) STORED,
    gateway_wall_at timestamptz NOT NULL,  -- horloge de la passerelle, pour le diagnostic seulement
    FOREIGN KEY (gateway_ref, generation) REFERENCES tia.model_gateway_lease_events (gateway_ref, generation)
);
CREATE INDEX model_budget_reservations_keys ON tia.model_budget_reservations USING gin (budget_keys);
CREATE INDEX model_budget_reservations_day ON tia.model_budget_reservations (reserved_day);
CREATE INDEX model_budget_reservations_lease ON tia.model_budget_reservations (gateway_ref, generation);

-- Régularisations : ajout seul, au plus une par réservation.
CREATE TABLE tia.model_budget_settlements (
    reservation_id uuid PRIMARY KEY REFERENCES tia.model_budget_reservations (reservation_id),
    billing text NOT NULL CHECK (billing IN ('BILLED', 'NOT_BILLED', 'UNCERTAIN')),
    actual_usd numeric NOT NULL CHECK (actual_usd >= 0 AND actual_usd <= 1000000),
    reason text NOT NULL CHECK (reason IN ('CALL', 'RESTART')),
    generation bigint NOT NULL,  -- génération qui a régularisé
    settled_at timestamptz NOT NULL,
    CHECK (billing <> 'NOT_BILLED' OR actual_usd = 0),
    CHECK (reason <> 'RESTART' OR billing = 'UNCERTAIN')
);

-- Régularisations tardives d'un processus évincé (revue c) : une observation, jamais une correction.
CREATE TABLE tia.model_budget_late_settlements (
    reservation_id uuid PRIMARY KEY REFERENCES tia.model_budget_settlements (reservation_id),
    process_id uuid NOT NULL,
    generation bigint NOT NULL,
    billing text NOT NULL CHECK (billing IN ('BILLED', 'NOT_BILLED', 'UNCERTAIN')),
    actual_usd numeric NOT NULL CHECK (actual_usd >= 0 AND actual_usd <= 1000000),
    observed_at timestamptz NOT NULL,
    CHECK (billing <> 'NOT_BILLED' OR actual_usd = 0)
);

-- Journal des appels : métadonnées de ModelCallRecord, AUCUN contenu ; hors garde d'environnement (ENVIRONMENT_EXEMPT).
CREATE TABLE tia.model_calls (
    call_id uuid PRIMARY KEY,
    request_id uuid NOT NULL,
    attempt integer NOT NULL CHECK (attempt BETWEEN 1 AND 100),
    role text NOT NULL CHECK (role ~ '^[A-Z_]{2,40}$'),
    model_ref text CHECK (length(model_ref) <= 120),
    status text NOT NULL CHECK (length(status) <= 40),
    billing text NOT NULL CHECK (billing IN ('BILLED', 'NOT_BILLED', 'UNCERTAIN')),
    experiment_id text CHECK (experiment_id ~ '^[a-z0-9][a-z0-9-]{0,62}$'),
    lab_experiment_id uuid,
    shadow boolean NOT NULL,
    started_at timestamptz NOT NULL,
    finished_at timestamptz NOT NULL,
    reserved_usd numeric NOT NULL CHECK (reserved_usd >= 0 AND reserved_usd <= 1000000),
    cost_usd numeric NOT NULL CHECK (cost_usd >= 0 AND cost_usd <= 1000000),
    data_origin text NOT NULL CHECK (data_origin IN ('EXTERNAL_HISTORICAL', 'XM_DEMO', 'SIMULATED')),
    payload text NOT NULL CHECK (length(payload) <= 16384),
    payload_sha256 char(64) NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$'),
    recorded_at timestamptz NOT NULL,  -- imposé à clock_timestamp() par un déclencheur (revue d)
    CHECK (finished_at >= started_at),
    CHECK (experiment_id IS NULL OR lab_experiment_id IS NULL),
    CHECK (billing <> 'NOT_BILLED' OR cost_usd = 0),
    CHECK (billing <> 'UNCERTAIN' OR cost_usd = reserved_usd)
);
CREATE INDEX model_calls_started ON tia.model_calls (started_at);

-- CostEntry v1 figé porte déjà ces deux champs (revue f).
ALTER TABLE tia.costs
    ADD COLUMN lab_experiment_id uuid,
    ADD COLUMN model_call_id uuid,
    ADD CONSTRAINT costs_model_call_unique UNIQUE (model_call_id),
    ADD CONSTRAINT costs_lab_scope CHECK ((scope = 'LAB_EXPERIMENT') = (lab_experiment_id IS NOT NULL)),
    ADD CONSTRAINT costs_model_call_category CHECK (model_call_id IS NULL OR category = 'AI_MODEL');

-- Accord écrit du chantier 2 : colonne dérivée, numeric non borné, NULL ou 0 vaut refus.
ALTER TABLE lab.experiments
    ADD COLUMN model_budget_usd numeric
        GENERATED ALWAYS AS ((payload::jsonb ->> 'model_budget_usd')::numeric) STORED,
    ADD CONSTRAINT experiments_model_budget_non_negative
        CHECK (model_budget_usd IS NULL OR model_budget_usd >= 0);
```

Garde-fous communs :
- `tia.forbid_change` (`UPDATE` et `DELETE` par ligne, `TRUNCATE`) sur les six tables de `MODEL_APPEND_ONLY` ;
- `DELETE` et `TRUNCATE` sur `model_gateway_leases` ;
- un déclencheur `BEFORE INSERT` sur `model_calls` impose `recorded_at := clock_timestamp()`.

Une ligne de `tia.costs` déjà présente garde des colonnes nulles. La contrainte `costs_lab_scope` vaut pour les lignes
existantes : aucune n'a la portée `LAB_EXPERIMENT` aujourd'hui, et la migration refuse de monter dans le cas contraire.

## Fonctions

Toutes les fonctions sont des fonctions `SECURITY DEFINER` appartenant à `tia_owner`, avec :
- `SET search_path = pg_catalog, tia, pg_temp` ;
- chaque relation qualifiée par son schéma ;
- `REVOKE ALL ... FROM PUBLIC`, puis `EXECUTE` accordé rôle par rôle ;
- des entrées bornées : clés selon l'expression régulière, au plus 5 clés sans doublon, montants dans
  `[0, 1 000 000]`, identifiants au format, `billing` dans la liste.

Une entrée hors bornes lève `invalid_parameter_value`.

```sql
-- Engagé d'une clé : fenêtre = jour UTC donné (clés journalières) ou toute la vie (lab:).
CREATE FUNCTION tia.model_budget_committed_on(p_key text, p_day date) RETURNS numeric
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, tia, pg_temp AS $$
    SELECT coalesce(sum(greatest(coalesce(s.actual_usd, r.amount_usd), coalesce(l.actual_usd, 0))), 0)
    FROM tia.model_budget_reservations AS r
    LEFT JOIN tia.model_budget_settlements AS s ON s.reservation_id = r.reservation_id
    LEFT JOIN tia.model_budget_late_settlements AS l ON l.reservation_id = r.reservation_id
    WHERE p_key = ANY (r.budget_keys) AND (p_key LIKE 'lab:%' OR r.reserved_day = p_day)
$$;

-- Plafond effectif d'une clé : dernier jeu complet, ou colonne de lab.experiments pour lab:. NULL = pas de plafond.
CREATE FUNCTION tia.model_budget_cap(p_key text) RETURNS numeric
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, tia, pg_temp AS $$
BEGIN
    IF p_key LIKE 'lab:%' THEN
        RETURN (SELECT e.model_budget_usd FROM lab.experiments AS e WHERE e.experiment_id = substr(p_key, 5)::uuid);
    END IF;
    RETURN (SELECT c.cap_usd FROM tia.model_budget_caps AS c
            WHERE c.budget_key = p_key AND c.set_at = (SELECT max(m.set_at) FROM tia.model_budget_caps AS m));
END $$;

-- Écriture d'un jeu complet de plafonds (tia_ops, au déploiement) : même set_at pour toutes les lignes ;
-- 'global' et 'shadow' obligatoires ; au plus 64 clés, sans doublon.
CREATE FUNCTION tia.record_model_budget_caps(
    p_policy_version integer, p_config_sha256 text, p_keys text[], p_caps numeric[]) RETURNS timestamptz ...;

-- Bail : prise ou reprise si le battement a plus de MODEL_LEASE_STALE_SECONDS. La reprise verrouille la ligne
-- (FOR UPDATE) : elle attend la fin des réservations en cours (FOR SHARE), puis impute en entier, en UNCERTAIN avec
-- la raison RESTART, toute réservation non régularisée d'une génération antérieure.
CREATE FUNCTION tia.acquire_model_gateway_lease(p_gateway_ref text, p_process_id uuid) RETURNS bigint ...;
CREATE FUNCTION tia.heartbeat_model_gateway_lease(
    p_gateway_ref text, p_process_id uuid, p_generation bigint) RETURNS void ...;  -- bail perdu : exception

-- Réservation, tout ou rien :
--  1. entrées bornées ; clés triées et sans doublon ;
--  2. bail courant ET battement frais, ligne prise FOR SHARE (sinon reason = 'FENCED', rien n'est écrit) ;
--  3. pg_advisory_xact_lock(hashtextextended('model:' || clé, 0)) sur chaque clé, dans l'ordre trié ;
--  4. v_now := clock_timestamp() une seule fois : jour de la fenêtre ET reserved_at ;
--  5. par clé : plafond NULL -> 'NO_CAP' ; plafond 0 sur shadow ou lab: -> 'CAP_ZERO' ;
--     engagé + montant > plafond -> 'CAP_EXCEEDED' ; à la première clé refusée, rien n'est écrit ;
--  6. sinon insertion, et alert_keys = clés qui franchissent 80 % (BUDGET_ALERT_FRACTION) à cette réservation.
CREATE FUNCTION tia.reserve_model_budget(
    p_gateway_ref text, p_process_id uuid, p_generation bigint, p_reservation_id uuid, p_call_id uuid,
    p_request_id uuid, p_keys text[], p_amount numeric, p_gateway_wall_at timestamptz)
RETURNS TABLE (reason text, refused_key text, cap_usd numeric, committed_usd numeric, alert_keys text[])
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, tia, pg_temp SET lock_timeout = '5s' AS $$ ... $$;

-- Régularisation : la réservation doit appartenir à (gateway_ref, process_id, generation).
--  - bail encore à cette génération (FOR SHARE) : insertion dans settlements (raison CALL) -> 'SETTLED' ;
--    UNCERTAIN impose actual = montant réservé ; une seconde régularisation est refusée par la clé primaire ;
--  - bail repris : insertion dans late_settlements (observation) -> 'FENCED' ; une seconde est refusée.
--  Un dépassement (actual > réservé) est enregistré tel quel.
CREATE FUNCTION tia.settle_model_budget(
    p_gateway_ref text, p_process_id uuid, p_generation bigint, p_reservation_id uuid,
    p_billing text, p_actual numeric) RETURNS text ...;

-- Lectures.
CREATE FUNCTION tia.model_budget_committed(p_key text) RETURNS numeric ...;  -- jour UTC courant de la base
CREATE FUNCTION tia.lab_model_budget(p_lab_experiment_id uuid)
    RETURNS TABLE (cap_usd numeric, committed_usd numeric) ...;  -- plafond sur toute la vie et engagé
```

`tia.model_budget_committed_on` et `tia.model_budget_cap` sont internes : aucun rôle n'a `EXECUTE` sur elles. Les
fonctions de `tia_owner` les appellent.

## Droits

| Rôle | Tables | Fonctions (`EXECUTE`) |
| --- | --- | --- |
| `tia_models` | `SELECT` sur les 7 tables ; `INSERT` sur `model_calls` et `costs` | bail (prise, battement), `reserve_model_budget`, `settle_model_budget`, `model_budget_committed`, `lab_model_budget` |
| `tia_ops` | `SELECT` sur les 7 tables | `record_model_budget_caps`, `model_budget_committed`, `lab_model_budget` |
| `tia_ui` | `SELECT` sur les 7 tables | `model_budget_committed` |
| `tia_lab` | aucun | `lab_model_budget` |
| `tia_agent`, `tia_exec`, `tia_control`, `tia_strategy` | aucun | aucun |

Règles communes :
- aucun rôle n'a `UPDATE`, `DELETE` ni `TRUNCATE` ;
- aucun rôle n'a d'`INSERT` direct sur les plafonds, les baux, les réservations ni les régularisations ;
- `tia_models` reçoit `USAGE` sur le schéma `tia`, mais pas sur `lab`.

Délais du rôle `tia_models` dans cette base : `statement_timeout = 30s`, `idle_in_transaction_session_timeout = 30s`.
Ils sont restaurés à la descente.

La descente refuse s'il existe une réservation ou un appel journalisé : l'historique des coûts est à préserver. Le
rôle de grappe est conservé, comme pour la 0001.

## Code Python

- `traderia.storage.db.model_budget.PostgresBudgetLedger`, qui implémente le port `BudgetLedger`, avec `durable`
  vrai.
  - Correspondance des clés : `("global", d)` donne `global`, `("role", r, d)` donne `role:R`, et
    `("lab", uuid)` donne `lab:uuid`.
  - Le jour de la base fait foi ; `scope.day` ne sert qu'au diagnostic.
  - `register_lab_experiment` vérifie que la colonne `model_budget_usd` vaut le plafond annoncé, sans jamais l'écrire.
- Bail et battement tenus par la passerelle. Un bail perdu fait refuser tout nouvel appel.

## Tests (intégration, CI PostgreSQL, bases filles `OPERATIONAL` et `SIMULATION`)

- **Catalogue.** Pour chaque fonction :
  - `prosecdef` vrai ;
  - `proconfig` contient `search_path=pg_catalog, tia, pg_temp` ;
  - propriétaire `tia_owner` ;
  - aucun `EXECUTE` pour `PUBLIC` (`aclexplode`).
- **Matrice des rôles.** Chaque droit du tableau est accordé, et chaque droit absent est refusé par une vraie requête.
- **Concurrence et atomicité :**
  - 8 fils concurrents sur une clé ne dépassent jamais son plafond, et aucune réservation n'est perdue ;
  - une réservation sur plusieurs clés est tout ou rien.
- **Bail, redémarrage et évincement :**
  - processus figé, puis reprise du bail : le premier, réveillé, reçoit `FENCED` à la réservation ;
  - sa régularisation devient une observation tardive, qui ne modifie pas la régularisation `RESTART` ;
  - un dépassement tardif augmente l'engagé.
- **Régularisations :**
  - après reprise, les réservations pendantes sont imputées en entier, en `UNCERTAIN` avec la raison `RESTART` ;
  - une seconde régularisation est refusée ;
  - un dépassement est enregistré.
- **Plafonds :**
  - une clé sans plafond est refusée, et le dernier jeu complet fait foi ;
  - une expérience du laboratoire absente, à plafond `NULL` ou à plafond 0 est refusée ;
  - les plafonds livrés à 0 refusent tout montant positif ;
  - `tia_models` ne peut ni écrire un plafond, ni modifier ni supprimer une ligne.
- **Horloge :**
  - le jour UTC suit l'horloge de la base ;
  - `recorded_at` de `model_calls` est imposé par le serveur.
- **Entrées bornées :** chaque borne est refusée.
- **Configuration figée :**
  - `ENVIRONMENT_EXEMPT` vaut exactement `{costs, model_calls}`, et ces tables sont lues par `test_pg_environment` ;
  - aucun espace de verrou consultatif ne partage un préfixe avec un autre.
- **Conformité :** le port en mémoire et le port PostgreSQL passent la même suite.
- **Migration :** montée, descente puis remontée ; une seule tête Alembic ; tests épinglés sur la tête mis à jour.
