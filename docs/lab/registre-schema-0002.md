# Migration 0002 : schéma `lab` du registre (proposition du jalon 2.2)

Version du 2026-12-07, chantier 2, branche `lot2/jalon-2.2`. Plan validé par la coordination (§7) et par le
propriétaire (§8).
- Première révision : le journal des ouvertures devient un **journal global des expositions de données** (§3, §4).
- Seconde révision, après la revue de la coordination : aucune correspondance par le nom ; les sous-jacents sont
  déclarés dans un vocabulaire contrôlé, avec leur preuve.
- La migration est écrite : `src/traderia/storage/db/migrations/versions/0002_lab_registry.py`. Elle est éprouvée sur
  des bases jetables seulement (§6). Les points encore soumis à la coordination sont au §9.

## 1. Point de départ

La migration `0001` a créé quatre tables provisoires dans le schéma `lab` : `experiment_specs`, `experiment_results`,
`strategy_specs` et `knowledge_entries`.
- Leur forme est générique : `item_id text`, `data_origin` (contrainte `ORIGIN`), `payload`, `payload_sha256`,
  `recorded_at`.
- `tia_lab` peut les lire et y écrire ; `tia_ops`, `tia_ui` et `tia_agent` peuvent les lire.
- Aucun déclencheur n'en interdit la modification.

Proposition : la `0002` vérifie que ces quatre tables sont vides. Si l'une contient une ligne, la migration s'arrête
avec une erreur explicite, sans rien modifier. Si elles sont vides, elle les supprime et crée les tables
ci-dessous. Un environnement persistant où elles contiendraient des données exigerait une migration de reprise
distincte. `storage/db/roles.py` (`LAB_TABLES` et droits du schéma `lab`) change avec la migration : fichier
transversal, modification à accorder par la coordination.

## 2. Conventions reprises de la 0001

- Chaque contrat est stocké en JSON exact (`payload` texte), avec son empreinte `payload_sha256` et des colonnes de
  recherche ; `recorded_at` est posé par la base à l'insertion (`clock_timestamp()`, jamais par le client, §4).
- Provenance :
  - `data_origin` porte la contrainte `ORIGIN` de la `0001` (`EXTERNAL_HISTORICAL`, `XM_DEMO`, `SIMULATED` ; jamais
    `XM_REAL`) ;
  - les listes de provenances (`data_origins text[]`) sont contraintes à ces mêmes valeurs ;
  - `data_origin` vaut la plus faible de ces provenances.
- Ajout seul : toutes les tables du schéma `lab` sont en ajout seul. La fonction `tia.forbid_change()` y refuse
  `UPDATE` et `DELETE` (par ligne) et `TRUNCATE` (par instruction), même au propriétaire des objets.
- Aucune clé étrangère vers le schéma `tia` : la collecte XM du chantier 1 est référencée par la version de jeu de
  données qui l'a figée dans le catalogue, jamais par une table du chantier 1.

## 3. Tables

| Table | Clé | Colonnes de recherche (hors `payload`) | `data_origin` | Rôle |
| --- | --- | --- | --- | --- |
| `datasets` | `(dataset_id, version)` ; unique `(dataset_id, version, content_sha256)` | `kind`, `price_source`, `symbols text[]`, `timeframe`, `period` (`tstzrange`), `acquired_at`, `content_sha256` | oui | Descripteurs du catalogue (`DatasetDescriptor`) |
| `dataset_quality` | `report_id` ; clé étrangère `(dataset_id, version, content_sha256)` | `verdict`, `checked_at` | oui | Rapports qualité (`DataQualityReport`) liés au contenu exact |
| `instrument_equivalences` | `(price_source, symbol, revision)` | `underlying` (vocabulaire contrôlé), `declared_by`, `declared_at`, `evidence_kind`, `evidence_ref`, `evidence_sha256`, `justification`, `name_match_override_reason` | non (déclaration) | Registre déclaré, justifié, versionné et vérifiable des sous-jacents des instruments. Toutes les révisions comptent : une déclaration ne retire jamais une correspondance, elle ne peut qu'en ajouter |
| `dataset_lineage` | `(dataset_id, version, parent_id, parent_version)` ; clés étrangères vers `datasets` | `transformation` (rééchantillonnage, filtre, fusion, ajustement, variables dérivées, autre), `parameters` | hérite des parents | Traçabilité des transformations et des jeux dérivés |
| `experiments` | `experiment_id` ; unique `spec_sha256` ; unique `(experiment_id, claim)` | `registered_at`, `registered_by`, `kind`, `purpose`, `claim`, `family`, `strategy_id`, `strategy_version`, `data_origins text[]` | oui (la plus faible) | Préenregistrements (`ExperimentSpec`), immuables |
| `experiment_datasets` | `(experiment_id, dataset_id, version)` | clé étrangère `(dataset_id, version, content_sha256)` vers `datasets` | — | Contenu exact cité par chaque expérience |
| `research_runs` | `run_id` ; unique `(run_id, experiment_id)` ; clé étrangère `(experiment_id, claim)` | `started_at`, `started_by`, `code_ref`, `code_dirty`, `environment_sha256` | — | Chaque exécution d'une expérience (`ResearchRun`, propre au laboratoire) ; une exécution sans résultat est une interruption à clore |
| `data_exposures` | `exposure_id` ; `run_id` (facultatif) ; clé étrangère `(experiment_id, claim)` (facultative) | `exposed_at`, `role`, `scope`, `batch_id`, `instruments text[]` (`source:symbole`, ancêtres compris), `period` (`tstzrange`), `datasets text[]`, `data_origins text[]`, `evidence` | oui (la plus faible) | **Journal global de toute exposition de données**, consigné avant la lecture : exploration, sélection, confirmation, suivi prospectif, et expositions antérieures déclarées (étude du cadrage) |
| `results` | `result_id` ; clé étrangère `(experiment_id, claim)` ; `run_id` unique, clé étrangère `(run_id, experiment_id)` (aucun pour un abandon ou une invalidation) ; `supersedes_result_id` vers `results` | `completed_at`, `status`, `decision`, `n_observations`, `data_origins text[]` | oui (la plus faible) | Tous les essais (`ExperimentResult`), y compris ceux qui sont interrompus, abandonnés ou invalidés |
| `replay_checks` | `check_id` ; clé étrangère `result_id` | `checked_at`, `matched` | — | Rejeux (`ReplayCheck`) : empreinte attendue et obtenue, empreintes du rejeu, différences |
| `strategies` | `(strategy_id, version)` | `family`, `code_ref`, `created_at` | non : du code, pas une donnée | Bibliothèque (`StrategySpec`) |
| `strategy_status_changes` | `change_id` ; unique `(strategy_id, version, seq)` et `(strategy_id, version, previous_change_id)` ; unique `owner_decision_id` | `seq` (posé par la base), `previous_change_id`, `from_status`, `to_status`, `decided_by`, `decided_at`, `certificate_ref`, `owner_envelope`, `owner_envelope_sha256` | non : une décision | Journal des statuts (`StrategyStatusChange`) ; registre des décisions consommées |
| `strategy_status_evidence` | `(change_id, experiment_id)` | — | — | Expériences citées par une décision |
| `knowledge_revisions` | `(knowledge_id, revision)` | `status`, `claim`, `updated_at`, `updated_by`, `evidence_data_until`, `tags text[]` (index GIN), `data_origins text[]`, `recorded_at` | facultative (aucune pour une simple hypothèse) | Mémoire (`KnowledgeEntry`), révisions successives |
| `knowledge_evidence` | `(knowledge_id, revision, experiment_id)` | — | — | Preuves citées par chaque révision |
| `regime_states` | `state_id` | `scope`, `symbol`, `asset_class`, `universe`, `timeframe`, `horizon`, `status`, `as_of`, `available_at`, `valid_until`, `model_trained_until`, `data_origin`, `validation`, `experiment_id` | oui (la plus faible) | États de régime (`RegimeState`) |

**Exception à `data_origin`, acceptée par la coordination.** La règle absolue 8 vise « toute donnée et tout
résultat ». `strategies` (du code), `strategy_status_changes` (des décisions) et `instrument_equivalences` (des
déclarations) ne sont ni des observations de marché ni des résultats : ils ne portent pas de `data_origin`, plutôt
qu'une valeur arbitraire qui ferait croire à une mesure. La provenance des preuves d'une décision reste portée par
les expériences citées (`strategy_status_evidence`, contrôlée par le déclencheur `MARKET`). Les tables de liaison
héritent de la provenance des lignes qu'elles relient.

## 4. Contraintes et déclencheurs

**Cohérence au sein d'une ligne (`CHECK`)**
- `data_origins` non vide pour `experiments` et `results`.
- `period` non vide.
- `claim` dans `MARKET`, `TECHNICAL`, `SYNTHETIC`.
- `purpose` dans les quatre valeurs du contrat.
- `status` et `decision` dans les valeurs du contrat.
- `decision = 'SUPPORTED'` exige `status = 'COMPLETED'`.
- Pour `MARKET` : `SUPPORTED` interdit dès qu'une provenance est `SIMULATED`.
- `available_at >= as_of` et `valid_until > as_of` pour les régimes.

**Même affirmation pour l'expérience et son résultat**

La clé étrangère `(experiment_id, claim)` impose au résultat et à l'ouverture la nature de l'affirmation de leur
expérience.

**Expositions de données (décision du propriétaire du 2026-12-07, plus stricte que l'ADR 0035 §2.5)**

Toute lecture de données de marché par le laboratoire est une **exposition**, consignée et validée avant la lecture.
- **Rôles** :
  - `EXPLORATION` : exploration ou étude descriptive ;
  - `SELECTION` : entraînement, validation, réglage, choix de stratégie ou de modèle ;
  - `CONFIRMATION` : ouverture d'un segment scellé ;
  - `PROSPECTIVE` : données XM postérieures à l'enregistrement ;
  - `DECLARED` : exposition antérieure au registre, déclarée avec sa preuve, par exemple l'étude du cadrage
    `research/sim_v2` et `sim_v3`.
- **Portée** :
  - `PRICES` : les prix sont lus ;
  - `COSTS_ONLY` : seulement spreads, commissions et conditions d'exécution, réservé aux affirmations `TECHNICAL`.
    Les études techniques de coûts restent ainsi permises sans user un segment. Le moteur du jalon 2.3 garantit
    qu'une exposition `COSTS_ONLY` ne reçoit aucun prix.
- **Sous-jacents déclarés, jamais déduits d'un nom** (consigne du propriétaire, revue de la coordination) :
  - vocabulaire contrôlé : `fx:EUR/USD`, `metal:XAU/USD` (`classe:AAA/BBB`, tirés des champs structurés
    `currency_base` et `currency_profit` de la spécification du symbole, jamais du nom), et `index:SPX`, `energy:WTI`,
    `commodity:…`, `crypto:BTC/USD`, `equity:…`, `rate:…` ;
  - chaque déclaration cite sa preuve : un jeu de données ou un document avec son empreinte, ou les champs d'une
    spécification de symbole ; plus une justification ;
  - révisions successives par instrument (1, 2, …), contrôlées par la base ;
  - le nom normalisé (`normalize_symbol_name` : majuscules, suffixe après `.`, `#` ou `_` retiré, tirets retirés)
    sert seulement à la revue : une déclaration qui donne un autre sous-jacent qu'un instrument de même nom normalisé
    est refusée sans `name_match_override_reason` ; il sert aussi aux suggestions montrées au déclarant ;
  - clés de comparaison : `u:<sous-jacent>` de toutes les révisions déclarées, calculées au contrôle et jamais
    figées ; une équivalence ajoutée plus tard s'applique aussi aux expositions anciennes : déclarer ne peut que
    durcir le contrôle.
- **Instruments d'une exposition** : les paires de ses jeux de données **et de tous leurs ancêtres**
  (`dataset_lineage`). Un jeu dérivé, rééchantillonné ou transformé reste lié aux données d'origine.
- **Déclaration obligatoire** : une exposition de données non simulées est refusée si l'une de ses paires n'a pas
  d'équivalence déclarée. Les sous-jacents sont donc déclarés, jamais devinés. Les données `SIMULATED` n'exposent pas
  le marché réel.
- **Règle de confirmation** (déclencheur `BEFORE INSERT` sur `data_exposures`, sous `pg_advisory_xact_lock`, qui
  sérialise les expositions concurrentes) :
  - **(a)** toute confirmation est refusée si une confirmation antérieure partage un jeu de données (ancêtres
    compris) ou une source de prix, un symbole et une période (ADR 0035 §2.5) ;
  - **(b)** une confirmation `MARKET` est refusée si **une exposition antérieure quelconque** de portée `PRICES` (rôles
    `EXPLORATION`, `SELECTION`, `CONFIRMATION`, `PROSPECTIVE` ou `DECLARED`, quels que soient le courtier, l'unité de
    temps, la transformation, le nom, la version ou l'identifiant du jeu) partage une clé d'instrument et une
    période. Des données vues en exploration ou utilisées pour sélectionner ne deviennent jamais un échantillon
    vierge ;
  - la règle (a) compare les symboles exacts et les sous-jacents déclarés ; la règle (b), les sous-jacents déclarés
    seulement ;
  - **exception** : les confirmations d'une même famille, préenregistrées ensemble et ouvertes ensemble (même
    `batch_id`, correction de Holm), partagent légitimement leur segment. Les registres Python n'acceptent un lot
    qu'en un seul appel pour toute la séance, et jamais un lot déjà employé (`check_session_exposures`, garde
    applicative du 2026-12-18) ; ni le déclencheur ni aucune contrainte de la base ne l'appliquent (renfort en base
    par migration, après D11, sur demande distincte) ;
  - les rôles autres que `CONFIRMATION` sont toujours admis et consignés.
- **Ordre, interruptions et concurrence** :
  - le moteur insère l'exposition, valide la transaction, puis lit les données. Une exposition reste acquise même si
    l'exécution s'interrompt ;
  - une exécution (`research_runs`) sans résultat est une interruption : le registre la liste, et l'exécution
    suivante de l'expérience la clôt par un résultat `ABORTED` avant tout nouvel essai ;
  - un résultat cite son `run_id` ; la base exige `completed_at >= exposed_at` pour chacune des expositions de
    l'exécution ;
  - deux expositions simultanées sont sérialisées par le verrou, et la seconde voit la première.
- Le module Python du registre applique les mêmes règles avec des messages lisibles. Des tests de parité vérifient
  qu'il rend le même verdict que la base, qui reste le garde-fou s'il est contourné.
- La base vérifie aussi, pour une exposition d'expérience : les jeux existent au catalogue, leurs ancêtres sont
  cités, leurs paires figurent parmi les instruments, leurs provenances parmi celles de l'exposition.
- Les déclencheurs exigent l'isolation `read committed` : chaque requête du déclencheur voit les lignes validées après
  l'obtention du verrou.

**Date d'enregistrement posée par la base (toutes les tables du registre)**
- `recorded_at` est l'**instant d'insertion selon l'horloge de la base** (`clock_timestamp()`, pas `now()`, début de
  la transaction). Le déclencheur `a0_recorded_at` (`lab.set_recorded_at()`) le pose sur chaque ligne et **remplace
  toute valeur fournie par le client** : un déclencheur ne distingue pas une valeur explicite de la valeur par défaut.
  La ligne devient visible à la validation de la transaction, peu après ; les transactions du laboratoire restent
  courtes. Ajout seul : `recorded_at` ne se modifie jamais ensuite.
- Ordre : les déclencheurs BEFORE d'un même événement s'exécutent dans l'ordre des noms (octets) ; `a0_` passe avant
  `a_payload` et les `b_*`, et les contraintes CHECK sont évaluées après tous les déclencheurs BEFORE. Tout contrôle
  qui lit `recorded_at` voit donc l'instant réel (test : premier déclencheur de chaque table).
- Tables dont la sémantique temporelle repose sur `recorded_at` :
  - `knowledge_revisions` et `regime_states` : lecture « connu à t » de `LabReadPort` (`recorded_at <= t` et
    `usable_at(t)`, option C de la coordination) ; CHECK `updated_at <= recorded_at` et `available_at <= recorded_at`
    (rien n'est enregistré avant sa date ou sa publication), d'où `recorded_at <= t` implique la disponibilité ;
  - `strategy_status_changes` : fenêtre d'enregistrement d'une décision du propriétaire, jugée sur `recorded_at`
    (test : date antidatée dans la fenêtre, insérée après sa fin, refusée).
  Les autres tables ordonnent leurs événements sur les dates du contenu (`exposed_at`, `started_at`, `completed_at`,
  `checked_at`…) contrôlées par leurs déclencheurs ; `recorded_at` y sert à l'audit.

**Intégrité du contenu (toutes les tables à contenu)**
- La base recalcule l'empreinte du `payload` et refuse toute colonne de recherche différente du contenu
  (`lab.check_payload`) : une colonne ne peut pas mentir sur le document.
- Liaisons complètes, contrôlées à la validation de la transaction : jeux cités par une expérience, expériences citées
  par un changement de statut ou une révision de connaissance. Chaque liaison doit figurer dans le contenu, et le
  descripteur du catalogue doit concorder (empreinte, source de prix, symboles, provenance).
- Filiation : aucun cycle ; un jeu dérivé n'a jamais une provenance plus forte que ses parents.
- Expériences et résultats : un résultat ne précède ni le préenregistrement, ni son exécution, ni une de ses
  expositions ; un segment scellé ouvert exige une exposition `CONFIRMATION` de l'exécution ; un abandon ne vient
  qu'avant toute exécution ; un résultat n'en remplace qu'un de la même expérience.
- Connaissances : révisions successives, jamais rétroactives (`updated_at` non antérieur à la révision précédente).

**Preuves `MARKET` (déclencheurs sur `knowledge_evidence` et `strategy_status_evidence`)**
- Une révision `MARKET` ne cite que des expériences `MARKET`.
- Un changement de statut ne cite que des expériences `MARKET`.

**Gouvernance des statuts**
- Sécurité au niveau des lignes :
  - `tia_lab` n'insère que des lignes `decided_by = 'LAB_AGENT'` vers `DRAFT`, `LAB_CANDIDATE` ou `RETIRED` (§9) ;
  - `tia_ops` n'insère que des lignes `decided_by = 'OWNER'`.
- Journal lié à sa tête : chaque changement cite `previous_change_id`, qui doit être la tête courante ; `from_status`
  doit être le statut courant ; la base pose `seq`, sous verrou consultatif par version de stratégie. Le laboratoire
  ne décide plus rien sur une stratégie qu'une décision du propriétaire a fait sortir du laboratoire.
- Décision du propriétaire : document signé `StrategyStatusDecision` (contrats v2 de la coordination, ADR 0035). Une
  ligne `OWNER` porte son enveloppe (`owner_envelope`, texte JSON exact), son empreinte et son `owner_decision_id` :
  - `CHECK ((decided_by = 'OWNER') = (owner_envelope IS NOT NULL))`, enveloppe, empreinte et identifiant ensemble ;
  - `owner_decision_id` unique : une décision ne se consomme qu'une fois ;
  - concordance contrôlée par la base (noms de l'ADR 0036) : `doc_type`, clé `owner-*`, `scope = 'DEMO'`,
    `decision_id`, `strategy_id`, `version`, `from_status`, `to_status`, `previous_change_id`, `reason`,
    `evidence_experiment_ids` et `certificate_ref` égaux à ceux du changement ; `strategy_spec_sha256` égal à
    `lab.strategies.payload_sha256` de la version visée (forme canonique non signée du laboratoire, §9) ;
    enregistrement refusé si `recorded_at` (instant d'insertion posé par la base) ou `decided_at` sort de
    `[valid_from, valid_until)` ;
  - la signature Ed25519 est vérifiée par la commande d'administration avant l'écriture et par chaque lecteur qui
    s'appuie sur un statut `OWNER` ; la base n'est pas crue sur parole. Un statut enregistré ne vaut jamais
    qualification : le contrôle exige le certificat.
- **Limite de la base : elle contrôle la structure, pas la signature.** Une enveloppe bien formée à la signature
  fausse, écrite directement par `tia_ops`, serait acceptée (test dédié). D'où, en Python (ADR 0036, point 6,
  `traderia.lab.registry.status`) :
  - écriture vérifiée `PgLabRegistry.record_owner_status(envelope, public_keys, recorded_at)` sous `tia_ops` :
    `open_envelope` avec les seules clés `owner-*` (une clé `gate-*` ou lue dans une ligne n'est jamais retenue)
    **avant** toute écriture, puis `status_change_refusals` (spécification enregistrée, tête du journal, horloge du
    service) ; enveloppe stockée telle quelle. Deux empreintes, deux rôles : la colonne `owner_envelope_sha256` est
    l'empreinte du **texte stocké** (intégrité du stockage, contrainte de la base, recalculée à la lecture) ; la valeur
    rendue à l'appelant est `Verified.envelope_sha256`, l'empreinte de **ce qui est signé** (en-tête et charge
    canonique) ;
  - lecture vérifiée `PgLabRegistry.verified_status(strategy_id, version, public_keys)` : seule interface d'un
    consommateur (contrôle, agent, interface). Chaque ligne `OWNER` est revérifiée (empreinte du texte stocké,
    signature, concordance, spécification) ; une ligne qui échoue est tenue pour inexistante, avec celles qui en
    dépendent ; le statut retombe sur le dernier changement vérifié ; l'anomalie, critique, est rendue et
    journalisée. La vérification elle-même (`verify_status_journal`) ne dépend d'aucune base.
- Fenêtre d'une décision (ADR 0036, point 7) : elle ne borne que l'enregistrement (déclencheur à l'insertion
  seulement) ; une fenêtre échue ne retire rien à une ligne enregistrée. Le statut accordé dure jusqu'au changement
  suivant du journal.

**Index**
- Index GIN sur `instruments` et `datasets` des expositions.
- Index GiST sur `period` des expositions et des jeux de données.
- `results (experiment_id)`.
- `experiments (family)`, pour le nombre d'essais par famille et les corrections.
- `knowledge_revisions (knowledge_id, updated_at)`.
- `regime_states (scope, symbol, timeframe, available_at DESC)` et `regime_states (valid_until)` (demande du
  chantier 3).
- `knowledge_revisions (recorded_at)` et index GIN sur `tags`.
- Aucune colonne sémantique hors des contrats figés : `KnowledgeEntry.scope` reste du texte libre, sans filtre.

## 5. Rôles

| Rôle | Droits |
| --- | --- |
| `tia_lab` | `SELECT`, `INSERT` sur tout le schéma `lab` (statuts limités par la sécurité au niveau des lignes) ; jamais `UPDATE`, `DELETE`, `TRUNCATE`. Les déclarations d'équivalences et les expositions `DECLARED` du cadrage passent par la CLI du laboratoire, sous ce rôle, après la migration |
| `tia_agent` | `SELECT` sur `knowledge_revisions`, `knowledge_evidence` et `regime_states` seulement. La migration **retire** les droits de lecture que la `0001` lui accordait sur les autres tables `lab` |
| `tia_ops` | `SELECT` sur tout le schéma ; `INSERT` sur `strategy_status_changes` (lignes `OWNER` signées seulement) et `strategy_status_evidence` |
| `tia_ui` | `SELECT` sur tout le schéma |
| autres services | aucun accès au schéma `lab` |

## 6. Descente et essais

- **Montée** : arrêt sans rien modifier si une table provisoire contient une ligne.
- **Descente** : refusée si le registre contient une ligne (résultats à préserver). Sinon, elle supprime les tables et
  fonctions de la `0002`, puis recrée les quatre tables provisoires et leurs droits de la `0001`, à l'identique.
- **Essais réellement exécutés le 2026-12-07**, sur des bases jetables seulement (une base migrée par essai), jamais
  sur `traderia_dev` :
  - `tests/integration/test_lab_registry_schema.py`, 48 essais verts : montée, descente et remontée ; garde des
    tables provisoires ; refus de descente sur un registre non vide ; refus par rôle ; `TRUNCATE` refusé au
    propriétaire des objets ; présence des déclencheurs d'ajout seul ; matrice des droits table par table ;
  - `tests/integration/test_lab_registry_rules.py`, 26 essais verts (dont rejeu limité aux jeux exposés et
    déclarations du cadrage par la CLI, refus d'une confirmation sur l'or d'un autre flux) : parcours complet avec résultat négatif ;
    exécution interrompue à clore par `ABORTED` et exposition refusée après clôture ; résultat antérieur à une
    exposition ; segment ouvert sans `CONFIRMATION` ; abandon seulement avant toute exécution ; seconde confirmation
    sur la même donnée (Python et base) ; données explorées par l'étude du cadrage sur un autre flux (règle (b)) ;
    étude `COSTS_ONLY` permise ; paire non déclarée ; équivalence ajoutée après coup ; famille ouverte ensemble ;
    jeu dérivé qui cache ses ancêtres ; cycle de filiation ; ouvertures concurrentes sérialisées ; parité Python et
    base sur cinq cas ; modification de vraies lignes refusée au propriétaire des objets ; empreinte et colonne
    falsifiées ; révisions d'équivalence et contradiction de nom ; gouvernance des statuts (tête du journal,
    sécurité au niveau des lignes, enveloppe absente, non concordante — spécification, portée, motif, preuves,
    certificat —, hors fenêtre, rejouée) ; preuves `MARKET` ;
    lecture de l'AI Trader limitée à la mémoire et aux régimes ;
  - `tests/unit/test_lab_exposures.py`, 60 essais verts : règles d'exposition et d'équivalence sans base ;
  - `tests/unit/test_lab_canonical.py` (13), `test_lab_reproducibility.py` (6), `test_cli_lab.py` (10) ;
  - mis à jour : `test_pg_schema.py` et `test_pg_backup.py` (révision `0002`, table du laboratoire du test de
    moindre privilège).
- La base persistante `traderia_dev` est en révision `0001`, et ses quatre tables `lab` provisoires sont vides
  (constat de la coordination du 2026-12-07). Seule la coordination y applique la `0002`, selon `COORDINATION.md` §4 :
  sauvegarde vérifiée, application, contrôle. Le chantier n'éprouve la migration que sur des bases jetables.

## 7. Décisions de la coordination (2026-12-07)

- Remplacement des quatre tables provisoires et édition de `storage/db/roles.py` accordés. L'édition se limite à
  `LAB_TABLES` et aux droits du schéma `lab`, avec la mise à jour des tests qui s'appuient sur `LAB_TABLES`.
  `tia.experiment_results` (schéma `tia`) n'est pas touchée.
- Exception à `data_origin` acceptée (§3).
- `tia_ops` rédige les décisions du propriétaire, à condition qu'elles soient signées (§4).
- Accepté : ajout seul (`TRUNCATE` compris), clé étrangère `(experiment_id, claim)`, contraintes `SUPPORTED` /
  `MARKET` / `SIMULATED`, verrou consultatif, sous-jacents résolus par les équivalences ajoutées seulement,
  `opened_at <= completed_at`, retrait des droits de `tia_agent` hors connaissances et régimes, aucune clé
  étrangère vers `tia`, contrainte `ORIGIN` sans `XM_REAL`.
- Si l'agent a besoin de la bibliothèque de stratégies (jalon 3.4), une migration ultérieure le traitera, sur décision.
- **Chevauchement sur un autre flux de prix** (point (b) du déclencheur) : soumis à la confirmation du propriétaire.
  - Il est implémenté de façon isolée : une branche du déclencheur et ses tests propres.
  - S'il est refusé avant la PR 2.2, cette branche est retirée.
  - Sans réponse, elle reste et la PR le signale ; le propriétaire tranche à la fusion.

## 8. Décisions du propriétaire (2026-12-07)

- Plan de la migration validé, avec ses conditions : tables provisoires vérifiées vides, essais sur bases jetables
  seulement, aucune application sur `traderia_dev` par le chantier, ajout seul des registres critiques, ouvertures
  protégées contre les accès concurrents, résultats négatifs, interrompus et invalidés conservés, permissions
  limitées par service. La coordination reste responsable des modifications transversales et de l'application sur
  la base persistante.
- **Protection entre courtiers et fournisseurs validée et élargie** : pour une affirmation sur le marché ou la
  rentabilité, un segment déjà ouvert ne devient pas une preuve indépendante parce qu'il vient d'un autre courtier,
  d'une autre unité de temps ou d'une transformation. Un changement de nom, de version ou d'identifiant ne contourne
  pas la protection. Des données exposées en exploration ou utilisées pour sélectionner ne sont jamais présentées
  comme un échantillon confirmatoire vierge. D'où le journal global des expositions (§3, §4), le registre
  d'équivalences déclaré et versionné, et la traçabilité des jeux dérivés. Les études techniques de spreads,
  commissions et conditions d'exécution restent permises (`COSTS_ONLY`).
- Statuts : le laboratoire propose au plus `LAB_CANDIDATE` ; `tia_ops` enregistre les décisions signées du
  propriétaire, revérifiées par chaque composant qui les utilise. Un statut enregistré ne vaut jamais qualification.
  Documents signés à coordonner avec l'ADR 0034.

## 9. Points soumis à la coordination, et ses décisions (2026-12-07)

La coordination a approuvé la `0002` avec un ajout obligatoire (contrôle de `strategy_spec_sha256`, fait) :

1. **Forme canonique non signée — acceptée, pour les empreintes du registre seulement.**
   `traderia.lab.registry.canonical` : `unsigned_canonical_value`, `unsigned_canonical_json`, `unsigned_sha256`,
   `spec_digest`. Identique à `core.signing.canonical_json` pour un document sans flottant ; un flottant fini garde
   sa représentation Python la plus courte ; `-0.0` devient `0.0` ; `NaN` et les infinis sont refusés ; les
   ensembles sont triés. Le nom et la documentation disent « jamais une forme signée » : aucun document signé ne
   l'utilise. Octets exacts figés par des vecteurs de référence (`tests/unit/test_lab_canonical.py` : entier et
   flottant, imbrication, NFC, `Decimal`, `UUID`, dates). `ExperimentSpec.spec_sha256` = `spec_digest(spec)` ;
   `lab.strategies.payload_sha256` = `unsigned_sha256` du contenu, que l'ADR 0036 nomme `strategy_spec_sha256` et que
   la CLI du propriétaire calcule avec la même fonction.
2. **Retrait `RETIRED` par le laboratoire — maintenu.** Seulement pour une version restée au laboratoire ; après une
   décision du propriétaire, le laboratoire ne décide plus rien (« sortie du laboratoire »).
3. **Rejeu sans nouvelle exposition — accepté, sous conditions, toutes vérifiées par la base** (`lab.check_replay`) :
   le résultat d'origine a une exécution ; le rejeu porte la même `spec_sha256` et la même graine que l'expérience ;
   chaque empreinte de `replay.dataset_sha256s` est le `content_sha256` d'un jeu exposé par l'exécution d'origine
   (vérifié, pas cru) ; `checked_at` n'est pas antérieur au résultat ; `replay_checks` est en ajout seul. Un rejeu ne
   compte jamais comme confirmation, réplication ni preuve de statut, et reste distinct de `REPLICATION`.
   Construction côté Python : `traderia.lab.registry.reproducibility` (`reproducibility_record`, `replay_check`,
   `result_fingerprint` : l'empreinte ignore identifiants, dates et texte libre).
4. **Champs de `StrategyStatusDecision`** : noms de l'ADR 0036 (§4 ci-dessus). L'écriture Python des décisions du
   propriétaire arrive avec ce contrat ; la base l'exige déjà.
5. **Isolation `read committed`** : acceptée.
