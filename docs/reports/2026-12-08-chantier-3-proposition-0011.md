# Proposition de schéma : migration 0011 (provisoire), quarantaine persistante des sources (chantier 3)

Date : 2026-12-08. Statut : **proposition revue par la coordination le 2026-12-08 (Q1 et Q2 acceptées, compléments
intégrés ci-dessous) ; Q3, le nouveau rôle, attend la décision du propriétaire. Rien n'est écrit.** Numéro provisoire 0011
(file du 2026-12-08 : 0009 chantier 4, 0010 chantier 2) ; le numéro définitif est fixé à l'arrivée sur `main`.
Développement contre la tête de `main` (aujourd'hui `0008`).

## Objet

`traderia.sources.store.QuarantineStore` (en mémoire, jalon 3.2) applique les refus de l'ADR 0038 § 2 et § 5. Cette
migration en donne la version PostgreSQL, pour que la quarantaine survive au redémarrage et que le laboratoire et
l'agent lisent les mêmes contenus avec la même règle de visibilité (option C). La table refuse elle-même ce que le
magasin refuse : un service qui contournerait le code Python ne peut pas écrire une chaîne incohérente.

## Schéma proposé

```sql
-- Contenus collectés : ajout seul, données non fiables, jamais des instructions.
CREATE TABLE tia.source_items (
    item_id uuid PRIMARY KEY,
    chain_id uuid NOT NULL,                       -- item_id de la révision 1 de la chaîne
    source_id text NOT NULL CHECK (source_id ~ '^[a-z0-9][a-z0-9-]{0,62}$'),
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
    url text CHECK (char_length(url) <= 2048),
    symbols text[] NOT NULL DEFAULT '{}' CHECK (cardinality(symbols) <= 50),
    language text NOT NULL CHECK (char_length(language) BETWEEN 2 AND 8),
    content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
    rights jsonb NOT NULL CHECK ((rights ->> 'storage') = 'true'),  -- droit de conservation à la collecte
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),     -- horloge de la base
    CHECK ((revision = 1) = (supersedes IS NULL)),
    CHECK (revision = 1 OR external_ref IS NOT NULL),
    CHECK (revision > 1 OR chain_id = item_id),
    CHECK (recorded_at >= fetched_at),
    CHECK ((data_origin = 'SIMULATED') = (acquisition = 'SIMULATED')),
    CHECK ((acquisition = 'LIVE') = (availability_basis = 'OBSERVED_FETCH' AND available_at = fetched_at))
);
-- Une seule chaîne par référence externe d'une source.
CREATE UNIQUE INDEX source_items_one_chain ON tia.source_items (source_id, external_ref) WHERE revision = 1;
CREATE INDEX source_items_by_hash ON tia.source_items (source_id, content_sha256);   -- déduplication (non unique)
CREATE INDEX source_items_by_kind ON tia.source_items (kind, available_at);
```

### Chaîne de révisions

Un déclencheur `BEFORE INSERT` (`tia.check_source_succession`, `search_path` figé) vérifie, pour `supersedes` non nul,
que la révision précédente a la même source, le même type, la même référence externe, `revision = n - 1`, et recopie
son `chain_id` (l'appelant ne choisit pas la chaîne : valeur fournie différente → refus). `UNIQUE (supersedes)` refuse
la branche, l'index partiel la seconde chaîne. Les messages d'erreur citent la règle, jamais le contenu.

Le hachage n'est pas unique : une révision peut revenir à une valeur antérieure (macroéconomie). La déduplication reste
au gestionnaire (`SourceManager`), qui la consulte par l'index `source_items_by_hash`.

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
- lecture : fonction `tia.source_fence()` qui prend la barrière en exclusif dans une transaction courte et rend `L` ;
  un lecteur ne sert qu'un instant `t <= L - VISIBILITY_MARGIN`. Visible à `t` : `visible_from <= t` **et**
  `available_at <= t`, dernière révision de chaque chaîne.

**Q1, acceptée :** barrière propre aux sources, `SOURCES_COMMIT_FENCE` (clé à deux entiers, par exemple
`(20261208, 11)`), sans contention avec l'écriture des connaissances. Ordre d'acquisition unique, documenté dans
`roles.py` : **laboratoire, puis sources**, pour tout chemin qui prend les deux. Un test prouve qu'aucun chemin ne les
prend dans l'ordre inverse (inventaire des fonctions qui prennent une barrière, comme le test d'ordre des verrous de
la 0008).

Marge des lecteurs : constante nommée `SOURCES_VISIBILITY_MARGIN`, égale à `core.ports.VISIBILITY_MARGIN` (5 s, test
d'égalité). Justification, identique à la 0006 : la barrière prouve la visibilité de tout ce qui est marqué avant
`L` ; la marge absorbe en plus l'écart entre l'horloge du service et celle de la base, sans être la preuve.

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

- Écrivain (**Q3, décision du propriétaire attendue**) : nouveau rôle `tia_sources`, service de collecte des
  sources, le seul qui parle aux fournisseurs externes. La coordination préfère, techniquement, ce rôle séparé à
  `tia_exec` : le connecteur XM ne parle pas aux fournisseurs externes, et l'inverse. Un nouveau rôle de service est
  un changement de sécurité : **rien ne crée ce rôle avant l'accord du propriétaire.** Si l'accord est donné : hors
  `SERVICE_ROLES` et listé dans `ALL_SERVICE_ROLES`, comme `tia_models` ; pas de `LOGIN` par défaut ; aucun
  `SECURITY DEFINER` ni droit sur les fonctions du courtier ; `INSERT` sur `source_items` seulement (le marquage de
  visibilité s'exécute en déclencheur, sans `EXECUTE` propre) ; aucun accès aux tables financières ni au schéma
  `lab` ; test d'identité comme pour `tia_models` (base neuve, base migrée, base re-migrée).
- Lecteurs, `SELECT` : `tia_agent`, `tia_lab`, `tia_ops` et `tia_ui` (API lecture du lot 4) ; `EXECUTE` sur
  `tia.source_fence()` pour les mêmes.
- Limite assumée : SQL ne connaît pas les droits **actuels** des sources (descripteurs en configuration). Le contrôle
  d'usage (`RightsPolicy`, le plus restrictif des droits à la collecte et des droits actuels) reste dans le port de
  lecture de `traderia.sources`. L'API ne sert que ce qui a le droit `DISPLAY`, l'agent ne reçoit que ce qui a
  `ALGORITHMIC_USE` ou `TRADING_DECISION`. Un contenu sans ces droits ne contribue à aucune décision.
- Délais du rôle `tia_sources` dans la base (transaction courte), comme `LAB_ROLE_TIMEOUTS`.

### Descente

Refusée si une ligne existe dans `source_items` ou `source_item_visibility` (aucune perte silencieuse d'un contenu
déjà vu par un lecteur).

## Tests prévus (intégration, créneau demandé à chaque exécution)

- Messages d'erreur : aucun ne contient le titre, le corps ou l'URL du contenu refusé (test sur chaque refus).
- Refus : droit de conservation absent, origine XM, révision orpheline, d'une autre source, d'un autre type ou d'une
  autre référence, saut de révision, branche, seconde chaîne, `chain_id` fourni faux, `UPDATE`, `DELETE`.
- Visibilité : transaction lente invisible avant validation, transaction annulée jamais marquée, insertion directe
  d'une marque refusée, lecture servie à `L - marge`.
- Environnement : `SIMULATED` refusé en `OPERATIONAL` (la garde se déclenche) ; `EXTERNAL_HISTORICAL` et `SIMULATED`
  acceptés en `SIMULATION`.
- Barrières : aucun chemin ne prend la barrière des sources avant celle du laboratoire.
- Rôles : matrice de droits de `tia_sources` et des lecteurs, base neuve égale à base migrée.
- Équivalence : la même suite de scénarios contre `QuarantineStore` et contre l'implémentation PostgreSQL.
