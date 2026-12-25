# Coordination des chantiers parallèles

Tenu par la **session principale de coordination** (version du 2026-12-06). À lire par chaque session de chantier
avant toute action, avec son prompt (`prompts/CHANTIER-*.md`) et son fichier d'état (`docs/chantiers/etat-*.md`).

## 1. Attribution de tous les jalons

Aucun jalon ni aucune fonctionnalité de `docs/ROADMAP.md`, `docs/ACCEPTANCE.md` et `docs/REFERENCE.md` ne reste sans
responsable.

### Lot 1 — socle d'exécution et collecte en démo

| Jalon | Contenu | Responsable | État |
| --- | --- | --- | --- |
| 1.0 | Socle du dépôt et gel des contrats | — | Fusionné (PR n°4) |
| 1.1 | Configuration, coffre-fort, horloge, journaux, audit, CLI | — | Fusionné (PR n°6) |
| 1.2 | Stockage PostgreSQL, Parquet et DuckDB | — | **Fusionné (PR n°7, `cf98422`)** |
| 1.3 | Port courtier et `FakeBroker` | Chantier 1 | À faire (1er) |
| 1.4 | Connecteur MT5 : session, sécurité du mode, découverte | Chantier 1 | À faire |
| 1.5 | Collecte des données XM (`traderia.collect`) | Chantier 1 | À faire |
| 1.6 | Risk Engine, Compliance Engine, gestionnaire de cycles v1, commandes signées | **Chantier 1** (omission corrigée le 2026-12-06) | À faire |
| 1.7 | Passerelle d'exécution | Chantier 1 | À faire |
| 1.8 | Gardien MQL5 et arrêt d'urgence | Chantier 1 | À faire |
| 1.9 | Notifications, API minimale, CLI, chien de garde | Chantier 1 | À faire |
| 1.10 | Exploitation, services Windows, sauvegardes, points de contrôle automatiques | Chantier 1 | À faire |
| 1.11 | Recette en démo (porte 1) | Chantier 1 | À faire |
| 1.12 | Premier trader déterministe XAU-ORB au mandat M1 (AC1-35) | Chantier 1 | À faire |

Si le chantier 1 devient le goulot d'étranglement, la coordination peut proposer au propriétaire de détacher 1.8
(gardien MQL5) ou 1.9 et 1.10 dans une session de plus ; les fichiers attribués (§2) le permettent sans recouvrement.

### Lots 2 à 4 — jalons définis le 2026-12-06

| Lot | Jalons | Responsable | Détail |
| --- | --- | --- | --- |
| 2. AI Research Lab | 2.1 à 2.8 | Chantier 2 | `prompts/CHANTIER-2-research-lab.md` §3 |
| 3. Intelligence et AI Trader | 3.1 à 3.8 | Chantier 3 | `prompts/CHANTIER-3-intelligence-ai-trader.md` §3 |
| 4. Interface | 4.1 à 4.7 | Chantier 4 | `prompts/CHANTIER-4-interface-supervision.md` §3 |

### Lots 5 à 8 — après les portes (aucun chantier ouvert)

| Lot | Contenu | Responsable | Ouverture |
| --- | --- | --- | --- |
| 5. Démo représentative | Trois approches sur trois comptes, **évaluateur de la porte statistique**, **mandats en ombre**, modèles en ombre, témoins, comptabilité du projet en neuf postes, rapports périodiques complets | Coordination, puis un chantier 5 | Porte 1, puis portes 2 à 4 pour les ajouts |
| 6. Réel canari | Uniquement après décision du propriétaire et conditions de l'ADR 0006 | Propriétaire et coordination | Porte technique |
| 7. Mandat offensif réel | Paramétrage, certificat (ADR 0009) | Propriétaire | Porte statistique |
| 8. Amélioration continue | Laboratoire permanent | Chantier 2, puis exploitation | Lot 5 |

### Fonctionnalités transversales, vérifiées une à une

| Fonctionnalité (source) | Jalon et responsable |
| --- | --- |
| Arrêt d'urgence à deux niveaux, réarmement signé (§9) | 1.8, chantier 1 |
| Porte statistique : vérification du certificat par le Risk Engine (ADR 0009) | 1.6, chantier 1 ; évaluateur : lot 5 |
| Budget global de perte du réel (ADR 0030) | Contrat et registre faits (1.1, 1.2) ; refus en démo dans 1.6 ; usage réel : lot 6 |
| Points de contrôle automatiques, vérification au démarrage (ADR 0033) | 1.10, chantier 1 ; stockage externe du VPS : étude de la coordination (`docs/reports/2026-12-06-etude-checkpoints-vps.md`) |
| Univers dynamique et éligibilité quotidienne (§14) | Découverte 1.4 et 1.5 ; éligibilité appliquée par le Risk Engine 1.6 ; choix par l'agent 3.4 |
| Évaluation des sources et des modèles (§11, §12, §13) | Mesures : 3.2 et 3.7 ; études appariées : 2.8 |
| Recherche documentaire (arXiv, Semantic Scholar, Crossref) | Adaptateurs de sources 3.2 ; fiches de lecture 2.7 |
| Comptabilité du projet en neuf postes (§20.1) | Coûts : `CostEntry` 3.1 ; rapports : lot 5 |
| Vue consolidée A/B/C sans double comptage (ADR 0030) | Données 1.6 ; affichage 4.3 |
| Visibilité du dépôt (passage en privé) | Propriétaire |
| S2 complète, puis S1 à S3 sur le VPS | S2 : coordination et propriétaire ; S1, S3 : chantier 1 ; VPS : 1.10 |

## 2. Fichiers attribués

| Chemin | Chantier 1 | Chantier 2 | Chantier 3 | Chantier 4 | Coordination |
| --- | --- | --- | --- | --- | --- |
| `src/traderia/mt5/`, `collect/`, `control/`, `cycles/`, `notify/` | ✔ | | | | |
| `src/traderia/strategies/xau_orb*` | ✔ (1.12) | | | | |
| `src/traderia/strategies/` (reste), `lab/`, `research/` | | ✔ | | | |
| `src/traderia/models_gateway/`, `sources/`, `agent/` | | | ✔ | | |
| `ui/`, `src/traderia/api/` (sauf `api/ops/`) | | | | ✔ | |
| `src/traderia/api/ops/` | ✔ (1.9) | | | | |
| `mql5/`, `ops/windows/`, `ops/vps/` | ✔ | | | | |
| `src/traderia/cli/<module>.py` | `mt5`, `collect`, `control`, `ops` | `lab` | `models`, `sources` | — | `app.py` (une ligne d'enregistrement par module, ajoutée par le chantier) |
| `src/traderia/core/contracts/lab.py` | | ✔ jusqu'au gel (2.1) | | | après le gel |
| `src/traderia/core/contracts/models.py`, `sources.py` | | | ✔ jusqu'au gel (3.1, 3.2) | | après le gel |
| `src/traderia/core/ports.py` | ✔ ajout de `BrokerPort` et des ports de marché (1.3) | | | | relecture |
| `docs/chantiers/etat-chantier-N.md` | N = 1 | N = 2 | N = 3 | N = 4 | lecture |

## 3. Fichiers transversaux (coordination seulement, ou sur accord)

Un chantier qui en a besoin écrit une proposition dans son fichier d'état ; la coordination la présente au
propriétaire, puis l'intègre (ou autorise le chantier à le faire dans une PR dédiée).

- Contrats figés `src/traderia/core/contracts/` (hors brouillons attribués) : ADR, montée de version, export des
  schémas (`scripts/export_schemas.py`).
- `pyproject.toml` (dépendances, contrats `import-linter`, configuration des outils) et `uv.lock` : **une PR de
  dépendance à la fois**, justifiée et épinglée ; après fusion, les autres chantiers se rebasent et relancent
  `uv sync --locked --all-extras --group dev`.
- Migrations Alembic (`src/traderia/storage/db/migrations/versions/`), `storage/db/roles.py`, `storage/` : registre
  des numéros au §4.
- `.github/workflows/`, `config/compliance.yaml`, `config/control/`, `config/keys/`, `CLAUDE.md`, `docs/adr/`,
  `docs/PROGRESS.md`, `docs/NEXT_STEPS.md`, `CHANGELOG.md`, `docs/ROADMAP.md`, `docs/ACCEPTANCE.md`.

Les chantiers ne modifient pas `PROGRESS`, `NEXT_STEPS` ni `CHANGELOG` : ils tiennent leur fichier d'état, que la
coordination reporte à chaque intégration (cela évite les conflits sur ces fichiers).
Une ligne destinée au `CHANGELOG` s'écrit dans une fiche à part, `docs/changelog.d/<sujet>.md` (mode d'emploi dans ce
dossier).

## 4. Registre des migrations

Le schéma de chaque migration est soumis à la coordination avant écriture et présenté au propriétaire avant la PR.

**Règle de numérotation (convenue le 2026-12-07 avec les chantiers, confirmée par le propriétaire : « Autorise leur
développement indépendant lorsque possible, mais impose une chaîne Alembic cohérente avant intégration et
application »)** :

1. Chaque migration se développe contre la tête de `main` (`down_revision` = tête actuelle, `"0003"` au 2026-12-07),
   avec le numéro provisoire du tableau ci-dessous.
2. **L'ordre d'arrivée sur `main` fixe le numéro définitif.** Avant la demande de fusion, la PR est rebasée sur
   `main` : `revision` = tête + 1, `down_revision` = tête, fichier renommé, tests qui fixent la révision de tête
   (`test_pg_schema`, `schema_revision` de `test_pg_backup`) mis à jour.
3. La PR montre une seule tête Alembic et un passage vert de `integration-pg` sur l'état rebasé.
4. Un numéro n'est figé qu'une fois appliqué à une base persistante ; rien n'est appliqué à `traderia_dev` avant
   fusion.
5. Créneaux PostgreSQL stricts (décision du propriétaire du 2026-12-08) : le chantier envoie la commande exacte et sa durée ; la coordination accorde le créneau pour cette seule commande avec une heure d'expiration (UTC) ; le chantier annonce la libération dès la fin de la commande, réussie ou non ; une seconde commande demande un nouveau créneau ; jamais deux exécutions en même temps ; seules les bases `traderia_test_*` et les bases jetables des fixtures sont utilisées ; aucun chantier ne se connecte à `traderia_dev` ni à une base `traderia_restore_*` existante ; seule la coordination applique les migrations aux bases persistantes ; à l'expiration, arrêt et demande. Les tests hors PostgreSQL ne demandent aucun créneau. Protections techniques (principe validé par le propriétaire le 2026-12-12) : la base du poste ne s'emploie que sur demande explicite, `TRADERIA_TEST_PG_LOCAL=1` (sinon le coffre reste fermé et les tests d'intégration sont ignorés avec leur motif) ; une session de tests prend un verrou consultatif sur le serveur, commun à tous les worktrees, et la seconde s'arrête avant son premier test. Une branche antérieure à ces protections ne les a pas : elle est rebasée avant tout créneau.
6. Un test de migration fixe sa cible explicitement (`migrate.upgrade(engine, "00NN")`) dès qu'il affirme une révision précise ; seuls les tests qui vérifient la tête elle-même (`test_pg_schema`, `test_pg_backup`) suivent la tête et sont mis à jour par la PR qui l'avance. Une PR qui avance la tête passe toute la suite d'intégration (créneau ou CI) avant d'être annoncée (constat du 2026-12-08 : trois tests de 0008 cassés par 0009 dans la PR #38).

| Numéro | Objet | Chantier | État |
| --- | --- | --- | --- |
| 0001 | Schéma initial (jalon 1.2) | — | Fusionnée |
| 0002 | Schéma `lab` : catalogue et lignée des jeux de données, registre d'expériences et d'exécutions, **journal global des expositions** et équivalences d'instruments (ADR 0035 § 2.5 et § 2.7), stratégies, journal des statuts avec décisions signées (ADR 0036), connaissances, régimes (jalon 2.2) | Chantier 2 | **Fusionnée (PR n°16) et appliquée à `traderia_dev` le 2026-12-07** ; validée par le propriétaire le 2026-12-07 ; schéma revu par la coordination (`docs/lab/registre-schema-0002.md`) ; aucune ligne de données dans la migration |
| 0003 | Type d'environnement de la base et déclencheurs de provenance (ADR 0034 § 3 et § 7) | Coordination | **Fusionnée (PR n°21) et appliquée à `traderia_dev` le 2026-12-07 en `OPERATIONAL`** (choix du propriétaire : base destinée aux observations XM de démonstration ; aucune autorisation de trading réel). Onze tables gardées ; `tia.costs` hors garde (la dépense d'un appel de modèle est réelle quelle que soit la provenance des entrées) |
| 0004 | — | — | **Non utilisé** : la migration `0006` est arrivée la première sur `main` avec ce numéro provisoire ; un numéro fusionné n'est pas renommé, les numéros croissent dans l'ordre d'arrivée et les trous sont admis |
| 0005 | — | — | **Non utilisé** (même raison) |
| 0006 | Marques de visibilité après validation de transaction pour `knowledge_revisions` et `regime_states` (deux tables typées en ajout seul, `lab.knowledge_visibility` et `lab.regime_visibility`). **Preuve de visibilité effective** demandée par le propriétaire le 2026-12-07 : barrière de validation par verrou consultatif (espace à deux entiers) ; l'écriture prend le verrou partagé dans le déclencheur différé avant de dater `visible_from`, le lecteur prend le verrou exclusif dans une transaction courte et lit la borne `L`, puis lit dans une transaction ultérieure ; un verrou de transaction n'est libéré qu'après que la validation est visible. La marge de 5 s reste une garde complémentaire contre un recul d'horloge (H-LAB-VIS-01), pas la preuve. `lock_timeout` des deux côtés (refus sûr). Tests : transactions concurrentes, longues, annulées, instantané `REPEATABLE READ` antérieur, écrivain en file derrière la barrière, détenteur bloqué | Chantier 2 | **Fusionnée (PR n°23) et appliquée à `traderia_dev` le 2026-12-07** (`down_revision = "0003"`) ; hypothèses H-LAB-VIS-01 (pas de recul d'horloge supérieur à la marge) et H-LAB-VIS-02 (`synchronous_commit = on`, vérifié sur la base) |
| 0007 | Budgets de requêtes du courtier partagés et bail du connecteur (ancienne « 0004 », `BudgetJournal`) | Chantier 1 | **Fusionnée (PR n°27) et appliquée à `traderia_dev` le 2026-12-08** (sauvegarde `traderia_dev-20261208T030615Z` restaurée et comparée dans `traderia_restore_pre0007`) ; revue de sécurité des fonctions `SECURITY DEFINER` du 2026-12-07 satisfaite ; verrous `broker:` ; plafonds non encore synchronisés depuis `config/compliance.yaml` |
| 0008 | Grand livre des budgets d'IA et journal des appels de modèles (ADR 0037, ancienne « 0005 ») | Chantier 3 | **Fusionnée (PR n°33) et appliquée à `traderia_dev` le 2026-12-08** (sauvegarde `traderia_dev-20261208T123740Z` restaurée et comparée dans `traderia_restore_pre0008`) ; plafonds en ajout seul vides : tout appel refusé ; verrous `model:` |
| 0011 | Stockage des sources en quarantaine (jalon 3.2, ADR 0038), rôle `tia_sources` | Chantier 3 | **Fusionnée (PR n°48)** ; `down_revision = "0010"` ; **pas appliquée** à `traderia_dev` (resté en `0009`) |
| 0009 | Vue d'agrégats des files `tia.queue_summary` (jalon 4.2) | Chantier 4 | **Fusionnée (PR n°38) et appliquée à `traderia_dev` le 2026-12-08 vers 18:45 UTC** ; numéro figé |
| 0010 | Règles de preuve du laboratoire en base (jalon 2.4) : preuves citées, fermeture des familles, fenêtre d'enregistrement ; révocation de `EXECUTE` pour `PUBLIC` sur les fonctions d'aide `lab.*` | Chantier 2 | **Fusionnée** ; `down_revision = "0009"` ; **pas appliquée** à `traderia_dev` (resté en `0009`) ; plan d'application `docs/runbook/plan-application-0010-0011.md`, non autorisé |
| à l'atterrissage | Décisions de gestion `tia.management_risk_decisions` et `ManagementCommand` v2 (ADR 0039 approuvée) | Chantier 1 | Écrite sous le numéro provisoire « 0012 » sur `lot1/gestion-0039` ; refus si une commande de gestion existe ; 17 tests d'intégration jamais exécutés |
| à l'atterrissage | Garde du laboratoire (`fa11ae6`) | Chantier 2 | Publication en brouillon autorisée ; **rang réservé `0013`** (après `tia_ui`) |
| à l'atterrissage | Règle des familles en base (`8055fb8`, provisoire « 9999 ») | Chantier 2 | Non présentée ; 14 tests de base jamais exécutés |
| 0012 | Droits minimaux de `tia_ui` (`0012_ui_least_privilege`) | Chantier 4 | **Fusionnée (PR n°59, 2026-12-15 19:16 UTC)** ; `down_revision = "0011"` ; **pas appliquée** à `traderia_dev` ; complément de preuve D12 en PR distincte (tests seuls) |
| à l'atterrissage | Registre des autorisations et révocations de dépense d'IA `tia.ai_spend_register`, fonction `tia.ai_spend_inscribe`, identité de l'installation `tia.deployment_identity` (n°7, N7-2) | Chantier 3 | DDL annoncée et acceptée par la coordination le 2026-12-15, sous conditions (droits `PUBLIC` retirés, exécution réservée à l'administration du propriétaire, hypothèse `pg_control_system()` prouvée sous le rôle réel, H-SPEND-1) ; écrite le 2026-12-15 (`0f369ca`, provisoire « 0012 », `down_revision` `0011`), 36 tests PostgreSQL jamais exécutés ; rôle d'écriture `tia_ops` provisoire, à confirmer par le propriétaire ; à présenter avant la PR |
| à l'atterrissage | Confidentialité des données des comptes (cinq tables existantes ; `broker_identities` protégée dès sa création) | Chantier 4 | Conception texte ; code soumis à V14-a, non remplie |

**État au 2026-12-15 (V14) : tête `0011`, une seule tête, sur `main` `8c1ae7bddb38cf793f52b3d9f90cc99a766694c7`.**
`traderia_dev` est en `0009` (déclaré) ; ni `0010` ni `0011` n'y sont appliquées. Une migration prend le numéro tête + 1
**au moment de son atterrissage** ; les numéros provisoires ne fixent aucune priorité. La coordination tient une seule
chaîne Alembic, linéaire.

### Réservations (prompt V16, P1-5)

Le registre fixe un **rang d'atterrissage, pas un numéro**. Un fichier ne prend son numéro (tête + 1) qu'au moment où
sa PR est la prochaine à atterrir. Les comptes rendus citent le rang et le numéro réservé, jamais un numéro de fichier
provisoire. **Une seule PR qui avance la tête Alembic à la fois**, dans l'ordre des rangs. Si un rang n'est pas prêt
(5/5, à jour, dépendances vérifiées), le suivant prêt passe. **Mise à jour V20-r1 (2026-12-15) : tête sur `main`
(`449887a`) : `0012`.** Les tests PostgreSQL d'une migration passent d'abord sur le conteneur jetable
`tia-pg-structure` (D14, port 5445, créneaux attribués par la coordination), puis en CI ; ce n'est pas une
qualification temporelle.

**Mise à jour V21-r1 (2026-12-15) : tête sur `main` (`60182bd`) : `0012`.** Les n°67 et n°68 n'apportent ni
migration ni dépendance ; aucune renumérotation n'est due à elles. Rangs inchangés ; numéros réservés : garde du Lab
`0013`, journal `0014`, confidentialité `0015`, puis registre des dépenses. L'ordre des PR (sans migration comprises)
est dans `docs/NEXT_STEPS.md` ; H-MODELS, sans migration, y est prioritaire.

| Rang | Prétendant | Branche, SHA | Numéro réservé | État |
| --- | --- | --- | --- | --- |
| 1 | Droits minimaux de `tia_ui` | PR n°59, fusionnée (`be0fa38`) | `0012` | **Fait** |
| 2 | Garde du budget de variantes | `lot2/garde-0014-v2` `45d21814300ea6609d178c1ffb023c72d0e12528` (fusion de `main` `60182bd`) | `0013` | `tia-pg-structure` : 259 réussis (V21-r1) ; publication en brouillon, puis CI |
| 3 | Journal des lectures du blocage durable (D6) | chantier 1, `f50fe018972a212a21bfb922a35ecafab08eae65` (E2) | `0014` | Placé avant la confidentialité et le registre des dépenses (chemin du premier ordre prioritaire ; budget d'IA à 0 USD) |
| 4 | Confidentialité des cinq tables existantes (V17-g) | chantier 4 | à l'atterrissage | Code hors ligne accordé |
| 5 | Registre des dépenses d'IA (n°7, N7-2, V17-k) | `lot3/registre-depense-b-c` `2354d3b34209ee38a35e3176ac54c979ba865a3a` | à l'atterrissage | Preuve PostgreSQL effective exigée avant intégration (`tia-pg-structure`, puis CI) |
| 6 | Décisions de gestion (ADR 0039) | `lot1/gestion-0039` `b17f42d9eb821f05ab2d5a7516ec54abaa3e38bd` | à l'atterrissage | À présenter |
| 7 | Familles du laboratoire | `lot2/famille-signal-base` `8055fb83185fff2b7842b4528961f4424215cd73` | à l'atterrissage | Après les rangs 2 et 4 |

Versions de `SignedEnvelope` (`CONTRACT_VERSION` = 2 sur `main` ; `envelope_version` reste 1) :

| Ordre | Prétendant | Réservation |
| --- | --- | --- |
| version suivante | Autorisation et révocation de dépense d'IA (N7-3, `lot3/contrat-aispend` `81db5900ff642ac28efe6d6da98b4c97fa49a618`) | **Réservée** (V16) |
| la d'après | Blocage durable des pertes (n°6) | **Réservée** (V16) ; v5 en rédaction |
| ensuite | Droits des sources (n°9, sous réserve du n°8) | Aucune |

Les anciennes enveloppes signées restent vérifiables avec leurs règles.

Versions des modèles de contrats figés (`CONTRACT_VERSION` de chaque modèle), réservées le 2026-12-15 :

| Modèle | Version | Réservée à | Branche d'origine |
| --- | --- | --- | --- |
| `RateLimitPolicy` | 2 | n°4 (ADR 0040, option A) **et** n°10 (amendement de l'ADR 0024), une seule montée, une seule PR | `lot1/politique-debits-v2`, contenue dans `lot1/gestion-0039` |
| `RiskDecision`, `OrderCommand` | 2 | n°1 (limites d'entrée signées) | `lot1/prix-limite` (`f551a02`) |
| `EntryBounds` | 1 (nouveau) | n°1 | `lot1/prix-limite` |
| `ManagementRiskDecision` | 1 (nouveau) | n°3 (ADR 0039) | `lot1/gestion-0039` |
| `ManagementCommand` | 2 | n°3 (ADR 0039) | `lot1/gestion-0039` (`1e2e77d`) |
| `CycleClosure` | 2 | n°5 (ADR 0042 § 1) ; partie SQL et déclencheur hors de portée, sans migration. Condition de la future migration : `contract_version` déduit du contenu, ou `records.py` refuse la v2 jusque-là | `lot1/cloture-cycle-vide-n5` |

Un code repris depuis `main` (cherry-pick -x) garde la réservation de sa branche d'origine.

Règles de gestion (confirmées par le propriétaire le 2026-12-06) :

- **Une migration appliquée n'est plus modifiée.** Une fois qu'une migration a été appliquée dans un environnement
  persistant (base `traderia_dev` du poste, VPS, toute base non jetable), elle n'est ni réécrite, ni renumérotée, ni
  supprimée. Toute correction prend la forme d'une nouvelle migration, réservée ici.
- **Procédure explicite pour un environnement persistant** : avant d'appliquer une migration, on fait une sauvegarde
  vérifiée (restauration éprouvée) et on note la révision de départ. On applique ensuite la migration, puis on
  contrôle la révision obtenue, les contraintes et le nombre de lignes. Un retour arrière (`downgrade`) ne s'y fait
  qu'avec l'accord du propriétaire.
- Avant toute fusion, une migration est éprouvée sur les bases jetables des tests, à la montée comme à la descente.
- Aucune migration ne réécrit une ligne existante pour en changer la provenance (ADR 0034 § 7).

### Ordre d'application des migrations (2026-12-07)

Le développement n'attend pas l'application ; l'application suit strictement la chaîne des prérequis.

| Étape | Prérequis | Base jetable (tests) | `traderia_dev` (persistante) |
| --- | --- | --- | --- |
| Contrats v2 (ADR 0034, 0036) | Aucun : pas de changement de schéma | — | — |
| `0002` (chantier 2) | `0001` appliquée | À chaque test d'intégration | Après fusion de la PR 2.2 : sauvegarde vérifiée, `alembic upgrade 0002`, contrôle (tables, déclencheurs, droits), puis expositions `DECLARED` de `research/sim_v2` et `sim_v3` par l'outil du registre |
| `0003` (coordination) | `0002` appliquée et contrats v2 fusionnés | Dès sa PR (montée et descente) | **Faite le 2026-12-07** : contrôle préalable (tables gardées vides, seules lignes avec provenance : 2 expositions `EXTERNAL_HISTORICAL` du schéma `lab`, hors garde), sauvegarde `traderia_dev-20261207T161354Z` restaurée dans `traderia_restore_pre0003` et comparée (révision, tables, déclencheurs, lignes, empreinte), `traderia db migrate --environment-kind OPERATIONAL`, contrôle (type, 11 gardes, droits, refus de modification du type par le rôle propriétaire) |
| `0004` et suivantes | La précédente, dans l'ordre réel d'arrivée sur `main` | À chaque PR, sur bases jetables `SIMULATION` et `OPERATIONAL` | Même procédure, après fusion |

Une migration déjà appliquée dans un environnement persistant n'est jamais modifiée : une correction est une nouvelle
migration. La CI applique toute la chaîne sur une base vide à chaque PR.

Ordre confirmé par le propriétaire le 2026-12-07 : `0002` (registre permanent du laboratoire), `0003` (séparation des
environnements opérationnel et simulé), `0004` (journal des budgets de requêtes XM). Avant chaque application sur
`traderia_dev`, la coordination vérifie la chaîne Alembic : une seule tête (`alembic heads`), historique linéaire
(`0001` → `0002` → `0003` → `0004`), `down_revision` de chaque fichier égal à la précédente, révision courante de la
base égale à la précédente. Aucun service opérationnel de collecte ni de qualification n'est activé avant la mise en
place et la vérification des protections de provenance (`0003` appliquée, type d'environnement lu par les services,
reçu de provenance du connecteur).

### Séparation des fichiers Parquet et garde d'espace disque (2026-12-07)

Les contraintes PostgreSQL ne protègent pas les fichiers. Demande du propriétaire, conception du chantier 1 acceptée
par la coordination, livrée dans la PR du jalon 1.5 :

- marqueur `<racine>/ENVIRONMENT.json` (type, date, empreinte), créé une seule fois par `MarketStore.initialize_root`,
  jamais réécrit ; empreinte contre l'accident, pas contre un adversaire ;
- `MarketStore(racine, horloge, kind=…)` refuse une racine sans marqueur, un type différent, et toute ligne dont la
  provenance ne correspond pas au type (`OPERATIONAL` : `XM_DEMO` seulement, reçu exigé ; `SIMULATION` : `SIMULATED`
  seulement ; `EXTERNAL_HISTORICAL` réservé au laboratoire) ; sans type, le magasin est en lecture seule ;
- registre de couverture et manifestes sous la même racine marquée ;
- au démarrage du collecteur, le type de la base (`check_startup`) doit égaler celui du marqueur ;
- deux racines configurées distinctes et non imbriquées : opérationnelle `D:\TraderIA-Data\market` (D: réservé aux
  données financières et aux sauvegardes, décision du propriétaire du 2026-12-07), simulée ailleurs ;
- `DiskGuard` (`storage/disk.py`) : plancher d'espace libre (20 Go par défaut sur D:) vérifié avant chaque lot
  d'écriture et chaque compactage (sortie estimée comprise), erreur typée et journal ; réutilisé avant chaque
  sauvegarde.

Les catalogues du laboratoire gardent leurs propres racines (jeu de données et version), ouvertes en lecture seule
par le magasin de marché.

## 5. Interfaces critiques entre le contrôle et l'IA

Garanties tenues par la coordination ; toute modification passe par elle, puis par le propriétaire.

1. **Entrée unique du contrôle** : `TradeIntent` et `ManagementIntent` (figés), écrits par `tia_strategy` ou
   `tia_agent`, publiés sur `control.intents`. Aucune autre voie n'atteint le Risk Engine, le Compliance Engine, la
   passerelle ou le terminal.
2. **Sorties** : `RiskDecision`, `ComplianceDecision` (`CheckResult` motivés), `OrderCommand` signée HMAC par le
   service de contrôle seul ; l'agent lit décisions et refus, jamais les commandes ni les clés.
3. **Frontières vérifiées en CI** : import-linter (l'IA, le laboratoire et les stratégies n'importent ni
   `traderia.control`, ni `traderia.mt5`, ni `traderia.vault`, ni `traderia.notify` ; l'IA n'importe pas
   `traderia.collect`) ; droits PostgreSQL (tests de moindre privilège : `tia_agent` n'écrit que des intentions).
4. **Intégrité** : le Risk Engine refuse tout nouveau risque si la dernière vérification n'est pas propre ou pas
   fraîche (ADR 0033 §6).
5. **Aucun mode** « debug », « simulation » ou « test » ne raccourcit la chaîne en démo.
6. Les comparaisons A/B/C utilisent les mêmes moteurs de contrôle et les mêmes conditions (ADR 0031).

## 5 bis. Décisions de coordination (2026-12-06, revue des premiers travaux)

| Sujet | Décision |
| --- | --- |
| Jalon 1.3 (`core/ports.py`, `docs/contracts/README.md`) | Accepté sans réorganisation du fichier ; une seule demande avant la PR : `Timeframe` défini une fois dans `core/contracts/market.py` et importé par `core/ports.py` (fait le 2026-12-06 ; à importer depuis `traderia.core.contracts.market`, non réexporté par `ports.py`) ; `operational_origin` déplacé dans `core/provenance.py` |
| Provenance | ADR 0034 **acceptée** (2026-12-06) : étiquetage honnête (`SIMULATED` admis en démo dans sept contrats v2), provenance tirée du port, cloisonnement `OPERATIONAL` / `SIMULATION` vérifié par la base (migration `0003`) ; le jalon 1.3 n'en dépend pas |
| Contrats du laboratoire | ADR 0035 **acceptée** (2026-12-06) : gel des huit contrats à la fusion de la PR 2.1, après six ajustements (`RegimeState`, `KnowledgeEntry`, provenance la plus faible, `Timeframe` unique, suivi global des échantillons scellés, portée des preuves simulées) |
| Échantillons scellés sur un autre flux de prix (proposition du chantier 2) | Même marché et même période sur un autre flux = chevauchement pour une confirmation `MARKET` ; équivalences d'instruments déclarées au catalogue ; **validé par le propriétaire le 2026-12-07** et étendu : aucun changement de courtier, de symbole, de source, d'unité de temps ou de transformation ne rend une période exploitée à nouveau confirmatoire ; équivalences déclarées, justifiées, versionnées, vérifiables, jamais déduites des noms ; comparaisons techniques libres ; ADR 0035 § 2.7 |
| Migration `0002` (revue du schéma, 2026-12-07) | Favorable. Les quatre tables provisoires `lab.*` de la `0001` sont remplacées, avec un refus si l'une contient une ligne ; `traderia_dev` vérifiée vide. L'édition de `roles.py` est accordée, limitée au schéma `lab`. Pas de `data_origin` sur `strategies`, `strategy_status_changes` et `instrument_equivalences` (code, décisions et déclarations, exception documentée). `tia_ops` écrit les décisions du propriétaire seulement avec une **enveloppe signée par la clé owner**, vérifiée avant insertion et exigée par un `CHECK`. Décisions du propriétaire : document signé `StrategyStatusDecision` (ADR 0036, PR des contrats v2) au lieu de signer `StrategyStatusChange` (figé, sans empreinte ni anti-rejeu). Revue du 2026-12-07 : journal global des expositions approuvé, clé de nom normalisé retirée des correspondances automatiques (signal de revue seulement). La coordination applique la migration sur `traderia_dev` |
| `core/contracts/__init__.py` | Édition du chantier 2 acceptée (import, `DRAFT_V0`, `__all__`), puis passage en `FROZEN_V1` au gel |
| `docs/contracts/README.md` | Section « Port courtier » du chantier 1 acceptée ; section « Laboratoire » et décompte mis à jour par la coordination au gel |
| Données FTMO (`research/sim_v2`) | **Droits non établis** (`docs/reports/2026-12-06-droits-historique-ftmo.md`). **Source abandonnée par le propriétaire le 2026-12-07** : aucun téléchargement, nouvel import ni usage opérationnel ; les résultats de `research/sim_v2` et `sim_v3` qui en dépendent restent tracés mais ne prouvent ni qualification ni rentabilité (avis dans leurs README, chantier 2) ; périodes consignées comme expositions `DECLARED` ; résultats futurs reconstruits sur des données aux droits établis, XM d'abord. Pour mémoire, la règle initiale était : recherche préliminaire possible sous réserve des droits ; aucun téléchargement ni import définitif avant que le dépôt d'origine, la version, la licence du dépôt, les droits sur les données, la provenance, la couverture, la qualité, les limites et les écarts avec XM soient documentés et confirmés par le propriétaire ; jamais présentées comme des données XM (`EXTERNAL_HISTORICAL`) |
| Ordre d'intégration | Fait le 2026-12-07 : PR n° 12, 13, 14 fusionnées, `main` vérifiée (980 tests). Suite : PR des contrats v2 (ADR 0034 et 0036), puis jalon 1.4 partie B et PR 2.2 (`0002`), puis `0003` |

### Interfaces du chantier 3 stabilisables dès maintenant (sans connecteur XM)

| Interface | État | Quand |
| --- | --- | --- |
| `TradeIntent`, `ManagementIntent`, `RiskDecision`, `ComplianceDecision`, `CheckResult` | Figés ; `SIMULATED` admis en démo après l'ADR 0034 | Maintenant |
| File `control.intents`, tables d'intentions, rôle `tia_agent` | Fusionnés (jalon 1.2) | Maintenant |
| `RegimeState`, `KnowledgeEntry` (lecture) | Gel par l'ADR 0035 | Jalon 2.1 |
| `MarketStore.as_of` (provenances nommées, `available_at`) | Fusionné (jalon 1.2) | Maintenant |
| `ModelRequest`, `ModelResponse`, `ModelRegistryEntry`, `CostEntry` | Brouillons v0, à geler au jalon 3.1 | Ouverture du chantier 3 |
| `SourceDescriptor`, `LicenceRights`, `SourceItem`, `SourceContribution` | Brouillons v0, à geler au jalon 3.2 | Chantier 3 |
| `ResearchModelPort` (laboratoire → passerelle de modèles) | À définir par le chantier 2 (2.6) avec le chantier 3 | Jalon 2.6 |
| Univers éligible publié par le contrôle | Contrat à définir au jalon 1.6, relu par la coordination | Jalon 1.6 |

### Démarrage du chantier 3 : dépendances et coordination des contrats (2026-12-06)

Le propriétaire demande de démarrer le Market Intelligence Engine et l'AI Trader sans attendre la fin du connecteur.
Le **jalon 3.1 ne dépend que du jalon 1.2 (fusionné)** et peut commencer. Les jalons 3.1 à 3.5 se développent sur
données `SIMULATED` et fournisseurs factices. Les régimes réels attendent le jalon 2.7, l'éligibilité réelle le
jalon 1.6.

Points à trancher dans les ADR de gel du chantier 3 (3.1 `models`, 3.2 `sources`), relus par la coordination et le
chantier 2. Les quatre familles de contrats suivent une même règle temporelle : **un lecteur placé à l'instant t ne
voit que ce qui était connaissable à t**.

| N° | Contrat | Point de coordination | Avec |
| --- | --- | --- | --- |
| M1 | `ModelRequest` | Instant simulé (`as_of`) pour les rejeux. Le routeur refuse, dans un rejeu à t, un modèle dont `knowledge_cutoff` est postérieur à t (le modèle connaît l'avenir). Sémantique alignée sur `RegimeState.model_trained_until` | Chantier 2 |
| M2 | `ModelRequest` / `ModelResponse` | Provenance des contenus : la réponse hérite de la provenance la plus faible des données fournies (ADR 0034 § 4). Une analyse tirée de données `SIMULATED` n'alimente jamais une décision opérationnelle | Coordination |
| M3 | `ModelRequest` | Aucun secret dans une requête (test) ; tout contenu externe en `untrusted` ; classes de données autorisées par rôle (`allowed_data_classes`) | Coordination |
| M4 | `CostEntry` (`portfolio.py`) | Gelé au jalon 3.1. Budgets par jour, par rôle et par expérience, cohérents avec les budgets d'expérience du laboratoire (`ExperimentSpec`) | Chantier 2 |
| S1 | `SourceItem` | Instant de disponibilité explicite (`available_at`, en pratique `fetched_at`), distinct de `published_at`. Un élément rattrapé après coup est marqué comme tel ; dans un rejeu, il ne sert qu'à l'exploration | Chantier 2 |
| S2 | `SourceItem` | Toujours en quarantaine et transmis aux modèles en `untrusted` ; les instruments cités sont des données, jamais des consignes | Coordination |
| S3 | `LicenceRights` / `DatasetLicence` | Une seule sémantique des droits : preuve citée, confirmation `OWNER` pour la conservation et l'exploitation, redistribution distincte. Le cas FTMO sert de référence (`docs/reports/2026-12-06-droits-historique-ftmo.md`) | Chantier 2 |
| P1 | `TradingExperimentResult`, `PortfolioReport`, `ExperimentCampaign` | Restent en brouillon v0. Gel par la coordination avant le jalon 3.6 (agent en ombre et en démo) ou le lot 5. `ExperimentCampaign` reste `XM_DEMO` (ADR 0034) | Coordination |
| R1 | `RegimeState` (lecture) | L'agent lit par `usable_at(t)` seulement : un état est un contexte, jamais une consigne. Le journal des décisions (3.5) cite `state_id` et `model_version` | Chantier 2 |
| R2 | `KnowledgeEntry` (lecture) | Lecture par `knowledge_as_of(entries, t)`. Seules les affirmations `MARKET` sans entrée `SIMULATED` peuvent fonder une décision opérationnelle (ADR 0035 § 2.6) | Chantier 2 |

**Les dix points sont confirmés par la coordination le 2026-12-07** (propriétaire : démarrage effectif du jalon 3.1,
sans attendre 1.4 ni 2.2). Ils entrent dans les ADR de gel du chantier 3.

### Arbitrages pour le chantier 3 (2026-12-07)

Principe : stabiliser d'abord les contrats et les interfaces indépendants de MT5 ; tout se développe et s'éprouve sur
données `SIMULATED` et fournisseurs factices, sans données XM.

| Sujet | Arbitrage | Jalon, responsable |
| --- | --- | --- |
| Contrats `models` | Gel au jalon 3.1 par l'ADR **0037** (numéro réservé au chantier 3 ; 0036 est prise par les décisions de statut signées). Ajouts avant gel : `as_of` (instant simulé, M1), `input_origins` (provenances des données fournies ; la réponse porte la plus faible, M2), `knowledge_cutoff` contrôlé par le routeur dans un rejeu. Aucun secret dans une requête (test de garde, M3) ; `secret_ref` est un nom d'entrée du coffre-fort, lu par la passerelle seule | 3.1, chantier 3 ; relecture coordination |
| Contrats `sources` | Gel au jalon 3.2. `available_at` distinct de `published_at` (S1) ; quarantaine et `untrusted` permanents (S2) ; droits `LicenceRights` alignés sur `DatasetLicence` : preuve citée, confirmation du propriétaire pour la conservation et l'usage algorithmique ; source refusée = jamais collectée (S3, cas FTMO) | 3.2, chantier 3 avec le chantier 2 |
| Contrats `portfolio` | Restent en brouillon v0 (P1). `CostEntry` est figé au 3.1 avec la passerelle (M4) ; `TradingExperimentResult`, `PortfolioReport` et `ExperimentCampaign` sont figés par la coordination avant 3.6 | 3.1 (`CostEntry`), avant 3.6 (le reste) |
| `RegimeState` | Lecture seule par `usable_at(t)` ; un état est un contexte, jamais une consigne ; le journal des décisions cite `state_id` et `model_version` (R1). Avant 2.7, l'agent lit des états `SIMULATED` produits par le générateur du laboratoire | 3.3, avec le chantier 2 |
| Connaissances du laboratoire | Lecture seule par `knowledge_as_of(entries, t)` ; seules les affirmations `MARKET` sans entrée `SIMULATED` fondent une décision opérationnelle (R2). Interface décrite par le chantier 2 (`docs/lab/interface-lot3.md`) ; rôle `tia_agent` en lecture seule | 3.3, avec le chantier 2 |
| Intentions de trading | L'agent produit des `TradeIntent` et `ManagementIntent`, jamais une décision ni une commande. `source.approach` = `AGENT` ou `HYBRID` ; `declared_status` n'est jamais cru. `data_origin` vient du port de marché (`operational_origin` en démo XM, `SIMULATED` en simulation), jamais d'un choix de l'agent ; contrats v2 : `SIMULATED` admis en démo (ADR 0034) | 3.4 à 3.6, chantier 3 |
| Disponibilité temporelle | Règle commune : un lecteur placé à t ne voit que ce qui était connaissable à t (`usable_at`, `knowledge_as_of`, `available_at`, `as_of`, `MarketStore.as_of`). Test d'anticipation obligatoire pour chaque lecture de l'agent | 3.1 à 3.5, chantier 3 |
| Budgets et coûts des services d'IA | `budget_usd_max` par requête ; plafonds par jour, par rôle et par expérience tenus par la passerelle, qui refuse avant l'appel ; chaque appel produit une `CostEntry` ; budgets du laboratoire (`ExperimentSpec`) imputés sur le même compteur ; **aucun abonnement ni service payant sans accord du propriétaire** : fournisseurs factices et modèles locaux d'abord | 3.1, chantier 3 avec le chantier 2 |
| Frontières d'accès aux moteurs de contrôle | Contrats d'import existants maintenus (l'agent n'importe ni `traderia.control`, ni `traderia.mt5`, ni `traderia.vault`, ni `traderia.notify`). L'agent dépose ses intentions par un port du noyau (dépôt en ajout seul) ; la base lui accorde `INSERT` sur `trade_intents` et `management_intents` seulement, et la lecture de vues (compte, éligibilité du 1.6, connaissances, régimes) ; lecture seule des refus de **ses propres** intentions (vue limitée : statut de la décision du Risk Engine et du Compliance Engine, `CheckResult` avec `rule_id`, `passed`, `detail`), pour sa mémoire de décision (arbitrage D1 du 2026-12-07, conforme au prompt du chantier 3 § 5) ; jamais d'accès aux commandes, mandats, certificats, à l'arrêt d'urgence ni aux décisions visant d'autres émetteurs. Contrats d'import ajoutés au 3.1 : la passerelle de modèles et les sources n'importent ni `traderia.control`, ni `traderia.mt5`, ni `traderia.agent` ; l'agent n'importe ni `traderia.lab`, ni `traderia.models_gateway`, ni `traderia.sources` (ports du noyau seulement, assemblage par la racine de composition) | 3.1 (contrat d'import), 3.4 (port de dépôt), coordination pour les droits de la base |

Propositions du chantier 3 revues le 2026-12-07 :

| N° | Proposition | Décision de coordination |
| --- | --- | --- |
| X1 | `ModelGatewayPort` dans `core/ports.py`, commun à l'agent et au laboratoire (remplace le `ResearchModelPort` prévu au 2.6) | Accepté. Section nouvelle de `core/ports.py` écrite par le chantier 3, relue par la coordination et le chantier 2 avant la PR 3.1 |
| X2 | `LabReadPort` (`knowledge_as_of`, états de régime utilisables à t) | Accepté sur le principe ; signature arrêtée avec le chantier 2, implémentée par lui (stockage `lab`) ; jusque-là, double de test `SIMULATED` |
| X3b | Contrat d'import de l'agent (ni `lab`, ni `models_gateway`, ni `sources`) | Accepté (ligne « Frontières » ci-dessus) |
| X5 | `core/contracts/intelligence.py` et `decisions.py` en brouillon v0 | Accepté en `DRAFT_V0`, gel avec P1 avant 3.6 ; `data_origin` ou `input_origins` obligatoires, instants de disponibilité explicites, décision écrite une fois et issue en ajout seul ; aucun secret |
| X6 | `CostEntry.experiment_id` (`Slug`) face aux expériences du laboratoire (`UUID`) | Deux champs typés plutôt qu'un codage dans une chaîne : `experiment_id` (`Slug`, expériences de trading) et `lab_experiment_id` (`UUID`), exclusifs, selon `scope` ; à arrêter avec le chantier 2 avant le gel de `CostEntry` |
| D1 | Lecture des refus du contrôle par l'agent | Accepté : vue en lecture seule limitée aux refus de ses propres intentions (ligne « Frontières ») |

Le propriétaire a validé le 2026-12-07 le cadrage du jalon 3.1, l'ADR 0037, D1, X1 à X6, le gel de `models` et de
`CostEntry`, les règles d'import et les budgets ; implémentation autorisée. Revue indépendante par la coordination
de tout changement transversal (noyau, contrats, schémas, `pyproject.toml`, rôles et droits). Points de vigilance
exigés, chacun prouvé par des tests : appels concurrents et idempotence ; réservation atomique des budgets avant
l'appel puis règlement au coût réel, sans course entre vérification et action ; confidentialité (classes de données
par fournisseur, aucun secret, contenu externe `untrusted`, journaux rédigés) ; biais temporel des modèles dans les
rejeux (modèle dont la date de connaissance suit l'instant rejoué refusé, ou résultat limité à l'exploration ; date
inconnue traitée comme postérieure). Les règles d'import sont une protection d'architecture ; elles ne remplacent
ni l'isolation des processus, ni les droits, ni la séparation des secrets au déploiement.

Revue des fichiers transversaux du 3.1 par la coordination (2026-12-07) : `CostEntry` figé en v1 compatible avec
`tia.costs` ; garantie `VERIFIED_CUTOFF` contrôlée sur les seules réponses abouties (une réponse refusée porte la
garantie demandée, jamais `confirmatory`) ; avant la PR : marge réglable sur la date de connaissance (30 jours
calendaires par défaut, date des données d'entraînement au registre), contrats d'import élargis (`vault` et `lab`
interdits à la passerelle et aux sources ; `models_gateway` interdit au laboratoire), retrait de l'extra `models`
inutilisé. Avant le service en démo : classes de données déduites du type des entrées (3.4) ; passerelle en service
distinct, sous son propre compte, seule à lire les clés des fournisseurs.

Arbitrage du 2026-12-07 sur la visibilité dans `LabReadPort` (connaissances et régimes) : conjonction stricte
`recorded_at` (horloge de la base) ≤ t **et** `usable_at(t)`, conformément à la règle du propriétaire (date de
disponibilité et date effective d'enregistrement). La branche « recalculé » de `RegimeState.usable_at` reste valide
dans le contrat, pour les seules reconstructions à date internes au laboratoire, marquées comme telles et jamais
servies par `LabReadPort`. Aucun changement de contrat ; une phrase dans l'ADR 0037. Confirmé par le propriétaire
le 2026-12-07, avec deux exigences : documenter la différence entre l'instant d'insertion (`recorded_at`,
`clock_timestamp()`) et la visibilité effective après validation de la transaction ; prévoir un test de transaction
concurrente à l'intégration des interfaces de lecture (chantier 2, jalon 2.3) et de la mémoire de décision
(chantier 3, jalon 3.4), pour qu'un rejeu n'exploite jamais une donnée qui n'était pas encore visible.

Décisions du propriétaire du 2026-12-07 sur les chantiers : passerelle REST + `httpx` (sans SDK) validée
définitivement, appels payants interdits ; mode dégradé XM décidé au jalon 1.6 (aucune réserve locale d'ici là,
réduction du risque démontrable seulement, aucune augmentation) ; ADR 0034 § 4 précisée ; plan du 2.3 validé ;
ADR 0036 point 9 (intégrité dégradée), livré par la coordination dans le noyau avant le 1.6.

Ressources : le chantier 3 s'ouvre quand la mémoire libre en charge dépasse 4 Go et qu'aucune suite PostgreSQL ne
tourne. Le 2026-12-06, il y avait 4,1 Go libres et le chantier 2 préparait sa suite complète : le chantier 3 démarre
donc après la PR 2.1, sur vérification. Son worktree est réaligné sur `main` (`81ec0c9`).

## 6. Plan des dépendances

```
main (jalons 1.0 à 1.2, contrats v1, stockage)
 ├─ Chantier 1 : 1.3 ─► 1.4 (code) ─► 1.6 ─► 1.4 (démo) ─► 1.5 ─► 1.7 ─► 1.8 ─► 1.9 ─► 1.10 ─► 1.11 (porte 1) ─► 1.12
 ├─ Chantier 2 : 2.1 ─► 2.2 ─► 2.3 ─► 2.4 ─► 2.5 ─► 2.6 ─► 2.7 ──────────────► 2.8 (attend données XM du 1.5)
 ├─ Chantier 3 : 3.1 ─► 3.2 ─► 3.3 ─► 3.4 ─► 3.5 ─► 3.6 ─► 3.7 ──────────────► 3.8 (attend porte 1)
 └─ Chantier 4 : 4.1 ─► 4.2 ─► 4.3 ─► 4.4 ─► 4.5 ─► 4.6 (attend 3.6) ─► 4.7 (attend 1.9, 1.10)

Croisements : 2.7 utilise les sources de 3.2 (littérature) ; 3.3 lit les régimes de 2.7 ; 3.4 lit l'éligibilité de 1.6 ;
2.6 branche ResearchModelPort sur la passerelle 3.1 ; 4.x affiche ce que publient 1.x, 2.x, 3.x.
```

## 7. Intégration

- Une PR par jalon, courte ; rebase sur `origin/main` avant l'accord du propriétaire, jamais après ; CI verte sur le
  dernier commit (cinq contrôles requis) ; **fusion par le propriétaire**, ou par la file de fusion pour les seules PR
  de la liste qu'il a approuvée (`docs/runbook/file-de-fusion.md`). La liste peut aussi autoriser, PR par PR, la sortie du
  brouillon et l'adoption d'ADR, de contrats ou de migrations. Aucun commit ni rebase sur une PR de la liste, sinon
  elle en sort jusqu'à un nouvel accord. Aucune session ne touche à la liste, à `GEL`, à `FILE_DE_FUSION`, à
  l'environnement `fusions`, à l'application GitHub ni à sa clé.
- Ordre de fusion quand plusieurs PR sont prêtes : dépendances et contrats d'abord, puis chantier 1 (chemin
  critique), puis 2, 3, 4. Après chaque fusion, la coordination vérifie la CI de `main`, met à jour `PROGRESS`,
  `NEXT_STEPS`, `CHANGELOG`, et signale aux autres chantiers de se rebaser.
- Conflit sur une ligne d'enregistrement (`cli/app.py`, `api/routers.py`) : résolu par le chantier qui se rebase ;
  conflit sur un fichier transversal : arbitré par la coordination.
- Une PR qui touche un fichier d'un autre chantier est refusée par la coordination, sauf accord écrit.

## 8. Répartition des modèles Claude

| Session | Modèle par défaut | Passer à l'autre modèle quand |
| --- | --- | --- |
| Coordination (architecture, ADR, interfaces, intégration, sécurité) | **Opus** | Sonnet pour la mise à jour mécanique des documents de continuité |
| Chantier 1 | **Opus** pour 1.4 (sécurité du mode), 1.6 (contrôle), 1.7 (au plus une fois), 1.8 (gardien), 1.11 | **Sonnet** pour 1.3 (`FakeBroker`), 1.5 (collecte), 1.9 et 1.10 (services, notifications), avec relecture Opus des parties sécurité |
| Chantier 2 | **Opus** pour 2.2, 2.4, 2.6 (méthode statistique, boucle autonome) | **Sonnet** pour 2.1, 2.3, 2.5, 2.7 (données, moteur, études), relecture Opus des tests d'anticipation |
| Chantier 3 | **Opus** (agent, injection, incertitude, sécurité de la passerelle) | **Sonnet** pour les adaptateurs de fournisseurs et de sources (3.1, 3.2) |
| Chantier 4 | **Sonnet** (composants, vues, API de lecture) | **Opus** pour 4.7 (passkeys, VPN, CSRF, opérations sensibles) |
| Sous-agents de recherche dans le code | Haiku ou Sonnet | — |

Économie : une session par chantier, pas de sous-agents multiples sans nécessité ; reprendre une session par ses
documents d'état plutôt que par une longue conversation ; niveau d'effort élevé réservé aux jalons de sécurité.

## 9. Ressources du poste (16 Go, i7-7700HQ, GTX 1060 3 Go)

- Au plus **deux charges lourdes** à la fois parmi : terminal MT5 et collecte continue, backtest du laboratoire,
  serveur Vite, suite complète de tests d'intégration.
- **Tests (2026-12-06, mémoire libre très basse)** : pendant le développement, chaque session lance les tests ciblés
  de ses fichiers et `pytest -m "not demo and not integration"` ; la suite complète avec PostgreSQL (`-m "not demo"`)
  ne se lance qu'avant un commit de jalon ou une PR, **une session à la fois**. Avant toute charge lourde, vérifier
  la mémoire libre (au moins 1,5 Go) ; sinon attendre ou prévenir la coordination. Aucun logiciel ni processus de
  l'utilisateur n'est fermé sans son accord.
- PostgreSQL partagé (`traderia-pg16`, 1 Go au plus) ; une base jetable par session de tests (les sessions peuvent
  tester en même temps).
- WSL2 est aujourd'hui réglé à 10 Go (projet BRVM) : l'application des réglages validés (6 Go) libère de la mémoire
  pour Windows, sur accord explicite (`docs/NEXT_STEPS.md`).
- Démarrage conseillé : coordination, chantier 1, chantier 2 ; chantier 3 quand 2.2 est fusionné ou que la mémoire
  libre dépasse 4 Go en charge ; chantier 4 ensuite.
