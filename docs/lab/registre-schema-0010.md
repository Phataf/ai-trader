# Migration 0010 — règles de validation du laboratoire appliquées par la base (jalon 2.4, incrément 7)

Numéro provisoire `0010` : la 0008 revient au chantier 3 et la 0009 au chantier 4. `down_revision` devient la tête au
moment de l'intégration. DDL revu par la coordination le 2026-12-08 : structure approuvée, quatre points intégrés.
Aucune table ni aucun rôle nouveau ; seul droit ajouté : `EXECUTE` de `lab.has_standing_support` pour `tia_lab`.

## 1. Preuves debout et prudence écrite

`lab.has_standing_support(experiment)` est vrai s'il existe un résultat de l'expérience qui remplit trois conditions :

- `SUPPORTED` ;
- ni `INVALIDATED`, ni cité par un résultat `INVALIDATED` ;
- prudence d'exécution **écrite** et égale à `VERIFIED` ou `NOT_APPLICABLE`.

Le déclencheur de contrainte différé `y_cited_evidence` l'exige pour chaque expérience citée :

- par une révision de connaissance `MARKET` `SUPPORTED` (table `lab.knowledge_revisions`) ;
- par un état de régime `VALIDATED` (table `lab.regime_states`).

- **Parité avec Python** : `conclusions.evidence_refusals` et `has_evidence_prudence` appliquent la même définition ;
  un test vérifie chaque cas.
- **Resserrement** : ni le contrat ni la contrainte de la 0006 n'imposent la clé `execution_prudence`. Une clé
  absente, nulle ou de valeur inconnue vaut désormais *non vérifiée* comme preuve, des deux côtés. L'enregistrement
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

## Tests

`tests/integration/test_lab_validation_rules.py` couvre :

- la parité de la prudence écrite et des remplacements ;
- les droits de la fonction ;
- les refus écrits sans Python ;
- l'interaction avec la 0006 ;
- la preuve ajoutée après coup ;
- deux sessions, dans les deux ordres ;
- la fenêtre d'horodatage ;
- une base `OPERATIONAL`.

La montée, la descente et la remontée sont vérifiées par `tests/integration/test_pg_schema.py`, avec une seule tête.
