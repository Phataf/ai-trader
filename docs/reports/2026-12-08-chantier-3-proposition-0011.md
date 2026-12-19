# Proposition de schéma : migration 0011 (provisoire), quarantaine persistante des sources (chantier 3)

Date : 2026-12-08. Statut : **proposition revue par la coordination le 2026-12-08 (Q1 et Q2 acceptées, compléments
intégrés ci-dessous) ; Q3 : rôle `tia_sources` accepté en principe par le propriétaire le 2026-12-08, sous réserve
de l'approbation de cette DDL et de la matrice de droits ci-dessous. DDL écrite sur la branche locale
`lot3/quarantaine-0011`. **Une première version a été exécutée par erreur le 2026-12-08 (environ 20:46 à
20:59 UTC), sans créneau ni revue de la DDL, sur des bases jetables du PostgreSQL local : `pytest -m "not demo"` inclut
les tests d'intégration. Résultat : 22 échecs, non retenu comme validation ; le rôle de grappe `tia_sources` a
été créé ; la coordination l'a vérifié en lecture seule : sans connexion, sans attribut dangereux, sans mot de passe ni
appartenance, propriétaire d'aucun objet.**

Après six corrections, la DDL et la matrice de droits sont **acceptées par la coordination le 2026-12-12 (`ba790ce`),
pour une exécution sur des bases jetables seulement**. **La suite PostgreSQL complète est verte le 2026-12-13 au commit
`40e2d52`** (section Tests). Publier la branche, la fusionner et appliquer la migration à `traderia_dev` restent trois
accords distincts du propriétaire.

La 0010 (chantier 2) est sur `main` depuis le 2026-12-13 : la 0011 la suit (`down_revision = "0010"`). Son numéro
devient définitif à l'arrivée sur `main`.

## Objet

`traderia.sources.store.QuarantineStore` (en mémoire, jalon 3.2) applique les refus de l'ADR 0038 § 2 et § 5. Cette
migration en donne la version PostgreSQL, pour que la quarantaine survive au redémarrage et que le laboratoire et
l'agent lisent les mêmes contenus avec la même règle de visibilité (option C). La table refuse elle-même ce que le
magasin refuse : un service qui contournerait le code Python ne peut pas écrire une chaîne incohérente.

## Schéma proposé

Extrait lisible ; la migration fait foi. Chaque `CHECK` y porte un nom (`source_items_<règle>`) et double une règle du
déclencheur `c_rules`, présence des colonnes obligatoires comprise.

```sql
-- Contenus collectés : ajout seul, données non fiables, jamais des instructions.
CREATE TABLE tia.source_items (
    item_id uuid PRIMARY KEY,
    chain_id uuid NOT NULL,                       -- item_id de la révision 1 de la chaîne
    source_id text NOT NULL CHECK (...),                     -- motif et longueur (2 à 64) de Slug
    kind text NOT NULL CHECK (kind IN (...SourceKind...)),
    data_origin text NOT NULL CHECK (data_origin IN ('EXTERNAL_HISTORICAL', 'SIMULATED')),  -- jamais XM
    acquisition text NOT NULL CHECK (acquisition IN ('LIVE', 'HISTORICAL_DOWNLOAD', 'SIMULATED')),
    availability_basis text NOT NULL CHECK (availability_basis IN ('OBSERVED_FETCH', 'OFFICIAL_VINTAGE', 'PROVIDER_CLAIM')),
    fetched_at timestamptz NOT NULL,
    published_at timestamptz,
    available_at timestamptz NOT NULL,
    revision integer NOT NULL CHECK (revision >= 1),
    supersedes uuid UNIQUE REFERENCES tia.source_items (item_id),   -- UNIQUE : pas de branche
    vintage date,
    external_ref text CHECK (char_length(external_ref) BETWEEN 1 AND 300),
    title text CHECK (char_length(title) <= 500),
    body text NOT NULL CHECK (char_length(body) <= 100000 AND octet_length(body) <= 400000),
    url text CHECK (char_length(url) <= 2000 AND url ~ '^https?://'),
    symbols text[] NOT NULL DEFAULT '{}' CHECK (...),       -- 50 au plus, chacun au format Symbol (32 caractères)
    language text NOT NULL CHECK (char_length(language) BETWEEN 2 AND 8),
    content_sha256 text NOT NULL CHECK (...),                 -- recalculé comme SourceItem.digest
    rights jsonb NOT NULL CHECK (...),  -- storage et automated_collection : booléen JSON true exigé, à la collecte,
                                                   -- preuve et date de lecture présentes
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),     -- horloge de la base
    CHECK ((revision = 1) = (supersedes IS NULL)),
    CHECK (revision = 1 OR external_ref IS NOT NULL),
    CHECK (revision > 1 OR chain_id = item_id),
    CHECK (recorded_at >= fetched_at),
    CHECK ((data_origin = 'SIMULATED') = (acquisition = 'SIMULATED')),
    -- correction du 2026-12-08 : implications, comme SourceItem._coherence (une équivalence refusait des contenus
    -- simulés valides)
    CHECK (acquisition <> 'LIVE' OR (availability_basis = 'OBSERVED_FETCH' AND available_at = fetched_at)),
    CHECK (acquisition <> 'HISTORICAL_DOWNLOAD' OR availability_basis <> 'OBSERVED_FETCH'),
    CHECK (available_at <= fetched_at),
    CHECK (availability_basis <> 'OFFICIAL_VINTAGE' OR vintage IS NOT NULL),
    CHECK (supersedes IS DISTINCT FROM item_id)
);
-- Une seule chaîne par référence externe d'une source.
CREATE UNIQUE INDEX source_items_one_chain ON tia.source_items (source_id, external_ref) WHERE revision = 1;
CREATE INDEX source_items_by_hash ON tia.source_items (source_id, content_sha256);   -- déduplication (non unique)
CREATE INDEX source_items_by_kind ON tia.source_items (kind, available_at);
```

### Chaîne de révisions

Un déclencheur `BEFORE INSERT` (`tia.check_source_succession`, `search_path` figé) vérifie, pour `supersedes` non nul,
que la révision précédente a la même source, le même type, la même provenance (une révision `SIMULATED` ne masque
jamais un contenu `EXTERNAL_HISTORICAL`), la même référence externe, `revision = n - 1`, et recopie
son `chain_id` (l'appelant ne choisit pas la chaîne : valeur fournie différente → refus). `UNIQUE (supersedes)` refuse
la branche, l'index partiel la seconde chaîne. Les messages d'erreur citent la règle, jamais le contenu.

Le hachage n'est pas unique : une révision peut revenir à une valeur antérieure (macroéconomie). La déduplication reste
au gestionnaire (`SourceManager`), qui la consulte par l'index `source_items_by_hash`.

### Refus sans citer le contenu

Sur une violation de contrainte, PostgreSQL ajoute « Failing row contains (...) » : il y cite les colonnes lisibles par
le rôle **et les valeurs que l'instruction vient d'insérer**. Retirer le droit de lecture ne suffit donc pas. Les règles
sont écrites une seule fois (`RULES`, `REQUIRED`) et servent deux fois : déclencheur `c_rules`
(`tia.check_source_rules`), qui refuse en ne citant que le nom de la règle, puis contraintes `CHECK` et `NOT NULL`,
second verrou. Limite : une violation d'unicité cite la clé (`source_id`, `external_ref`), donc la référence donnée par
le fournisseur, jamais le titre, le corps ni l'adresse. `PgQuarantineStore` traduit toute erreur de la base en erreur typée
(code SQLSTATE et nom de règle seulement), levée hors du bloc `except` : ni cause, ni contexte. Le gestionnaire remplace
par son empreinte toute référence qui peut porter un jeton (`?`, `#`, `@`) ou dépasse 300 caractères
(`adapter.safe_external_ref`).

### Magasin et lecteur (`sources/pg_store.py`, `sources/pg_reader.py`)

- Une réponse = une transaction : un contenu refusé annule toute la réponse. Le magasin en mémoire fait de même.
- Deux collecteurs sur une même référence : l'index unique tranche. Le perdant reçoit `QuarantineConflictError`, relit
  la chaîne et retente **une fois**, sans nouvel appel à la source ; un second conflit arrête la collecte, sans secours.
- Quarantaine injoignable : `QuarantineUnavailableError` remonte à l'appelant ; ce n'est pas une panne de la source.
- Un caractère NUL refuse la réponse (gestionnaire et les deux magasins) : PostgreSQL ne sait pas le garder.
- Le lecteur exige les usages voulus et retient tout contenu dont les droits ne les couvrent pas, à la collecte comme
  aujourd'hui. Il rend `SourceReadUnavailableError` sur toute erreur, sans la citer, et dès qu'un contenu enregistré
  n'a pas de marque de visibilité, quelle que soit sa source.
- **Sémantique de la déduplication**, par source :

  | Contenu reçu | Résultat |
  | --- | --- |
  | Référence connue, même empreinte que la dernière révision | doublon, rien n'est écrit |
  | Référence connue, empreinte différente | révision suivante de la chaîne |
  | Deux références différentes, même empreinte | deux contenus : ce sont deux publications |
  | Sans référence, empreinte déjà connue de cette source (avec ou sans référence) | doublon, rien n'est écrit |
  | Même empreinte venue d'une autre source | deux contenus ; le regroupement se fait après, à la lecture |

  Sans référence, aucun index ne départage : le magasin prend un verrou consultatif par source, tenu jusqu'à la
  validation, puis relit l'empreinte dans la même transaction. La garantie est donc atomique pour tout écrivain qui
  passe par le magasin, sans changer la DDL acceptée ; un `INSERT` direct sous `tia_sources` ne la subirait pas.
  Conséquence assumée : un contenu sans référence qui revient à une ancienne version est vu comme un doublon.
- Limites connues : une horloge de service en avance sur la base fait refuser la réponse (`recorded_after_fetch`) ; une lecture charge
  toutes les chaînes visibles du filtre.

### Ajout seul

Déclencheur `BEFORE UPDATE OR DELETE` qui refuse, comme les tables `APPEND_ONLY` de la 0001 ; aucun droit `UPDATE`,
`DELETE` ni `TRUNCATE`. Constantes propres à la 0011 dans `roles.py` (celles de la 0001 restent figées).

### Visibilité après validation (barrière de la 0006)

`recorded_at` est l'instant d'insertion : une ligne d'une transaction lente porte un `recorded_at` passé sans être
visible. Même mécanisme que la 0006 :

- `tia.source_item_visibility (item_id PK REFERENCES tia.source_items, recorded_at, visible_from,
  CHECK (visible_from >= recorded_at))`, en ajout seul, sans droit d'insertion ;
- `tia.mark_source_visible()` (`SECURITY DEFINER`, `search_path` et `lock_timeout` figés), déclencheur de contrainte
  différé : prend la barrière en partagé puis horodate `visible_from = clock_timestamp()` ; garde `BEFORE INSERT` à la
  profondeur 2 ;
- lecture : aucune fonction propre. Le lecteur prend lui-même la barrière en exclusif
  (`pg_advisory_xact_lock(20261208, 11)`) dans une transaction courte et relève `L = clock_timestamp()`, comme
  `PgLabReader.fence()` pour la 0006 ; un verrou consultatif ne demande aucun droit. Un lecteur ne sert qu'un instant
  `t <= L - VISIBILITY_MARGIN`. Visible à `t` : `visible_from <= t` **et** `available_at <= t`, dernière révision de
  chaque chaîne.

**Q1, acceptée :** barrière propre aux sources, `SOURCES_COMMIT_FENCE` (clé à deux entiers, par exemple
`(20261208, 11)`), sans contention avec l'écriture des connaissances. Ordre d'acquisition unique, documenté dans
`roles.py` : **laboratoire, puis sources**, pour tout chemin qui prend les deux. Un test prouve qu'aucun chemin ne les
prend dans l'ordre inverse (inventaire des fonctions qui prennent une barrière, comme le test d'ordre des verrous de
la 0008).

Marge des lecteurs : `PgQuarantineReader` emploie directement `core.ports.VISIBILITY_MARGIN` (5 s), sans seconde
constante. Justification, identique à la 0006 : la barrière prouve la visibilité de tout ce qui est marqué avant `L` ;
la marge absorbe en plus l'écart entre l'horloge du service et celle de la base, sans être la preuve.

Limite du corps : 100 000 caractères (contrat `ItemText`) **et** 400 000 octets. Un caractère UTF-8 tient en 4 octets
au plus, donc la limite d'octets découle de la première ; elle est écrite quand même pour borner le stockage si le
contrat changeait un jour sans la table.

### Environnement (ADR 0034 § 3) et entrée `ENVIRONMENT_EXEMPT`

La garde de la 0003 n'accepte que des lignes XM dans une base `OPERATIONAL` ; un contenu de source n'est jamais XM.
`source_items` porte donc une entrée explicite dans `ENVIRONMENT_EXEMPT`, avec ce motif : « contenu externe, jamais
une observation XM (refusé par contrat et par contrainte) ; garde propre à la table ». Cette garde propre, un
déclencheur qui lit `tia.environment`, refuse :

- dans une base `OPERATIONAL` : `SIMULATED` (un contenu de fournisseur factice n'entre jamais dans la base des
  services) ;
- dans une base `SIMULATION` : rien de plus que les contraintes (les rejeux utilisent `EXTERNAL_HISTORICAL` et
  `SIMULATED`).

**Q2, acceptée telle quelle.** Un test prouve que la garde se déclenche dans une base `OPERATIONAL`.

### Rôles et droits

- Écrivain : rôle `tia_sources`, service de collecte des sources, le seul qui parle aux fournisseurs externes (accepté
  en principe par le propriétaire le 2026-12-08). Hors de `SERVICE_ROLES`, listé dans `ALL_SERVICE_ROLES`, comme
  `tia_models` : la 0001 et la 0003 lisent `SERVICE_ROLES` à l'exécution, et une base neuve ne doit pas recevoir des
  droits qu'une base migrée n'aurait pas. La 0011 crée le rôle en `NOLOGIN` s'il manque et ne touche
  **jamais** à `LOGIN` sur un rôle existant : une montée dans une autre base de la grappe ne coupe pas le service. Les
  attributs dangereux (`SUPERUSER`, `CREATEDB`, `CREATEROLE`, `REPLICATION`, `BYPASSRLS`) sont retirés s'ils sont
  présents, et seulement alors ; une appartenance, dans un sens ou dans l'autre, fait refuser la montée. Délais par
  base (`SOURCES_ROLE_TIMEOUTS` : instruction 30 s, transaction inactive 30 s, verrou 10 s). La connexion et le mot de
  passe relèvent du coffre et de l'exploitation, hors de la migration.
- Lecteurs, `SELECT` seulement : `tia_agent`, `tia_lab`, `tia_ops`. `tia_ui` n'en est pas : SQL ne peut pas imposer le
  droit `DISPLAY` ; il viendra avec le jalon 4.x qui en a besoin.
- Fonctions de la 0011 : `search_path` figé à `pg_catalog, tia, pg_temp` (`pg_temp` en dernier, explicitement, comme
  la 0008) ; `EXECUTE` retiré à `PUBLIC` ; aucune n'est accordée à un rôle. Un déclencheur s'exécute sans droit
  `EXECUTE` de l'appelant. Seule `tia.mark_source_visible()` est `SECURITY DEFINER` (propriétaire `tia_owner`).
- Aucun privilège par défaut (`ALTER DEFAULT PRIVILEGES`) n'existe dans les migrations : une table neuve n'a que les
  droits accordés explicitement ci-dessous.
- Limite assumée : SQL ne connaît pas les droits **actuels** des sources (descripteurs en configuration). Le contrôle
  d'usage (`RightsPolicy`, le plus restrictif des droits à la collecte et des droits actuels) reste dans le port de
  lecture de `traderia.sources` (`SourceReadPort`, PR #44). L'API ne sert que ce qui a le droit `DISPLAY`, l'agent ne
  reçoit que ce qui a `ALGORITHMIC_USE` ou `TRADING_DECISION` d'une source `ACTIVE`. Un contenu sans ces droits ne
  contribue à aucune décision.
- Limite assumée : un verrou consultatif n'est soumis à aucun droit. Tout rôle connecté peut prendre la barrière en
  exclusif ; l'effet est un refus des écrivains après 5 s (échec fermé, transaction annulée, aucun contenu sans
  marque), jamais une atteinte à l'intégrité. Même propriété que la barrière de la 0006.

### Matrice des droits (constantes `roles.SOURCES_*`, test d'égalité avec le catalogue)

Légende : ✔ accordé ; — refusé, avec le test négatif qui le prouve. « Autres services » : `tia_exec`, `tia_control`,
`tia_strategy`, `tia_models`, `tia_ui`.

| Objet | Privilège | `tia_sources` | lecteurs (`tia_agent`, `tia_lab`, `tia_ops`) | autres services | `PUBLIC` |
|---|---|---|---|---|---|
| schéma `tia` | `USAGE` | ✔ (0011) | ✔ (0001) | ✔ (0001, 0008) | — |
| `tia.source_items` hors contenu | `SELECT` | ✔ par colonne (`SOURCES_WRITER_COLUMNS` : succession, déduplication) | ✔ | — N1 | — N1 |
| `tia.source_items` : `title`, `body`, `url` | `SELECT` | — N14 | ✔ | — N1 | — N1 |
| `tia.source_items` | `INSERT` | ✔ | — N2 | — N2 | — N2 |
| `tia.source_items` | `UPDATE`, `DELETE` | — N3 (droit absent et déclencheur) | — N3 | — N3 | — |
| `tia.source_items` | `TRUNCATE` | — N4 (droit absent et déclencheur) | — N4 | — N4 | — |
| `tia.source_items` | `REFERENCES`, `TRIGGER` | — N5 | — N5 | — N5 | — |
| `tia.source_item_visibility` | `SELECT` | — N6 | ✔ | — N6 | — |
| `tia.source_item_visibility` | `INSERT` | — N7 (droit absent ; garde de profondeur 2 en plus) | — N7 | — N7 | — |
| `tia.source_item_visibility` | `UPDATE`, `DELETE`, `TRUNCATE` | — N3, N4 | — | — | — |
| `tia.environment` | `SELECT` | ✔ (0011) | ✔ (0003) | ✔ (0003), sauf `tia_models` | — |
| `tia.environment_kind()` | `EXECUTE` | ✔ (0011) | ✔ (0003) | ✔ (0003), sauf `tia_models` | — (0003) |
| `tia.check_source_succession()`, `tia.check_source_rules()`, `tia.guard_source_environment()`, `tia.guard_source_visibility_mark()`, `tia.mark_source_visible()` | `EXECUTE` | — N8 | — N8 | — N8 | — N8 |
| toute autre table de `tia` (intentions, ordres, comptes, files, budgets, appels de modèles…) | tout | — N9 | inchangé | inchangé | — |
| schéma `lab` et ses tables | `USAGE`, tout | — N10 | inchangé | inchangé | — |
| fonctions du courtier, des budgets, des modèles, des files (0002, 0005, 0007, 0008, 0009) | `EXECUTE` | — N11 | inchangé | inchangé | — |
| attributs du rôle (`LOGIN` : absent à la création, ouvert par l'exploitation) | `SUPERUSER`, `CREATEDB`, `CREATEROLE`, `REPLICATION`, `BYPASSRLS` | — N12 | inchangé | inchangé | — |
| appartenance | membre d'un rôle, ou rôle dont il est membre | — N12 | inchangé | inchangé | — |
| schéma `tia` | `CREATE` | — N13 | — | — | — |

Tests négatifs (intégration, créneau demandé), chacun exécuté sous `SET ROLE` du rôle visé, sur une base jetable :

- **N1** : `SELECT` sur `source_items` refusé à `tia_exec`, `tia_control`, `tia_strategy`, `tia_models` et `tia_ui`
  (`insufficient_privilege`) ; catalogue pour `PUBLIC`.
- **N2** : `INSERT` sur `source_items` refusé à chaque lecteur et à chaque autre service.
- **N3** : `UPDATE` et `DELETE` refusés à `tia_sources` sur `source_items` (droit absent) ; et, pour prouver le
  déclencheur indépendamment des droits, refusés au propriétaire `tia_owner` sur les deux tables.
- **N4** : `TRUNCATE` refusé à `tia_sources`, puis au propriétaire (déclencheur `no_truncate`), sur les deux tables.
- **N5** : catalogue : `has_table_privilege` faux pour `REFERENCES` et `TRIGGER` sur les deux tables, pour tous les
  rôles de service.
- **N6** : `SELECT` sur `source_item_visibility` refusé à `tia_sources` (l'écrivain n'apprend pas l'instant de
  lecture) et aux autres services.
- **N7** : `INSERT` direct d'une marque refusé à `tia_sources` (`insufficient_privilege`) ; refusé au propriétaire
  hors déclencheur par la garde de profondeur ; une ligne insérée puis annulée ne laisse aucune marque.
- **N8** : `EXECUTE` des cinq fonctions de déclencheur refusé à tous les rôles de service et à `PUBLIC` (catalogue).
- **N9** : `tia_sources` : `SELECT` refusé sur chaque table de `tia` autre que `source_items` et `environment`
  (inventaire du catalogue, pas une liste écrite à la main), `INSERT` refusé sur chacune.
- **N10** : `tia_sources` : `USAGE` sur `lab` faux, `SELECT` sur `lab.results` refusé.
- **N11** : `tia_sources` : hors des aides ouvertes à `PUBLIC` par des migrations antérieures, `EXECUTE` sur
  `environment_kind()` seulement ; aucune fonction `SECURITY DEFINER` exécutable (inventaire du catalogue).
- **N12** : `pg_roles` : `tia_sources` sans attribut dangereux ; `pg_auth_members` vide dans les deux sens ;
  délais par base égaux à `SOURCES_ROLE_TIMEOUTS`.
- **N13** : `CREATE` sur le schéma `tia` refusé à `tia_sources`.
- **N14** : `has_column_privilege` faux pour `title`, `body` et `url`, vrai pour toutes les autres colonnes.
- **Création du rôle**, sur des rôles jetables au nom aléatoire, dans une transaction toujours annulée (aucun rôle
  `tia_*` modifié) : absent = créé sans connexion ; `LOGIN` conservé ; attributs dangereux retirés ; appartenance
  refusée dans les deux sens.
- **Égalité** : l'ensemble des privilèges du catalogue sur les objets de la 0011 est égal à `SOURCES_TABLE_GRANTS` et
  `SOURCES_FUNCTION_GRANTS`, ni plus ni moins ; identité du rôle sur base neuve, base migrée et base re-migrée
  (descente puis montée), comme pour `tia_models`.

### Descente

Refusée si une ligne existe dans `source_items` ou `source_item_visibility` (aucune perte silencieuse d'un contenu
déjà vu par un lecteur).

## Tests (`tests/integration/test_source_quarantine.py`, créneau demandé à chaque exécution)

Exécution ciblée du 2026-12-13 (bases jetables, commit `9c4fe61`) : **177 réussis, 1 échec** sur 178, en 5 min 38. L'échec
venait du magasin, pas de la DDL : une révision sans référence au contenu déjà connu était vue comme un doublon au lieu
d'être refusée pour sa succession. Après correction, même liste de fichiers au commit `5514328` : **180 réussis sur 180**, en
5 min 58, la 0011 suivant alors la 0009.

**Suite complète du 2026-12-13**, après le rebase sur la 0010, au commit `40e2d52e08b25ac57f5bd8112223c2a42a3440ac`, créneau
exclusif, bases jetables seulement, de 08:14:56 à 08:29:29 UTC :

```
TRADERIA_TEST_PG_REQUIRED=1 uv run pytest -m "not demo" -v -ra --tb=long -p no:cacheprovider
3033 passed, 1 skipped, 3 deselected
```

Le test ignoré est `tests/unit/test_vault.py:37` (refus hors Windows). Aucune base laissée par l'exécution. Journal conservé
localement (`Documents\tia-journaux\0011-full-40e2d52.log`), sha256
`f90be80904b103e22b9a84562653eb3551aba8cab7a1bb229b4f54da509aa848`.

L'équivalence est écrite : `tests/quarantine_scenarios.py` rejoue les mêmes scénarios contre
`QuarantineStore` (hors ligne) et `PgQuarantineStore` (`tests/integration/test_sources_pg_quarantine.py`).

- Messages d'erreur : aucun ne contient le titre, le corps ou l'URL du contenu refusé (test sur chaque refus).
- Parité : mêmes cas limites acceptés et refusés par le contrat et par la table (`tests/source_item_cases.py`).
- Refus : droit de conservation absent, origine XM, révision orpheline, d'une autre source, d'un autre type ou d'une
  autre référence, saut de révision, branche, seconde chaîne, `chain_id` fourni faux, `UPDATE`, `DELETE`.
- Visibilité : transaction lente invisible avant validation, transaction annulée jamais marquée, insertion directe
  d'une marque refusée, lecture servie à `L - marge`.
- Environnement : `SIMULATED` refusé en `OPERATIONAL` (la garde se déclenche) ; `EXTERNAL_HISTORICAL` et `SIMULATED`
  acceptés en `SIMULATION`.
- Barrières : aucun chemin ne prend la barrière des sources avant celle du laboratoire.
- Rôles : matrice ci-dessus, tests N1 à N14 et égalité avec le catalogue.
- Équivalence : la même suite de scénarios contre `QuarantineStore` et contre l'implémentation PostgreSQL.
