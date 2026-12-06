# Rapport du jalon 1.2 — stockage

Branche `lot1/jalon-1.2` (depuis `main` = `fc145ae`, fusion de la PR n°6). Date : 2026-12-06. Aucune fusion
automatique : la PR est fusionnée par le propriétaire après CI verte sur son dernier commit. Aucun ordre, aucune
connexion à un compte de courtier ; le mode réel reste verrouillé (`REAL_TRADING_AVAILABLE = False`, plus un second
verrou dans le schéma). Toutes les données des tests sont fictives et marquées comme telles.

```
Jalon : 1.2 — stockage
Fait : PostgreSQL 16 (schéma 0001, rôles en moindre privilège, flux chaînés, contrats, files), Parquet et DuckDB,
       sauvegarde et restauration vérifiées, points de contrôle signés extérieurs (ADR 0033), import des registres
       du 1.1, CLI db, CI PostgreSQL
Tests : pytest -m "not demo" : 564 réussis, 1 ignoré ; dont 90 d'intégration PostgreSQL ; ruff, mypy strict
        (118 fichiers), lint-imports (7), schémas inchangés, porte de couverture (control/ 100 %)
Critères d'acceptation couverts : AC1-06 (prouvé), AC1-07 et AC1-03 sur PostgreSQL ; socle de AC1-21, AC1-22,
        AC1-23, AC1-27
Écarts et décisions : marqueur .migrated.json au lieu d'un renommage *.imported (§10) ; table experiment_results
        alignée sur son contrat ; S2 non exécutée (attente du propriétaire)
Questions : §10 et docs/NEXT_STEPS.md
Suite : chantiers parallèles (§12) et jalon 1.3
```

## 1. Fonctionnalités réellement implémentées

| Élément | Livré | Fichiers |
| --- | --- | --- |
| Port de flux chaîné | `ChainedStream` : les registres anti-rejeu, le budget global et l'audit fonctionnent sur fichier (1.1) ou sur table PostgreSQL, avec les mêmes règles et la même empreinte par enregistrement | `storage/chained_log.py`, `control/registry.py`, `control/global_budget.py`, `storage/audit.py` |
| Flux chaînés PostgreSQL | `PgChainedStream` : ajout dans une transaction sous verrou consultatif propre au flux, clé `(flux, seq)`, corps JSON exact, chaîne revérifiée à la lecture, tête revérifiée à l'ajout, `build` en échec = rien d'écrit | `storage/db/streams.py` |
| Schéma 0001 | 38 tables `tia` et 4 tables `lab` ; contrats en JSON canonique exact avec empreinte SHA-256, colonnes de clé et clés étrangères (chaîne intention → décisions → commande → compte rendu → transaction) | `storage/db/migrations/versions/0001_initial_schema.py` |
| Moindre privilège | `tia_owner` sans connexion et 7 rôles de service ; INSERT et SELECT seulement sur 36 tables en ajout seul ; déclencheurs qui refusent UPDATE, DELETE et TRUNCATE **même au propriétaire** ; files et état des services limités colonne par colonne et ligne par ligne (RLS) | `storage/db/roles.py`, migration |
| Second verrou du réel | `CHECK (mode = 'DEMO')` et provenance `XM_REAL` refusée dans les tables d'ordres et de comptes ; le magasin Parquet refuse aussi `XM_REAL` | migration, `storage/market.py` |
| Magasin des contrats | `ContractStore.put` idempotent (même contenu = sans effet, autre contenu = refus, jamais d'écrasement), dans une transaction fournie ou non ; `get` revalide contrat et empreinte ; registre comptable chaîné par (compte, mandat) vérifié à l'écriture et à la lecture ; spécifications et calendrier lus « à une date » | `storage/db/records.py` |
| Files de messages | `PgQueue` : publication idempotente (clé de dédoublonnage), boîte d'envoi transactionnelle, `FOR UPDATE SKIP LOCKED`, bail avec jeton d'exclusion, reprise avec délai croissant, lettres mortes, `LISTEN/NOTIFY` ; droits par file imposés par la base | `storage/db/queues.py` |
| Données de marché | `MarketStore` : ticks, barres, spreads en Parquet partitionné (nature, provenance, compte, symbole, [unité], jour), décimaux exacts, `available_at` (une barre n'est visible qu'à sa clôture) et `ingested_at`, fusion quotidienne des jours clos, vues DuckDB dédoublonnées, lecture « à une date » avec provenances obligatoirement nommées | `storage/market.py` |
| Sauvegarde et restauration | `pg_dump` (conteneur ou système), empreinte et manifeste (têtes de toutes les chaînes), jamais d'écrasement ; restauration dans une base neuve, en une transaction, après vérification de l'empreinte ; vérification complète en lecture seule | `storage/db/backup.py` |
| Points de contrôle signés (ADR 0033) | Signature Ed25519 (`ckpt-*`) de la tête de chaque flux et de chaque registre comptable, dépôt hors du poste qui refuse tout recul, vérification au démarrage ou à la demande | `storage/checkpoints.py`, `storage/db/backup.py` |
| Import du 1.1 | Import identique (mêmes empreintes), enveloppes revérifiées avant toute écriture, reprise sans doublon, fichier ensuite marqué, en lecture seule et refusé par le code | `storage/db/streams.py`, `storage/chained_log.py` |
| CLI | `traderia db secrets-init`, `up`, `stop`, `status`, `migrate`, `backup`, `restore`, `verify`, `ckpt-keygen`, `checkpoint`, `import-chain` | `cli/db.py`, `docs/runbook/postgresql.md` |
| CI | Job `integration-pg` : PostgreSQL 16 (même image épinglée), outils clients 16, base absente = échec | `.github/workflows/ci.yml` |

Sources de vérité (ADR 0033), sans doublon : PostgreSQL pour les ordres, transactions, registre comptable, cycles,
contrôle, registres de documents, budget global, audit, expériences, files, spécifications des symboles, calendrier et
horloge du serveur ; Parquet pour les séries de marché (ticks, barres, spreads) ; le coffre pour les secrets. Les
vues DuckDB sont dérivées et reconstructibles ; les fichiers du 1.1 cessent d'être des sources de vérité à leur
import.

## 2. Migrations et schémas

- Révision unique `0001` (aucune migration publiée avant ce jalon). Elle est lancée par programme
  (`traderia db migrate`) ; chaque migration est dans sa propre transaction (`transaction_per_migration`).
- Tests : montée, montée répétée sans effet, descente sur base **peuplée**, remontée ; une migration qui échoue ne
  laisse rien (schéma `lab` absent, aucune révision). Les rôles de grappe sont conservés à la descente.
- Base de développement `traderia_dev` sur le conteneur `traderia-pg16` : migrée en `0001` ; la base, qui ne contenait
  que les 15 lignes de référence de `queue_acl`, a été redescendue puis remontée après les deux ajustements du
  schéma (politique de production des files, table `experiment_results`). Les sept rôles de service se connectent
  avec leur mot de passe du coffre ; vérifié : `tia_ui` refusé en écriture (`permission denied`), `tia_exec` limité
  aux contraintes.
- Contrats : aucun contrat modifié ; `scripts/export_schemas.py` ne change aucun des 72 schémas.

## 3. Tests unitaires et d'intégration (exécutés sur le poste Windows, 2026-12-06)

| Contrôle | Résultat |
| --- | --- |
| `uv run pytest -m "not demo"` (ordre aléatoire) | **564 réussis, 1 ignoré** (refus DPAPI hors Windows) |
| dont `pytest -m integration` (conteneur `traderia-pg16`) | **90 réussis**, deux passages, ordre fixe et aléatoire |
| Couverture (`--cov`) | 93 % au total ; `control/` : 100 % de 58 branches (porte) ; `storage/market.py` 97 %, `storage/db/queues.py` 94 %, `storage/db/records.py` 94 %, `storage/db/backup.py` 87 % |
| `ruff check`, `ruff format --check` | propres |
| `mypy` strict | aucune erreur (118 fichiers) |
| `lint-imports` | 7 contrats respectés |
| Schémas | 72, inchangés |
| Gitleaks | dossiers nouveaux et modifiés : aucune fuite (§6) |

Répartition des tests ajoutés : schéma et droits 22, flux chaînés 10, files 10, contrats 11, sauvegarde 7, import
5, Parquet 9, CLI 3, et les 37 tests des registres, du budget global et de l'audit du 1.1 rejoués sur PostgreSQL
(25 variantes PostgreSQL, en plus des variantes fichier). Les tests qui falsifient un fichier restent propres au
fichier ; leurs équivalents PostgreSQL falsifient la base avec le rôle d'administration, déclencheurs désactivés.

## 4. Tests de concurrence, de doublons et de reprise

| Situation | Preuve |
| --- | --- |
| 6 sessions × 10 ajouts sur un même flux | 60 enregistrements, séquence continue, chaque ajout a vu la tête exacte |
| 6 sessions enregistrent la même enveloppe signée | exactement 1 acceptée, 5 refusées (anti-rejeu) |
| 5 sessions écrivent des pertes concurrentes d'un mandat | la consommation ne baisse jamais dans l'ordre de la chaîne ; les écritures en recul sont refusées |
| 6 consommateurs, 120 messages | chaque message traité exactement une fois en l'absence de panne |
| Consommateur arrêté brutalement | message invisible pendant le bail, repris ensuite (`attempts = 2`) ; l'ancien détenteur ne peut plus acquitter (`LeaseLostError`) |
| Traitement long | bail prolongé ; un bail expiré ne se prolonge pas |
| Échec passager | nouvel essai après 2 s puis 4 s ; au-delà du maximum, lettres mortes, jamais redistribué |
| Bail expiré au dernier essai | lettres mortes avec motif |
| Redémarrage (toutes connexions fermées) | messages non traités conservés, dans l'ordre de publication |
| Doublon de publication | même corps = sans effet ; autre corps sous la même clé = refus |
| Interruption avant validation | intention et message annulés ensemble (boîte d'envoi transactionnelle) ; chaîne d'ordre écrite en tout ou rien |
| Mauvais rôle | l'exécution ne voit pas les intentions ; un producteur ne consomme pas ; producteur usurpé refusé |
| Import interrompu (coupure au 3ᵉ enregistrement) | relance : 2 déjà présents, 2 importés, têtes identiques |

Ces garanties sont celles d'une **livraison au moins une fois**. Elles ne disent rien de l'exécution d'un ordre chez
XM : la garantie « au plus une fois » reste celle de la passerelle (commentaire `order_comment(command_id)`, état
`UNKNOWN`, réconciliation, jamais de renvoi ; AC1-12 au jalon 1.7).

## 5. Sauvegarde et restauration : preuves

| Essai | Résultat |
| --- | --- |
| Sauvegarde puis restauration dans une base neuve | empreinte du contenu de chaque table identique à la source ; vérification complète sans problème ; têtes égales au manifeste |
| Sauvegarde au même instant | refusée (« jamais écrasée ») ; les sauvegardes précédentes restent |
| Sauvegarde altérée (un octet) | refusée avant toute action ; aucune base créée |
| Restauration interrompue (copie tronquée, empreinte recalculée) | `pg_restore` échoue ; la base cible ne contient aucun schéma (une seule transaction) ; nouvelle tentative sur la même base refusée |
| **Remise à zéro du budget de perte** par restauration d'une sauvegarde antérieure (10 USD consommés au lieu de 95) | la base restaurée est cohérente en elle-même (limite assumée) ; la vérification contre le point de contrôle signé et extérieur la refuse (« point de contrôle extérieur », flux plus court) |
| Registre comptable ramené en arrière | détecté par le point de contrôle du registre ; le dépôt extérieur refuse ensuite d'enregistrer l'état restauré (« recul ») |
| Contrat modifié dans la base | rapporté (« différent de son empreinte ») |
| Conservation de l'historique | aucune commande ne supprime une sauvegarde ; tables en ajout seul ; Parquet en ajout seul, fusion sans perte (lignes comptées) |

Ces essais tournent sur une base jetable isolée. Essai de la CLI `db backup` sur le poste : refusé car le dossier
choisi (sous le profil) est dans le dépôt git du profil (§10) ; le garde-fou a fonctionné. Les mêmes fonctions sont
prouvées par les tests ; l'essai réel de la CLI est à refaire après la neutralisation de ce dépôt, ou vers un dossier
hors du profil.

## 6. Contrôles de sécurité

- Aucun mot de passe dans le dépôt, la configuration, un argument de ligne de commande ou un journal : secrets
  `db.<rôle>` dans le coffre ; `hide_parameters=True` ; le mot de passe de connexion des rôles passe par un
  paramètre serveur local à la transaction ; `pg_dump` du conteneur par sa prise locale. En CI, base jetable sans
  mot de passe.
- Clé `ckpt-*` : privée dans le coffre, jamais affichée (test), jamais remplacée ; publique dans
  `config/keys/checkpoint/`. Domaine de signature distinct des documents du propriétaire.
- Dépôts de points de contrôle et dossiers de sauvegarde refusés dans un dépôt git ou s'ils recouvrent le stockage
  contrôlé.
- Faux secret injecté dans l'audit PostgreSQL : absent de la table (AC1-03).
- Injection SQL : identifiants de tables issus de listes fermées ; segments de chemin Parquet filtrés (`..`, `/`,
  `\`, `:` refusés).
- Gitleaks : `src/traderia/storage/db`, `src/traderia/cli`, `config/storage`, `tests/integration`, `tests/pg_support.py`
  sans fuite ; scan complet de l'historique par le job `secrets-scan` de la PR.
- Limites : le rôle d'administration (super-utilisateur) peut tout modifier ; seule la copie extérieure signée le
  détecte. Le mot de passe d'administration reste visible par `docker inspect` pour les administrateurs de Docker du
  poste (le conteneur n'écoute que sur 127.0.0.1).

## 7. S2

Non exécutée à ce jalon : elle attend le propriétaire, dans une console élevée, étape par étape (`ops/s2/s2.ps1`,
tableau « S2 complète » de `docs/runbook/experiences-s1-s3.md`). **S2 reste partiellement validée** (phases sous le
compte du propriétaire seulement) ; H-VAULT-01 et AC1-05 ne sont pas prouvés. Elle sera répétée sur le VPS cible. Le
jalon 1.2 n'en dépend pas : les mots de passe des rôles sont dans le coffre du compte du propriétaire ; les comptes
de service viendront au jalon 1.10.

## 8. Consommation des ressources (relevés du 2026-12-06)

| Élément | Relevé |
| --- | --- |
| Poste | 16 Go de mémoire (4,7 Go libres pendant la session), 8 processeurs logiques, 135 Go libres sur C: |
| Conteneur `traderia-pg16` | 105 Mo de mémoire utilisés sur 1 Go permis, ~0 % de processeur au repos ; volume 68 Mo |
| WSL2 et Docker Desktop | `vmmem` 0,84 Go, Docker 0,62 Go ; `.wslconfig` inchangé (projet BRVM : 10 Go, 6 processeurs) |
| Suite complète des tests | ~50 s ; intégration ~35 s (bases jetables créées puis supprimées) |

Estimation pour les chantiers parallèles sur ce poste : PostgreSQL partagé (≤ 1 Go), un worktree par chantier
(environnement Python d'environ 0,5 à 1 Go de disque chacun), terminal MT5 0,3 à 0,5 Go, serveur Vite 0,3 à 0,6 Go,
DuckDB borné à 2 Go par requête. Recommandation : au plus **deux** charges lourdes en même temps (par exemple
collecte MT5 et laboratoire, ou laboratoire et interface), les tests d'intégration pouvant tourner en parallèle sur le
même conteneur (une base jetable par session). L'application des paramètres WSL2 validés (6 Go, 4 processeurs, 2 Go
d'échange) libérerait de la mémoire pour Windows ; elle attend l'accord explicite d'arrêter WSL2.

## 9. Critères d'acceptation

| Critère | État | Preuve |
| --- | --- | --- |
| AC1-01 | Local vert ; CI de la PR à confirmer | §3, §11 |
| AC1-02 | Respecté | aucun contrat modifié, 72 schémas inchangés |
| AC1-03 | Respecté (base de données incluse) | test d'audit PostgreSQL, Gitleaks |
| AC1-06 | **Prouvé** | migrations montantes et descendantes ; matrice des droits vérifiée dans le catalogue pour chaque table et chaque rôle ; refus réels (exemple exigé : `tia_strategy` ne peut pas écrire de commande) |
| AC1-07 | Respecté sur PostgreSQL | modification, suppression, réordonnancement détectés ; suppression de la tête détectée par le point de contrôle |
| AC1-21 | Socle prêt | Parquet, provenance, partitions, fusion ; la collecte est au jalon 1.5 |
| AC1-22, AC1-23 | Socle prêt | tables `server_clock`, `calendar_events`, lecture à une date |
| AC1-27 | Partiel | sauvegarde et restauration testées ; quotidienne, chiffrée et hors du VPS au jalon 1.10 |

## 10. Anomalies et points ouverts

1. **Dépôt git du dossier de profil** (lié à Epicure) : toujours en place, en attente de votre confirmation du
   déplacement de `.git`. Effet nouveau : tous les dossiers du profil sont vus « dans un dépôt git », et les
   garde-fous refusent d'y placer des sauvegardes ou des points de contrôle.
2. **Écart à l'ADR 0033** (table des sources de vérité) : le registre fichier importé n'est pas renommé
   `*.imported` ; il reçoit un marqueur `.migrated.json`, passe en lecture seule et est refusé par le code. Raison :
   un renommage ferait repartir un service mal configuré d'un registre **vide** (perte de l'anti-rejeu) ; le marqueur
   le fait échouer. À confirmer par vous (sans changement de l'ADR, ou avec une note d'application).
3. Automatisation des points de contrôle (quotidiens, à chaque événement critique, vérifiés au démarrage) : les
   commandes existent ; la tâche planifiée et la vérification au démarrage des services viendront avec les services
   (jalons 1.9 et 1.10).
4. Interface : `tia_ui` ne voit pas les messages des files (sécurité au niveau des lignes) ; une vue d'agrégats
   viendra par une migration `0002` à présenter.
5. Les outils clients `pg_dump`/`pg_restore` de la CI (paquet Ubuntu 16) ne sont pas essayés localement : la CI de la
   PR les prouve.
6. S2 incomplète (§7) ; clé `owner-2026` : `traderia keys check` et sauvegarde hors ligne à faire par vous.
7. WSL2 : paramètres validés non appliqués (accord explicite d'arrêt attendu).
8. Échec intermittent du 1.1 : non reproduit pendant ce jalon (quatre passages complets, ordre aléatoire) ; capture
   des échecs toujours active. Aucun nouvel élément touchant l'intégrité, le budget de perte ou les signatures.
9. Hypothèses XM et S1, S3 : inchangées (MT5 non installé).

## 11. PR et CI

PR n°7 `lot1/jalon-1.2` → `main` (https://github.com/Phataf/ai-trader/pull/7), ouverte le 2026-12-06 ; la CI
était en cours à l'écriture de ce rapport : son résultat est lu sur la PR, jamais supposé. Contrôles attendus : `quality` Linux et Windows, `secrets-scan`, et le nouveau
`integration-pg`. Le nouveau job n'est pas encore exigé par l'ensemble de règles `main-protegee` : l'ajouter aux
contrôles requis est une décision du propriétaire (`docs/runbook/protection-branche-main.md`).

**Clôture (2026-12-06)** : PR n°7 fusionnée par le propriétaire (`cf98422`) ; les quatre contrôles requis étaient
verts sur `45f34ed`, et la CI de `main` est verte sur `cf98422` (`integration-pg` : 100 tests PostgreSQL exécutés,
aucun ignoré). Le jalon 1.2 est clos. Les prompts et le plan des chantiers de la section suivante sont remplacés par
`docs/chantiers/` et les versions définitives de `prompts/CHANTIER-*.md`.

## 12. Chantiers parallèles

### Interfaces stabilisées

| Interface | Module | Pour |
| --- | --- | --- |
| `ChainedStream` (fichier ou PostgreSQL) | `storage/chained_log.py`, `storage/db/streams.py` | registres, budget, audit |
| `ContractStore` : `put`, `get`, `ledger`, `symbol_spec_as_of`, `calendar_as_of` | `storage/db/records.py` | tous |
| `PgQueue`, `QueueListener`, files `control.intents`, `exec.commands`, `control.reports`, `ops.alerts`, `lab.jobs` | `storage/db/queues.py`, `storage/db/roles.py` | contrôle, exécution, agent, laboratoire, exploitation |
| `MarketStore` : `write`, `compact`, `connect`, `as_of` | `storage/market.py` | collecte, laboratoire, intelligence |
| Matrice des rôles et schéma `0001` | `storage/db/roles.py`, migration | tous |
| Sauvegarde, vérification, points de contrôle | `storage/db/backup.py`, `storage/checkpoints.py` | exploitation |
| Base de test jetable et fabrique de flux | `tests/pg_support.py` | tous les chantiers |

### Dépendances

```
contrats v1 ─► stockage 1.2 ─┬─► connecteur, collecte, passerelle (1.3 → 1.4 → 1.5 → 1.7) ─► porte 1
                             ├─► contrôle et cycles (1.6) ─────────────────────────────────┘
                             ├─► laboratoire (lot 2) ── données XM_DEMO (1.5) ─► porte 2
                             ├─► intelligence et AI Trader (lot 3) ── porte 1 ─► branchement démo
                             └─► interface (lot 4) ── API minimale (1.9) ─► branchement
```

### Indépendant du connecteur XM

Laboratoire sur données `SIMULATED` et `EXTERNAL_HISTORICAL` ; passerelle de modèles avec fournisseurs factices ;
sources et quarantaine ; intentions écrites en base de test ; interface sur données fictives marquées ; contrôle et
cycles (1.6) avec `FakeBroker` ; gardien MQL5 (code, sans terminal pour les tests unitaires).

### Exige le connecteur ou le terminal XM

Noms et caractéristiques réels des symboles, données `XM_DEMO`, horloge du serveur, calendrier par le gardien,
exécution et réconciliation, hypothèses XM, S1 et S3, recette, preuves des portes 1 et 2, branchement en démo de
l'intelligence et de l'interface.

### Prompts

- `prompts/CHANTIER-1-connecteur-mt5.md` — connecteur XM/MT5, collecte et passerelle (1.3, 1.4, 1.5, 1.7) ;
- `prompts/CHANTIER-2-research-lab.md` — AI Research Lab (lot 2) ;
- `prompts/CHANTIER-3-intelligence-ai-trader.md` — Market Intelligence Engine et AI Trader (lot 3) ;
- `prompts/CHANTIER-4-interface-supervision.md` — interface de supervision (lot 4).

Restent dans le lot 1, à ouvrir quand un chantier se libère : contrôle et cycles (1.6), gardien MQL5 (1.8),
notifications, API et exploitation (1.9, 1.10), selon `prompts/LOT-1.md` §6.

### Branches et worktrees

- Un worktree par chantier, à côté du dépôt : `..\tia-connecteur`, `..\tia-lab`, `..\tia-intelligence`,
  `..\tia-interface`, chacun sur sa branche depuis `main` (`lot1/chantier-connecteur`, `lot2/research-lab`,
  `lot3/intelligence`, `lot4/interface`).
- Chaque chantier ne modifie que ses paquets ; contrats, `storage/`, `control/` et migrations publiées sont hors
  périmètre (changement = ADR ou migration `0002` présentée au propriétaire). Une seule migration en cours à la fois,
  numérotée par le propriétaire pour éviter deux `0002`.
- Rebase sur `main` avant chaque PR ; PR courtes ; fusion par le propriétaire, CI verte (dont `integration-pg`).
- Un seul conteneur PostgreSQL partagé ; chaque session de tests utilise sa base jetable.
- Ordre conseillé sur ce poste : connecteur (chemin critique vers la porte 1) et laboratoire d'abord ; interface
  ensuite ; intelligence en parallèle si la mémoire le permet (§8).
