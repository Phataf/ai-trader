# Migration 0010 — règles de validation du laboratoire appliquées par la base (jalon 2.4, incrément 7)

Numéro provisoire `0010`, `down_revision = "0009"` (tête de `main` après les PR des chantiers 3 et 4) ; renuméroté
si une autre migration arrive avant l'intégration. DDL revu par la coordination le 2026-12-08 : structure approuvée,
quatre points intégrés ; delta du rebasage approuvé le même jour (couples de prudence, retrait des droits de
`PUBLIC` sur les fonctions auxiliaires). Aucune table ni aucun rôle nouveau ; seuls droits : `EXECUTE` (§ 5).

## 1. Preuves debout et prudence écrite

`lab.has_standing_support(experiment)` est vrai s'il existe un résultat de l'expérience qui remplit trois conditions :

- `SUPPORTED` ;
- ni `INVALIDATED`, ni cité par un résultat `INVALIDATED` ;
- prudence d'exécution **justifiée** : le couple (`execution_prudence`, `execution_costs`) écrit dans les indicateurs
  vaut `('VERIFIED', 'PARTIALLY_DECLARED')` ou `('NOT_APPLICABLE', 'MEASURED')` (`conclusions.EVIDENCE_PRUDENCE`).

La comparaison de lignes `(…, …) IN ((…), (…))` se trouve dans le `WHERE` d'un `EXISTS` : une clé absente ou nulle y
donne `NULL`, et la ligne est écartée. Elle ne doit jamais devenir la valeur nue d'un `IF` ou d'un `CHECK`, où `NULL`
laisserait passer la ligne ; les tests des clés absente et nulle le prouvent. `lab.has_standing_support` rend un
`EXISTS`, jamais `NULL`.

Le déclencheur de contrainte différé `y_cited_evidence` l'exige pour chaque expérience citée :

- par une révision de connaissance `MARKET` `SUPPORTED` (table `lab.knowledge_revisions`) ;
- par un état de régime `VALIDATED` (table `lab.regime_states`).

- **Parité avec Python** : `conclusions.evidence_refusals` et `has_evidence_prudence` appliquent la même définition ;
  un test vérifie chaque cas.
- **Resserrement** : ni le contrat ni la contrainte de la 0006 n'imposent ces clés. Une clé absente, nulle, une
  valeur inconnue ou un couple incohérent (`NOT_APPLICABLE` avec `DECLARED`, données simulées où rien n'a été jugé ;
  `VERIFIED` avec `MEASURED` ou `DECLARED`, que le moteur ne produit jamais) n'est pas une preuve, des deux côtés. L'enregistrement
  d'un résultat est inchangé : seule la valeur explicite `UNVERIFIED` est refusée pour une conclusion `MARKET`.
- **Ordre de déclenchement**, à la validation de la transaction, voulu :
  1. `links_complete` (0002), qui vérifie que les liaisons sont complètes ;
  2. `y_cited_evidence` ;
  3. `z_mark_visible` (0006).

  Une révision refusée ne prend jamais la barrière de visibilité et ne laisse rien. Une révision acceptée est marquée
  visible comme avant ; le test d'interaction le vérifie.
- **Concurrence** : chaque expérience citée est verrouillée, dans l'ordre de ses identifiants, par le verrou de la
  0002, `hashtext('lab.experiment:' || id)`, celui que prend `lab.check_result`. Une invalidation concurrente attend,
  ou bien elle est vue.
- **Preuve ajoutée après coup** : impossible, pour quatre raisons :
  - `lab.check_cited_experiment` (0002) n'accepte qu'une expérience citée par le contenu de la révision ;
  - `links_complete` impose toutes ses liaisons dans la transaction de la révision ;
  - la table est en ajout seul ;
  - sa clé primaire refuse un doublon.

  Un test couvre ce cas.

## 2. Familles fermées sous verrou

`lab.lock_family` est un déclencheur `a_family` `BEFORE INSERT`, posé sur deux tables :

- sur `lab.experiments`, il passe après `a0_` (qui pose `recorded_at`) et avant `a_payload` ;
- sur `lab.data_exposures`, pour le seul rôle `CONFIRMATION`, il passe avant `b_exposure`.

Les deux chemins prennent le même verrou consultatif de transaction,
`hashtextextended('lab.family:' || famille, 0)`, avant de lire. Une nouvelle expérience est refusée si une
exposition `CONFIRMATION` existe dans sa famille.

La fonction est en PL/pgSQL `VOLATILE` et tourne en `READ COMMITTED` (exigé par `lab.require_read_committed`). La
requête qui suit le verrou voit donc la transaction concurrente validée. Les deux ordres sont testés avec deux
sessions :

- un enregistrement qui attend une confirmation est refusé ;
- une confirmation qui attend un enregistrement le laisse debout.

## 3. Horodatage de l'enregistrement

`registered_at` doit être compris entre `recorded_at - 5 min` et `recorded_at + 1 min` : c'est une contrainte
`CHECK`, sans `NOT VALID`. `recorded_at` est posé par le serveur avant la contrainte. Une date antidatée ne choisit
donc plus une version plus ancienne des seuils (`config/lab/validation.yaml`) ni de la grammaire de futilité.

La montée est refusée, avec un message clair, si une ligne existante viole la règle (même procédé que la 0006).
Conséquence pour les tests : un enregistrement se date à l'heure courante (`T0` = instant d'import, `Lab.experiment`
à `datetime.now(UTC)`).

## 4. Espaces de noms des verrous consultatifs

`roles.ADVISORY_NAMESPACES` enregistre deux familles de clés :

- les clés int4 `hashtext` de la 0002, `lab.experiment:`, `lab.knowledge:` et `lab.strategy:` ;
- la clé bigint `hashtextextended` `lab.family:`.

## 5. Sécurité

Toutes les fonctions sont `SECURITY INVOKER`, avec `search_path = pg_catalog, lab, pg_temp` et des relations
qualifiées. Seul `tia_lab` écrit ces tables et lit tout le schéma `lab`.

`EXECUTE` sur `lab.has_standing_support` est retiré à `PUBLIC` et accordé au seul `tia_lab`. Les fonctions de
déclencheur n'ont besoin d'aucun droit.

**Fonctions auxiliaires de la 0002** : `PUBLIC` gardait le droit `EXECUTE` par défaut sur dix fonctions
`SECURITY INVOKER` (`all_match`, `data_keys`, `dataset_ids`, `market_keys`, `no_duplicates`, `normalize_symbol_name`,
`origin_strength`, `price_sources`, `require_read_committed`, `weakest_origin`). La 0010 le retire et l'accorde aux
seuls rôles qui écrivent les tables où contraintes et déclencheurs les évaluent, avec les droits de l'écrivain
(`LAB_HELPER_GRANTS`) : `tia_lab` pour toutes, `tia_ops` pour `require_read_committed` (déclencheur des statuts,
lignes du propriétaire). `tia_owner` en est propriétaire. Ni la 0002 ni la 0006 ne changent ; la descente rend le
droit par défaut de `PUBLIC`. Un test vérifie qu'aucune fonction non-déclencheur des schémas `lab` et `tia` n'est
exécutable par `PUBLIC`.

## Tests

`tests/integration/test_lab_validation_rules.py` couvre :

- la parité des couples de prudence (deux acceptés, neuf refusés, dont absente, nulle et incohérents) et des
  remplacements ;
- le refus d'une connaissance qui cite `NOT_APPLICABLE` avec `DECLARED`, écrite sans Python ;
- les droits de la fonction ;
- les refus écrits sans Python ;
- l'interaction avec la 0006 ;
- la preuve ajoutée après coup ;
- deux sessions, dans les deux ordres ;
- la fenêtre d'horodatage ;
- une base `OPERATIONAL`.

- la montée, la descente et la remontée **à cibles explicites** (`0009` -> `0010` -> `0009` -> `0010`, règle 6 de
  `COORDINATION.md`), et le refus de monter sur un enregistrement éloigné ;
- aucune fonction `lab` ou `tia` non-déclencheur exécutable par `PUBLIC`.

`test_pg_schema.py` et `test_pg_backup.py` suivent la tête (`0010`).
