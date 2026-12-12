# Proposition : droits de `tia_ui` réduits aux dix objets lus

**Statut : DDL soumise à la coordination le 2026-12-12. Rien n'est codé, rien n'est exécuté.** Le SQL ci-dessous a été
écrit d'après les migrations de `main` (`31fe692`, tête `0009`) ; il n'a tourné sur aucune base.

Décisions du propriétaire (2026-12-12) : dix objets seulement, photographies expurgées par une vue, vérification de
l'audit recalculée par l'API, aucune table de commandes, aucune file brute, aucun bail ni certificat, aucun accès
futur implicite.

## 1. Constat

| Origine | Ce que `tia_ui` peut lire aujourd'hui |
| --- | --- |
| `0001` | toutes les tables `tia` (`select_roles`), dont commandes, intentions, `deals` (numéro de compte et serveur), certificats ; `USAGE` sur `lab` |
| `0002`, `0006` | tout le registre du laboratoire et ses marques de visibilité |
| `0003` | `tia.environment`, plus `EXECUTE` sur `tia.environment_kind()` |
| `0007` | rien |
| `0008` | les sept tables des budgets d'IA, baux compris, plus `EXECUTE` sur `model_budget_committed(text)` |
| `0009` | la vue `tia.queue_summary` |

`tia.account_snapshots.payload` contient le numéro de compte (`login`), le serveur et le détail des positions. L'API
ne les copie jamais, mais le rôle peut les lire. C'est l'écart le plus important.

## 2. Droits proposés

| Objet | Colonnes accordées | Colonnes refusées |
| --- | --- | --- |
| `tia.environment` | `kind`, `declared_at` | toute autre |
| `tia.service_states` | `service`, `status`, `heartbeat_at`, `version` | `detail` (texte libre) |
| `tia.audit_events`, `tia.document_registry`, `tia.loss_budget_journal`, `tia.checkpoint_log` | `stream`, `seq`, `prev_hash`, `hash`, `body_json`, `recorded_at` | `body` (copie `jsonb`) |
| `tia.kill_switch_states` | `state_seq`, `level`, `since`, `recorded_at` | `payload` (motif en texte libre), `payload_sha256` |
| `tia.server_clock` | `account_ref`, `measured_at_utc`, `offset_seconds` | `recorded_at` |
| `tia.queue_summary` (vue, `0009`) | toutes | la table des files reste interdite |
| `tia.account_snapshot_latest` (**nouvelle vue**) | toutes | la table `account_snapshots` devient interdite |

`state_seq` est nécessaire au tri. `USAGE` reste sur `tia` et disparaît sur `lab`. Aucune fonction, aucune séquence,
aucune écriture.

**Jamais pour `tia_ui`** : `intents`, `trade_intents`, `management_intents`, `commands`, `order_commands`,
`management_commands`, `kill_switch_commands`, `queue_messages`, `queue_acl`, `connector_leases`,
`broker_budget_reservations`, `model_gateway_leases`, `model_gateway_lease_events`, `certificates`,
`chain_migrations`, `margin_cache`, `account_snapshots`.

Les autres tables ne sont pas accordées non plus. Chaque futur écran demandera sa migration, avec ses colonnes nommées.

### Risque résiduel : le corps des journaux chaînés

Recalculer une chaîne exige `body_json`, donc son contenu entier. `tia_ui` garde l'accès en lecture au corps des
quatre journaux, documents signés compris. Seul le contrat `RealUnlockDocument` porte un numéro de compte et un
serveur, et il n'en existe aucun exemplaire. L'API ne renvoie que l'état de la chaîne, jamais un corps.

À revoir avant toute ouverture du réel (jalon propriétaire), puisque ce document deviendrait alors lisible.

## 3. DDL

Numéro : **le suivant après la tête réelle de `main` à l'arrivée**. `0010` (chantier 2), `0011` (chantier 3) et
`0012` (chantier 1) sont déjà réservés ; `0013` est donc seulement probable. Ci-dessous, `00NN`.

### 3.1 Constantes (`roles.py`, ajoutées à la fin ; les précédentes restent figées)

```python
UI_ROLE: Final = "tia_ui"
_CHAIN_COLUMNS: Final = ("stream", "seq", "prev_hash", "hash", "body_json", "recorded_at")
UI_COLUMN_GRANTS: Final[Mapping[str, tuple[str, ...]]] = {
    "environment": ("kind", "declared_at"),
    "service_states": ("service", "status", "heartbeat_at", "version"),
    "audit_events": _CHAIN_COLUMNS,
    "document_registry": _CHAIN_COLUMNS,
    "loss_budget_journal": _CHAIN_COLUMNS,
    "checkpoint_log": _CHAIN_COLUMNS,
    "kill_switch_states": ("state_seq", "level", "since", "recorded_at"),
    "server_clock": ("account_ref", "measured_at_utc", "offset_seconds"),
}
UI_VIEWS: Final[tuple[str, ...]] = ("queue_summary", "account_snapshot_latest")
```

### 3.2 Montée

Toute la migration s'exécute sous `SET LOCAL ROLE tia_owner`.

```sql
CREATE VIEW tia.account_snapshot_latest WITH (security_barrier = true) AS
WITH latest AS MATERIALIZED (
    SELECT DISTINCT ON (account_ref) account_ref, captured_at, data_origin, payload
    FROM tia.account_snapshots
    ORDER BY account_ref, captured_at DESC, recorded_at DESC, snapshot_id DESC
), doc AS MATERIALIZED (
    SELECT account_ref, captured_at, data_origin,
           CASE WHEN pg_input_is_valid(payload, 'jsonb') THEN payload::jsonb END AS p
    FROM latest
)
SELECT account_ref, captured_at, data_origin,
       CASE WHEN p ->> 'balance' ~ '^-?[0-9]{1,18}(\.[0-9]{1,18})?$' THEN (p ->> 'balance')::numeric END AS balance,
       CASE WHEN p ->> 'equity' ~ '^-?[0-9]{1,18}(\.[0-9]{1,18})?$' THEN (p ->> 'equity')::numeric END AS equity,
       CASE WHEN p ->> 'margin' ~ '^[0-9]{1,18}(\.[0-9]{1,18})?$' THEN (p ->> 'margin')::numeric END AS margin,
       CASE WHEN p ->> 'free_margin' ~ '^-?[0-9]{1,18}(\.[0-9]{1,18})?$'
            THEN (p ->> 'free_margin')::numeric END AS free_margin,
       CASE WHEN p ->> 'currency' ~ '^[A-Z]{3}$' THEN p ->> 'currency' END AS currency,
       CASE WHEN p ->> 'margin_mode' IN ('RETAIL_NETTING', 'EXCHANGE', 'RETAIL_HEDGING', 'UNKNOWN')
            THEN p ->> 'margin_mode' END AS margin_mode,
       CASE WHEN jsonb_typeof(p -> 'terminal_connected') = 'boolean'
            THEN (p ->> 'terminal_connected')::boolean END AS terminal_connected,
       CASE WHEN jsonb_typeof(p -> 'trade_allowed') = 'boolean'
            THEN (p ->> 'trade_allowed')::boolean END AS trade_allowed,
       CASE WHEN jsonb_typeof(p -> 'positions') = 'array'
            THEN jsonb_array_length(p -> 'positions') END AS open_positions,
       CASE WHEN p ->> 'server_time' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]{8,15}(Z|[+-][0-9]{2}:[0-9]{2})$'
             AND pg_input_is_valid(p ->> 'server_time', 'timestamptz')
            THEN (p ->> 'server_time')::timestamptz END AS server_time
FROM doc;

REVOKE ALL ON tia.account_snapshot_latest FROM PUBLIC;

REVOKE ALL ON ALL TABLES IN SCHEMA tia, lab FROM tia_ui;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA tia, lab FROM tia_ui;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA tia, lab FROM tia_ui;
REVOKE ALL ON SCHEMA lab FROM tia_ui;

GRANT SELECT (kind, declared_at) ON tia.environment TO tia_ui;
GRANT SELECT (service, status, heartbeat_at, version) ON tia.service_states TO tia_ui;
GRANT SELECT (stream, seq, prev_hash, hash, body_json, recorded_at) ON tia.audit_events TO tia_ui;
GRANT SELECT (stream, seq, prev_hash, hash, body_json, recorded_at) ON tia.document_registry TO tia_ui;
GRANT SELECT (stream, seq, prev_hash, hash, body_json, recorded_at) ON tia.loss_budget_journal TO tia_ui;
GRANT SELECT (stream, seq, prev_hash, hash, body_json, recorded_at) ON tia.checkpoint_log TO tia_ui;
GRANT SELECT (state_seq, level, since, recorded_at) ON tia.kill_switch_states TO tia_ui;
GRANT SELECT (account_ref, measured_at_utc, offset_seconds) ON tia.server_clock TO tia_ui;
GRANT SELECT ON tia.queue_summary, tia.account_snapshot_latest TO tia_ui;
```

Puis une garde qui fait échouer toute la migration si un droit de table inattendu subsiste (droit posé à la main,
hérité d'un rôle ou de `PUBLIC`) :

```sql
DO $$ DECLARE extra text; BEGIN
    SELECT string_agg(n.nspname || '.' || c.relname, ', ') INTO extra
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname IN ('tia', 'lab') AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
      AND n.nspname || '.' || c.relname NOT IN ('tia.queue_summary', 'tia.account_snapshot_latest')
      AND has_table_privilege('tia_ui', c.oid, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER');
    IF extra IS NOT NULL THEN
        RAISE EXCEPTION 'droits inattendus de tia_ui : %', extra USING ERRCODE = 'insufficient_privilege';
    END IF;
END $$;
```

### 3.3 Choix de la vue

- **Type au lieu de texte.** Chaque champ est converti en nombre, booléen, instant, ou pris dans une liste fermée. Une
  valeur inattendue devient `NULL`, que l'API affiche « Inconnue ». Aucun texte libre ne traverse la vue.
- **Une charge illisible ne casse pas la vue.** `pg_input_is_valid` (PostgreSQL 16, version du projet) évite qu'une
  seule ligne rende les trois comptes indisponibles.
- **Dernière photographie seulement.** La courbe d'équité demandera sa propre migration.
- **Droits du propriétaire** (`tia_owner`), comme `queue_summary`. `account_snapshots` n'a pas de sécurité par ligne.
- **Aucun `now()`** : l'API compare les instants à son horloge injectée.
- **Ordre total** : deux photographies du même instant donnent toujours le même résultat.
- **Coût** : même parcours de l'index `account_snapshots_latest` qu'aujourd'hui, sous `statement_timeout` de 3 s.

### 3.4 Descente

Elle rend exactement les droits de la révision précédente, donc **rouvre** les accès retirés. Sur une base
persistante, elle demande l'accord du propriétaire (règle de la coordination).

```python
op.execute("DROP VIEW tia.account_snapshot_latest")
op.execute("REVOKE ALL ON ALL TABLES IN SCHEMA tia FROM tia_ui")  # retire aussi les droits par colonne
for table in (*r.ALL_TABLES, "environment", *r.MODEL_TABLES, r.QUEUE_SUMMARY_VIEW):
    op.execute(f"GRANT SELECT ON tia.{table} TO tia_ui")
op.execute("GRANT USAGE ON SCHEMA lab TO tia_ui")
for table in (*r.LAB_REGISTRY_TABLES, "knowledge_visibility", "regime_visibility"):
    op.execute(f"GRANT SELECT ON lab.{table} TO tia_ui")
op.execute("GRANT EXECUTE ON FUNCTION tia.environment_kind(), tia.model_budget_committed(text) TO tia_ui")
```

La liste sera complétée si une migration arrivée entre-temps accorde un droit à `tia_ui`. Le test 6 le détecte.

## 4. Pas d'accès futur implicite

`pg_default_acl` est vide : PostgreSQL n'accorde rien tout seul. Le risque vient du code : `select_roles()` et
`lab_select_roles()` rendent encore `tia_ui`, et une nouvelle migration qui les appelle rouvrirait un accès.

Ces fonctions restent figées, car d'anciennes migrations les lisent. La protection est donc un **test d'égalité sur le
catalogue, à la tête** : tous les droits effectifs de `tia_ui` doivent être exactement ceux du § 3.1. Toute migration
qui ajoute un droit, même involontaire, fait échouer la CI du chantier qui l'écrit.

## 5. Tests prévus

Sur bases jetables, dans `tests/integration/test_pg_ui_grants.py`, sous créneau.

1. **Égalité du catalogue** : pour chaque relation de tout schéma hors système et chaque colonne, les droits effectifs
   (`has_column_privilege`, `has_table_privilege`) valent exactement `UI_COLUMN_GRANTS` et `UI_VIEWS`. De même pour
   les schémas, les séquences, les fonctions hors déclencheurs et les appartenances à un rôle (aucune).
2. **Refus réels sous `tia_ui`** : `SELECT` sur chaque table du « jamais », sur `detail`, sur `payload`, sur `body`, et
   `SELECT *` sur chaque table restreinte : SQLSTATE `42501`. Écritures : refusées.
3. **Vue** : une photographie complète donne les bonnes valeurs. Un `login`, un `server` ou un ticket posé dans la
   charge, y compris dans un champ exposé (`currency`, `balance`), n'apparaît dans aucune colonne.
4. **Charges dégradées** : JSON invalide, tableau, champ absent, nombre géant, `infinity` ou `now` comme instant :
   `NULL` pour ce compte, les autres comptes restent lisibles.
5. **API sous `tia_ui`** : les quatre `GET` lisent toutes leurs sections ; `check_startup` et `check_role` passent ; la
   recalculation des chaînes détecte une altération.
6. **Montée, descente, montée** : droits effectifs avant et après la descente identiques ; base neuve et base migrée
   identiques.
7. **Listes égales** : `margin_mode` de la vue et énumération `MarginMode`.

Révision visée explicite pour 6, conformément à la règle 6 de la coordination ; 1 suit la tête, par définition.

**Tests d'autres chantiers touchés** (aucune modification sans accord) :

| Test | Pourquoi | Modification demandée |
| --- | --- | --- |
| `test_pg_schema.py::test_privilege_matrix_matches_the_roles_module` | attend `SELECT` de table pour `tia_ui` | exclure `tia_ui`, couvert par le test 1 |
| `test_lab_registry_schema.py::test_grants_follow_the_roles_matrix` | idem sur `lab` | idem |
| `test_model_budgets.py::test_table_privileges_match_the_roles_module` et `test_function_privileges_match_the_roles_module` | `MODEL_READERS` et `MODEL_FUNCTION_GRANTS` citent `tia_ui` | idem |

Dans `test_pg_queue_summary.py` (chantier 4), une lecture directe des files passe de « zéro ligne » à « refus ».
`test_lab_visibility.py` n'utilise `tia_ui` que pour des verrous consultatifs : à première lecture, il n'est pas touché.
`docs/runbook/postgresql.md` § 3 est à corriger par la coordination : « `tia_ui` : rien / tout `tia`, schéma `lab` ».

## 6. Ordre de déploiement

La migration et l'API qui lit la vue arrivent dans la même PR. Dans les deux ordres, l'échec est sûr :

| Base | API | Comptes affichés |
| --- | --- | --- |
| ancienne | nouvelle | « Non déployée » (vue absente) |
| nouvelle | ancienne | « Indisponible » (`42501`) |

## 7. Points à trancher par la coordination

1. **`db migrate` ouvre tous les rôles.** La commande donne la connexion à **chaque** rôle de service dont le secret
   existe, `tia_models` compris. Appliquer cette migration par cette voie a donc le même risque que
   `secrets-init`. La procédure ciblée (`procedure-secret-tia-ui.md`) est un préalable à l'application, pas seulement à
   la recette.
2. **Bases voisines de la grappe.** Un rôle PostgreSQL vaut pour toute la grappe. Les bases `traderia_restore_*`
   gardent l'ancienne matrice : si `tia_ui` peut s'y connecter, il y lit tout, numéros de compte compris s'il y en a.
   Je propose, par la coordination, `REVOKE CONNECT ON DATABASE … FROM PUBLIC` sur ces bases, ou leur suppression après
   accord du propriétaire. Je n'ai rien vérifié sur ces bases.
3. **Réglages du rôle**, comme en `0006` et `0008` : `ALTER ROLE tia_ui IN DATABASE … SET
   default_transaction_read_only = on`, `statement_timeout = 10s`, `idle_in_transaction_session_timeout = 30s`.
   Défense en profondeur seulement, car une session peut les changer. Je recommande de les ajouter.
4. **Verrous consultatifs.** Tout rôle peut en prendre, donc gêner les barrières du laboratoire. Les délais de verrou
   existants bornent l'effet. Hors de cette migration.
5. **Modification des quatre tests** listés au § 5.
6. **Réservation du numéro** à l'arrivée.

## 8. Droits minimaux pour « Risques et incidents »

À revoir avant tout travail hors ligne. **Un seul nouvel objet** est nécessaire :

```sql
CREATE VIEW tia.alert_summary WITH (security_barrier = true) AS
SELECT alert_id, raised_at,
       CASE WHEN severity IN (/* valeurs de l'énumération Severity */) THEN severity END AS severity,
       CASE WHEN code ~ '^[A-Z][A-Z0-9_]{2,60}$' THEN code END AS code,
       CASE WHEN pg_input_is_valid(payload, 'jsonb')
            THEN substring(payload::jsonb ->> 'account_ref' FROM '^xm-demo-[a-z0-9-]{1,32}$') END AS account_ref
FROM tia.alerts;
```

`message` et `dedup_key` restent exclus, car ils contiennent du texte libre. L'interface traduit le `code` ; un code
inconnu s'affiche tel quel.

| Besoin de l'écran | Source | Nouveau droit |
| --- | --- | --- |
| Niveau d'arrêt et historique des changements | `kill_switch_states` (§ 2) | aucun |
| Rupture d'une chaîne, service muet, file bloquée | déjà servis par `integrity` et `services` | aucun |
| Nombre de positions, marge, marge libre | `account_snapshot_latest` (§ 2) | aucun |
| Consommation du budget de perte | `loss_budget_journal` (§ 2), chaîne vérifiée d'abord | aucun ; champs affichés à revoir |
| Limites du mandat | `document_registry` (§ 2), chaîne vérifiée d'abord | aucun ; champs affichés à revoir |
| Alertes | `alert_summary` | **la vue ci-dessus** |

Non demandés, avec leur motif :

- **motif et origine d'un arrêt** : texte libre ou charge complète ;
- **`broker_budget_ceilings`** : un plafond sans sa consommation trompe, et la consommation est dans une table interdite ;
- **`evaluation_windows`** : sert à l'évaluation, pas au risque courant ;
- **`cycles`, `cycle_closures`, `risk_decisions`, `compliance_decisions`** : écrans suivants, migrations séparées.

Limites à afficher honnêtement :

- aucune table d'**incidents** n'existe (titre, ouverture, résolution) : la section restera « Non déployée » ;
- aucun service n'écrit encore d'alerte en base : une liste vide ne veut pas dire « aucun incident », et l'écran le dira.
