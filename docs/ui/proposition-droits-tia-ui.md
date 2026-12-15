# Proposition : droits de `tia_ui` réduits aux dix objets lus

**Statut : acceptée dans son principe par la coordination le 2026-12-13, avec quatre corrections (§ 0). Migration
écrite en local (`0015_ui_least_privilege.py`, numéro provisoire, devenu `0012` le 2026-12-15) et éprouvée le 2026-12-13 sur bases jetables
seulement : 305 tests ciblés passés à `962b65e`. Jamais appliquée à `traderia_dev`. La vue du registre (§ 0 bis) a été
ajoutée ensuite et n'a pas encore tourné sur PostgreSQL.** Rebasée le 2026-12-15 sur `main` `2fd5edc` (tête `0011`),
avec la garde de descente du § 3.4 : **aucun test PostgreSQL n'a tourné sur cette version** ; la preuve attendue est la
CI, sur accord de publication. Le code fait foi ; le SQL
ci-dessous en donne la lecture. Publication et application : sur accord du propriétaire seulement.

Décisions du propriétaire (2026-12-12) : dix objets seulement, photographies expurgées par une vue, vérification de
l'audit recalculée par l'API, aucune table de commandes, aucune file brute, aucun bail ni certificat, aucun accès
futur implicite.

## 0. Corrections demandées par la coordination

| Demande | Réponse |
| --- | --- |
| La garde ne voyait pas les droits par colonne | La garde compare chaque colonne à la liste exacte, en lecture et en écriture, dans les deux sens. Elle couvre aussi les séquences, les fonctions et les schémas |
| Nombres en notation scientifique (« 0E-8 ») | Ce format n'arrive jamais : `payload` est écrit en JSON canonique, sans exposant (`core/signing.py`). Un test le prouve sur des photographies de `FakeBroker` (marge nulle, petites et grandes valeurs). Les nombres géants restent refusés |
| Réglages du rôle | Dans la migration, retirés à la descente |
| `RealUnlockDocument` dans `document_registry` | Déjà impossible par le code : le registre n'admet que `Mandate` et `GlobalLossBudget`, et `verify_document` refuse tout document réel. Trois tests échouent si cela change (`tests/unit/test_ui_grants.py`). La limite restante, une insertion SQL directe, est traitée au § 0 bis |

`alert_summary` (§ 8) serait un onzième objet : elle reste une proposition, soumise au propriétaire par la coordination.
L'écran « Risques et incidents » avance avec les dix objets et affiche « Non déployée » pour les alertes.

## 0 bis. Registre des documents : vue expurgée (demande du propriétaire, 2026-12-13)

`tia_ui` ne lit plus la table `tia.document_registry`. Il lit `tia.document_registry_redacted`, qui a les mêmes colonnes.
Le compte reste de **dix objets** : sept tables et trois vues.

Un corps n'est rendu que si toutes ces conditions sont vraies ; sinon il vaut `NULL` :

- le flux est `control.mandates` ou `control.global-budgets` ; un autre nom devient `flux-inattendu-<rang>` ;
- le type est `Mandate` ou `GlobalLossBudget`, et l'enveloppe déclare le même ;
- **toutes** les clés, à toute profondeur, sont celles des contrats ;
- aucun texte ne contient d'espace ni ne dépasse 128 caractères.

| Question | Réponse |
| --- | --- |
| Une insertion SQL d'administrateur passe-t-elle ? | Non : la règle s'applique à la lecture, quel que soit l'auteur de la ligne |
| L'audit reste-t-il indépendant ? | Oui : l'API recalcule chaque empreinte visible et vérifie tout le chaînage. Un corps retenu donne `WITHHELD`, « non démontrée », jamais « vérifiée » |
| Un mandat peut-il être bloqué ? | Non : aucune écriture ne change. C'est pourquoi une contrainte sur la table a été écartée |
| Et si un contrat gagne un champ ? | Un test unitaire échoue et demande une migration de la vue. Sans elle, l'interface dirait « non démontrée » |

Les colonnes `prev_hash` et `hash` ne laissent rien passer d'autre : la `0001` impose 64 chiffres hexadécimaux.

**Limites.** Un numéro posé dans un champ admis (`version`, `doc_id`, `budget_id`, `mandate_id`), comme nombre ou comme
texte sans espace, reste visible : aucune règle de forme ne le distingue d'un autre identifiant. L'empreinte d'un corps retenu reste lisible, car le chaînage en dépend :
elle ne révèle rien directement, mais permet de confirmer une valeur déjà devinée. Les trois autres journaux restent lus en entier.

### Les trois autres journaux : proposition, aucun code

**`audit_events` : pas le même traitement aujourd'hui.** Deux actions écrivent du texte libre :
`order_command.refused` (`detail`, le message du refus) et `order.reconciliation.resolved_by_owner` (`evidence`, saisi
par le propriétaire). La vue retiendrait ces événements. La chaîne d'audit passerait à « non démontrée » dès le premier
ordre refusé, et pour toujours, car rien ne s'y efface. On perdrait l'audit indépendant pour le protéger.
Assouplir la règle des textes ferait l'inverse : elle laisserait passer un numéro de compte.

La bonne correction est à la source, en trois temps :

1. les chantiers propriétaires remplacent `detail` et `evidence` par un code fermé, et gardent le texte hors du journal
   que lit l'interface ;
2. chaque action déclare ses clés dans une liste fermée ; un test refuse une action ou une clé non déclarée ;
3. une migration remplace alors la table par une vue, avec la même règle qu'ici, par action.

**Le moment compte** : à faire avant les premiers ordres de démo. Après, les événements déjà écrits resteraient retenus,
et il faudrait ouvrir un nouveau flux. L'étape 1 touche `control/issuance.py` et `mt5/reconcile.py` : à la coordination
de l'attribuer.

**`loss_budget_journal` et `checkpoint_log` : même traitement possible tout de suite.** Leurs formes sont fermées (deux
types d'enregistrement pour l'un, six champs pour l'autre) et sans texte libre. Je propose de les joindre à la migration
de l'étape 3, pour ne pas rouvrir la `0012` après sa revue.

**En attendant**, le risque est borné : l'API ne renvoie jamais un corps, aucun écran n'en lit, `tia_ui` ne sert qu'à
cette API en boucle locale, et l'écriture masque les clés sensibles connues.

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
| `tia.audit_events`, `tia.loss_budget_journal`, `tia.checkpoint_log`, et la vue `tia.document_registry_redacted` | `stream`, `seq`, `prev_hash`, `hash`, `body_json`, `recorded_at` | `body` (copie `jsonb`) |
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

Depuis le 2026-12-13, la vue du § 0 bis retient ce document même s'il entrait dans la base.

## 3. DDL

Numéro : **`0012`**, réservé par la coordination le 2026-12-15 (tête réelle de `main` + 1). Le numéro `0015` était
provisoire ; parent : `0011`, tête de `main` au 2026-12-15.

### 3.1 Constantes (`roles.py`, ajoutées à la fin ; les précédentes restent figées)

```python
UI_ROLE: Final = "tia_ui"
_CHAIN_COLUMNS: Final = ("stream", "seq", "prev_hash", "hash", "body_json", "recorded_at")
UI_COLUMN_GRANTS: Final[Mapping[str, tuple[str, ...]]] = {
    "environment": ("kind", "declared_at"),
    "service_states": ("service", "status", "heartbeat_at", "version"),
    "audit_events": _CHAIN_COLUMNS,
    "loss_budget_journal": _CHAIN_COLUMNS,
    "checkpoint_log": _CHAIN_COLUMNS,
    "kill_switch_states": ("state_seq", "level", "since", "recorded_at"),
    "server_clock": ("account_ref", "measured_at_utc", "offset_seconds"),
}
UI_VIEW_COLUMNS = {"queue_summary": ..., "account_snapshot_latest": ..., "document_registry_redacted": ...}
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
       CASE WHEN jsonb_typeof(p -> 'margin') = 'string' AND p ->> 'margin' ~ '^-?[0-9]{1,18}(\.[0-9]{1,18})?$' THEN (p ->> 'margin')::numeric END AS margin,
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
       CASE WHEN p ->> 'server_time' ~ '^20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9:.]{8,15}(Z|[+-][0-9]{2}:[0-9]{2})$'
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
GRANT SELECT (stream, seq, prev_hash, hash, body_json, recorded_at) ON tia.loss_budget_journal TO tia_ui;
GRANT SELECT (stream, seq, prev_hash, hash, body_json, recorded_at) ON tia.checkpoint_log TO tia_ui;
GRANT SELECT (state_seq, level, since, recorded_at) ON tia.kill_switch_states TO tia_ui;
GRANT SELECT (account_ref, measured_at_utc, offset_seconds) ON tia.server_clock TO tia_ui;
GRANT SELECT ON tia.queue_summary, tia.account_snapshot_latest, tia.document_registry_redacted TO tia_ui;
```

Puis une garde compare les droits **effectifs** à la liste exacte et annule toute la migration au moindre écart, en
nommant chaque objet fautif :

- colonnes lisibles en trop ou manquantes, colonnes modifiables ;
- droits de table (`DELETE`, `TRUNCATE`, `TRIGGER`, ou `SELECT` sur une table entière) ;
- séquences, fonctions, `USAGE` sur `lab`, `CREATE` sur un schéma.

Les droits reçus par `PUBLIC` ou par un autre rôle comptent : retirer les droits nominatifs ne suffirait pas.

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

Règle acceptée par la coordination le 2026-12-14 (`proposition-vues-comptes.md`), écrite au rebasage sur `2fd5edc` :

1. Elle verrouille d'abord les cinq tables qui portent l'identité du compte (`roles.UI_IDENTITY_TABLES` :
   `account_snapshots`, `deals`, `order_commands`, `management_commands`, `symbol_specs`), en mode `SHARE`, dans cet
   ordre. La migration du chantier 1 prend les mêmes verrous dans le même ordre.
2. Elle **refuse** dès que l'une contient une ligne (SQLSTATE `55000`). Le message nomme la table, jamais son contenu ni
   un nombre de lignes. Le verrou tient jusqu'à la fin de la transaction : aucune ligne ne peut arriver entre le
   contrôle et les droits rendus.
3. Sur des tables vides, elle rend les droits de la révision précédente **sauf la lecture de ces cinq tables** : elle ne
   rend jamais l'accès brut au numéro ni au serveur.
4. Sur une base persistante, elle demande l'accord du propriétaire.

```python
op.execute("SET LOCAL ROLE tia_owner")
for table in r.UI_IDENTITY_TABLES:
    op.execute(f"LOCK TABLE tia.{table} IN SHARE MODE")
op.execute(REFUSE_IF_IDENTITY_ROWS)  # DO $$ … EXISTS … RAISE … tia.<table> … $$, avant tout changement de droits
op.execute("DROP VIEW tia.account_snapshot_latest, tia.document_registry_redacted")
# REVOKE ALL sur tables, séquences et fonctions de tia et lab, puis USAGE retiré sur lab
for table in (*r.ALL_TABLES, "environment", *r.MODEL_TABLES, r.QUEUE_SUMMARY_VIEW):
    if table not in r.UI_IDENTITY_TABLES:
        op.execute(f"GRANT SELECT ON tia.{table} TO tia_ui")
op.execute("GRANT USAGE ON SCHEMA lab TO tia_ui")
for table in (*r.LAB_REGISTRY_TABLES, *r.LAB_VISIBILITY_TABLES):
    op.execute(f"GRANT SELECT ON lab.{table} TO tia_ui")
op.execute("GRANT EXECUTE ON FUNCTION tia.environment_kind(), tia.model_budget_committed(text) TO tia_ui")
```

La liste sera complétée si une migration arrivée entre-temps accorde un droit à `tia_ui`. Le test 6 le détecte. Relues le
2026-12-13 : la `0010` (`main`) et la `0011` (`57b0368`) ne lui accordent rien. La liste reste donc exacte.

## 4. Pas d'accès futur implicite

`pg_default_acl` est vide : PostgreSQL n'accorde rien tout seul. Le risque vient du code : `select_roles()` et
`lab_select_roles()` rendent encore `tia_ui`, et une nouvelle migration qui les appelle rouvrirait un accès.

Ces fonctions restent figées, car d'anciennes migrations les lisent. La protection est donc un **test d'égalité sur le
catalogue, à la tête** : tous les droits effectifs de `tia_ui` doivent être exactement ceux du § 3.1. Toute migration
qui ajoute un droit, même involontaire, fait échouer la CI du chantier qui l'écrit.

## 5. Tests prévus

Sur bases jetables, dans `tests/integration/test_pg_ui_grants.py`, sous créneau.

1. **Égalité du catalogue** : pour chaque relation de tout schéma hors système et chaque colonne, les droits effectifs
   (`has_column_privilege`, `has_table_privilege`) valent exactement `UI_COLUMN_GRANTS` et `UI_VIEW_COLUMNS`. De même pour
   les schémas, les séquences, les fonctions hors déclencheurs et les appartenances à un rôle (aucune).
2. **Refus réels sous `tia_ui`** : `SELECT` sur chaque table du « jamais », sur `detail`, sur `payload`, sur `body`, et
   `SELECT *` sur chaque table restreinte : SQLSTATE `42501`. Écritures : refusées.
3. **Vue** : une photographie complète donne les bonnes valeurs. Un `login`, un `server` ou un ticket posé dans la
   charge, y compris dans un champ exposé (`currency`, `balance`), n'apparaît dans aucune colonne.
4. **Charges dégradées** : JSON invalide, tableau, champ absent, nombre géant, `infinity` ou `now` comme instant :
   `NULL` pour ce compte, les autres comptes restent lisibles.
5. **API sous `tia_ui`** : les quatre `GET` lisent toutes leurs sections ; `check_startup` et `check_role` passent ; la
   recalculation des chaînes détecte une altération.
6. **Montée, descente, montée** : après la descente, droits effectifs de la révision précédente moins les cinq tables
   d'identité ; après la remontée, identiques à la première montée. Descente refusée avec une ligne dans chacune des
   cinq tables, droits inchangés ; insertion en cours : la descente attend, puis refuse ; un droit `PUBLIC` sur l'une
   d'elles fait échouer la garde de la montée ; un numéro et un serveur témoins absents des réponses et des journaux.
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

## 7. Points tranchés par la coordination (2026-12-13)

1. **`db migrate`** n'ouvrira plus aucun rôle. La coordination écrit `cli/db.py` sur une branche à part et reprend les
   commandes ciblées de `procedure-secret-tia-ui.md`. La condition « `role-open` refuse si la révision est antérieure à
   la réduction » viendra dans la PR de cette migration, quand son numéro sera fixé.
2. **Bases voisines `traderia_restore_*`** : `tia_ui` peut s'y connecter. Selon le relevé de la coordination, aucune ne
   contient de photographie de compte. Retrait de `CONNECT` : étude à part (PR de documentation distincte), accord séparé.
3. **Réglages du rôle** : dans la migration.
4. **Verrous consultatifs** : hors de cette migration.
5. **Tests des autres chantiers** : `tia_ui` sort des matrices citées au § 5, dans le même commit que le test d'égalité.
6. **Rôles ouverts** (relevé de la coordination en lecture seule) : `tia_agent`, `tia_control`, `tia_exec`, `tia_lab`,
   `tia_ops`, `tia_strategy` et `tia_ui` ont la connexion ; `tia_models`, `tia_sources` et `tia_owner` ne l'ont pas.

## 8. Droits minimaux pour « Risques et incidents »

La proposition complète de la vue des alertes viendra dans une PR de documentation distincte ; elle primera sur l'extrait ci-dessous.

**Un seul nouvel objet** serait nécessaire. Il attend l'accord du propriétaire, qui a validé dix objets :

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
| Limites du mandat | `document_registry_redacted` (§ 0 bis), chaîne vérifiée d'abord | aucun ; champs affichés à revoir |
| Alertes | `alert_summary` | **la vue ci-dessus** |

Non demandés, avec leur motif :

- **motif et origine d'un arrêt** : texte libre ou charge complète ;
- **`broker_budget_ceilings`** : un plafond sans sa consommation trompe, et la consommation est dans une table interdite ;
- **`evaluation_windows`** : sert à l'évaluation, pas au risque courant ;
- **`cycles`, `cycle_closures`, `risk_decisions`, `compliance_decisions`** : écrans suivants, migrations séparées.

Limites à afficher honnêtement :

- aucune table d'**incidents** n'existe (titre, ouverture, résolution) : la section restera « Non déployée » ;
- aucun service n'écrit encore d'alerte en base : une liste vide ne veut pas dire « aucun incident », et l'écran le dira.
