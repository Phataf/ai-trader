# PostgreSQL 16 du projet : démarrage, arrêt, sauvegarde, restauration, vérification

Jalon 1.2. Conteneur Docker `traderia-pg16`, port `127.0.0.1:5434`, volume `traderia-dev_traderia-pg16-data`, image
`postgres:16.15` épinglée par empreinte, 1 Go de mémoire et 2 processeurs au plus (`ops/dev/docker-compose.yml`).
Le service PostgreSQL 18 du poste (port 5432) et les conteneurs des autres projets ne sont ni utilisés ni modifiés.

Toutes les commandes se lancent depuis la racine du dépôt, dans une console **non élevée** du propriétaire. Aucun mot
de passe n'est saisi, affiché ou écrit : chacun est dans le coffre du compte (secrets `db.<rôle>`).

## 1. Première installation (faite le 2026-12-06)

```powershell
uv run traderia db role-secret traderia
```

```powershell
uv run traderia db up
```

```powershell
uv run traderia db migrate
```

- `role-secret traderia` crée le mot de passe aléatoire d'administration (`db.traderia`) ; s'il existe, il est conservé.
- `up` refuse de démarrer si le port 5434 est tenu par autre chose que le conteneur du projet, puis attend l'état
  `healthy`. Le mot de passe d'administration passe seulement par l'environnement du processus `docker compose`.
- `migrate` applique les migrations et **n'ouvre aucune connexion** : un rôle de service se connecte seulement après la
  procédure ci-dessous.

### Connexion d'un rôle de service : un seul à la fois

Décision du propriétaire du 2026-12-12 : `secrets-init` n'existe plus, et `migrate` n'ouvre plus les rôles. Sur
`traderia_dev`, ces commandes demandent l'accord du propriétaire, rôle par rôle. Exemple pour `tia_ui` :

```powershell
uv run traderia db role-secret tia_ui
```

```powershell
uv run traderia db role-open tia_ui
```

```powershell
uv run traderia db role-close tia_ui
```

- `role-secret` crée le secret du rôle dans le coffre et ne touche pas à la base. Un secret existant est conservé ;
  `--replace` le remplace après confirmation, et la base garde l'ancien jusqu'au prochain `role-open`.
- `role-open` ouvre la connexion de ce rôle avec le secret du coffre, puis liste les rôles ouverts et fermés. Elle refuse
  un secret faible et tout rôle absent de `login_roles` (`config/storage/database.yaml`) : `tia_models` et `tia_sources`
  restent donc sans connexion, même si un secret existe. En ajouter un à la liste demande l'accord du propriétaire.
- `role-close` retire la connexion et le mot de passe, puis termine les sessions du rôle. Le secret reste au coffre.
- Les rôles appartiennent à la grappe : ouvrir un rôle vaut pour toutes ses bases, dont les bases restaurées.
- Le mot de passe en clair n'est jamais envoyé au serveur, seulement son vérificateur SCRAM-SHA-256. PostgreSQL recopie
  dans son journal une commande `ALTER ROLE` refusée : l'ancienne méthode pouvait y écrire le mot de passe.

### Type d'environnement (migration `0003`, ADR 0034 § 3)

La migration `0003` inscrit **une fois pour toutes** le type de la base : `OPERATIONAL` (base des services, lignes XM
seulement dans les tables gardées) ou `SIMULATION` (tests, rejeux, essais ; lignes `SIMULATED` seulement). Le type ne
se modifie jamais, même par le propriétaire des objets ; une erreur de type impose une base neuve. Sans type fourni,
la migration échoue sans rien laisser.

```powershell
uv run traderia db migrate --environment-kind OPERATIONAL
```

- Tables gardées : `roles.ENVIRONMENT_GUARDED` (intentions de trading, comptes rendus, transactions, trades, registre
  comptable, photographies de compte, caractéristiques des symboles, clôtures de cycle, mandats en ombre, campagnes et
  résultats d'expériences). La provenance est lue dans la colonne `data_origin`, sinon dans le contenu du contrat ;
  illisible = refus. `EXTERNAL_HISTORICAL` n'entre dans aucun des deux types.
- Hors de la garde : les coûts (`tia.costs` : une dépense est réelle même sur des entrées simulées), le schéma `lab`
  (ADR 0035) et les tables dont le contrat ne porte aucune provenance ; pour ces dernières, la barrière est le refus de
  démarrer d'un service dont le port ne correspond pas au type de la base
  (`traderia.storage.db.environment.check_startup`). Une base sans type refuse tout service.
- Les bases jetables des tests sont `SIMULATION` ; une base `OPERATIONAL` jetable sert seulement aux tests qui
  éprouvent le stockage de lignes XM.

## 2. Démarrage, arrêt, état

```powershell
uv run traderia db up
```

```powershell
uv run traderia db status
```

```powershell
uv run traderia db stop
```

`stop` arrête le conteneur ; le volume et les données restent. Aucune commande du projet n'efface le volume
(`docker compose down -v` n'est jamais lancé sans accord du propriétaire). Après un `wsl --shutdown` ou un
redémarrage de Docker Desktop, relancer `db up` (le conteneur ne redémarre pas seul : `restart: "no"`).

## 3. Rôles et droits (moindre privilège, AC1-06)

| Rôle | Écrit | Lit |
| --- | --- | --- |
| `tia_owner` (sans connexion) | propriétaire des objets ; même lui ne peut ni modifier ni vider une table en ajout seul | — |
| `tia_strategy`, `tia_agent` | intentions | tout `tia` ; schéma `lab` pour `tia_agent` |
| `tia_control` | décisions, commandes, registre comptable, cycles, registres de documents, budget global, expériences | tout `tia` |
| `tia_exec` | comptes rendus, transactions, positions, comptes, spécifications, horloge, calendrier, marge | tout `tia` |
| `tia_lab` | schéma `lab` | données utiles à la recherche, jamais intentions, décisions, commandes, registre comptable ni registres de documents |
| `tia_ops` | alertes, coûts, rapports, points de contrôle | tout `tia`, schéma `lab` |
| `tia_ui` | rien | tout `tia`, schéma `lab` |
| `tia_models` (migration 0008) | journal des appels de modèles et coûts ; bail, réservations et régularisations par ses fonctions seulement | tables des budgets d'IA |

Matrice de référence : `src/traderia/storage/db/roles.py`, appliquée par la migration et vérifiée par
`tests/integration/test_pg_schema.py`. `tia_models` reste hors de `SERVICE_ROLES` (lue par les migrations 0001 et
0003) : il est créé par sa propre migration et listé dans `ALL_SERVICE_ROLES`, que lisent `traderia db` et la pose
des mots de passe. Ses droits sont vérifiés par `tests/integration/test_model_budgets.py`. Les plafonds d'IA sont
écrits par `tia_ops` (`record_model_budget_caps`), en ajout seul, avec l'empreinte de la politique et de
l'autorisation ; une clé sans plafond est refusée. Les tables en ajout seul refusent `UPDATE`, `DELETE` et `TRUNCATE` à tous (droits
et déclencheurs) ; les files et l'état des services sont limités colonne par colonne et ligne par ligne. Second
verrou du réel : les tables d'ordres et de comptes n'acceptent que `mode = 'DEMO'` et aucune provenance `XM_REAL`.

Sous `tia_exec`, la base coupe une transaction restée inactive plus de 5 secondes : un programme figé ne garde donc pas
ses verrous. Une base lente n'est pas concernée, car la durée d'une demande ne compte pas. **Ce n'est pas un réglage de
la base** : chaque programme pose cette limite sur sa propre connexion. Un programme neuf sous ce rôle doit la demander,
sinon il n'en a aucune.

### Ouverture du rôle d'écriture du registre des dépenses d'IA (`tia_spend_admin`, E5d)

Ce rôle reste sans connexion. Le propriétaire l'ouvre le temps d'une inscription, et seulement ainsi :

1. ouverture par les instructions de `writer_open_statements(échéance, now=…)` de la migration du registre, exécutées
   par l'administrateur de la base. Elles ferment d'abord tout (connexion, mot de passe, échéance, et fin de toute
   session du rôle), puis ouvrent la connexion jusqu'à une échéance finie et future ;
2. le mot de passe est posé par le propriétaire lui-même, jamais par un script ni dans un fichier ;
3. inscription par les fonctions du registre, sous ce rôle (commande d'inscription quand elle sera livrée) ;
4. fermeture par les instructions de `writer_close_statements()`, à la fin de chaque ouverture et au redémarrage après
   un arrêt brutal.

N'ouvrez jamais ce rôle par un `ALTER ROLE … LOGIN` manuel : une session d'une ouverture précédente, restée connectée,
pourrait alors écrire de nouveau. C'est un risque résiduel nommé (`docs/intelligence/passerelle-modeles.md`, E5d).
Aucune ouverture sur une base persistante sans autorisation du propriétaire.

## 4. Sauvegarde

Le dossier de sauvegarde doit être **hors de tout dépôt git** (refus sinon) et, de préférence, sur un autre support.

```powershell
uv run traderia db backup --out D:\TraderIA-Sauvegardes\pg
```

- `pg_dump` du conteneur (format personnalisé), fichier `traderia_dev-<horodatage>.dump`, empreinte SHA-256 et
  manifeste `…manifest.json` (révision du schéma, tête de chaque chaîne et de chaque registre comptable).
- Une sauvegarde existante n'est jamais écrasée ni supprimée ; la rétention est une décision du propriétaire.
- Une copie interrompue reste en `.partial` et n'est jamais présentée comme une sauvegarde.

Le dépôt git qui couvrait tout le dossier de profil est neutralisé depuis le 2026-12-06
(`docs/runbook/cle-proprietaire.md` §6) : les dossiers du profil sont de nouveau acceptés, sauf ceux qui sont
eux-mêmes dans un dépôt (comme `ai-trader`).

Données de marché Parquet : fichiers en ajout seul, jamais réécrits sauf par la fusion quotidienne (qui conserve le
nom des fichiers fusionnés dans les métadonnées). Les copier tels quels avec le dossier de sauvegarde, par exemple :

```powershell
robocopy D:\TraderIA-Data\market D:\TraderIA-Sauvegardes\market /E /XO /R:1 /W:1
```

## 5. Points de contrôle signés (ADR 0033)

Seul moyen de détecter la restauration d'une sauvegarde **antérieure** (par exemple un budget de perte consommé
remis à zéro). Une fois, créer la clé de signature (privée dans le coffre, publique dans `config/keys/checkpoint/`) :

```powershell
uv run traderia db ckpt-keygen --key-id ckpt-2026-12
```

Puis, chaque jour et après chaque événement critique (au jalon 1.10, par une tâche planifiée), déposer les points de
contrôle sur au moins un support distinct du poste (clé USB, autre disque, partage de sauvegarde) :

```powershell
uv run traderia db checkpoint --key-id ckpt-2026-12 --sink D:\TraderIA-Points --offsite-sink E:\TraderIA-Points
```

Un dépôt refuse un point de contrôle en recul : si la base a été ramenée à un état antérieur, la commande échoue.
Une signature valide ne prouve pas la fraîcheur : au moins un dépôt **indépendant** (`--offsite-sink`) récent est
exigé par la vérification. Conservation, clé, fréquence, détection d'un point de contrôle ancien ou absent,
rotation et reprise après incident : `docs/runbook/points-de-controle.md`.

## 6. Vérification

```powershell
uv run traderia db verify --sink D:\TraderIA-Points --offsite-sink E:\TraderIA-Points
```

Vérifie, en lecture seule : l'empreinte de chaque contrat, chaque chaîne (registres, budget global, audit, journal des
points de contrôle), chaque registre comptable, chaque preuve de migration, la concordance avec les points de contrôle
des dépôts (y compris les flux connus d'un dépôt mais absents de la base) et la fraîcheur du dépôt indépendant
(`config/storage/checkpoints.yaml`). Code de sortie 2 au moindre problème (échec fermé) : nouvelles prises de risque
interdites, prévenir le propriétaire.

## 7. Restauration

Toujours dans une base **neuve**, jamais par-dessus la base en service ; l'empreinte est vérifiée avant tout ; une
restauration interrompue ne laisse aucune donnée partielle (une seule transaction).

```powershell
uv run traderia db restore D:\TraderIA-Sauvegardes\pg\traderia_dev-20261207T180000Z.manifest.json --into traderia_restore_20261207
```

Les rôles du projet doivent exister sur le serveur avant la restauration. Les réglages attachés à la base (délais des
rôles, lecture seule par défaut de l'écran) sont lus dans la copie et posés avant les données. Si l'un n'est pas
compris, aucune base n'est créée. Si le serveur en refuse un, la base neuve reste vide : relancer avec un autre nom,
elle ne se réutilise pas. `db verify` ne contrôle pas ces réglages. Une base restaurée avant ce correctif ne les a pas :
la restaurer de nouveau.

```powershell
uv run traderia db verify --database traderia_restore_20261207 --manifest D:\TraderIA-Sauvegardes\pg\traderia_dev-20261207T180000Z.manifest.json --sink D:\TraderIA-Points --offsite-sink E:\TraderIA-Points
```

Si la vérification signale un point de contrôle extérieur plus récent que la base restaurée, la sauvegarde est
antérieure à l'état connu : ne pas basculer, chercher une sauvegarde plus récente. La bascule (renommer les bases,
changer `database` dans `config/storage/database.yaml`) est un geste du propriétaire, services arrêtés. Une base de
restauration abandonnée se supprime seulement sur décision du propriétaire.

## 8. Import des registres fichiers du jalon 1.1

Une seule fois par registre, services arrêtés, clé `ckpt-` créée et dépôts branchés. L'import est **identique**
(mêmes empreintes), revérifie chaque enveloppe signée avant toute écriture, peut être relancé après une interruption,
puis : enregistrement final de migration dans le fichier, preuve dans `tia.chain_migrations`, points de contrôle
signés `migration:…` et `pg:…`, marqueur `…migrated.json`, lecture seule. Le fichier n'est plus jamais une source de
vérité ; un ancien registre restauré à sa place est refusé et jamais réimporté (ADR 0033, §4).

```powershell
uv run traderia db import-chain --file D:\TraderIA-Data\registry\mandates.jsonl --category mandates --key-id ckpt-2026-12 --sink D:\TraderIA-Points --offsite-sink E:\TraderIA-Points
```

Catégories : `mandates`, `global-budgets`, `loss-budget`, `audit`.

## 9. Tests d'intégration

`uv run pytest -m integration` crée une base jetable `traderia_test_<aléa>` dans le conteneur, y applique les
migrations, puis la supprime : plusieurs worktrees peuvent lancer leurs tests en même temps sur le même conteneur. Sans
conteneur ou sans secret, ces tests sont ignorés localement ; en CI (job `integration-pg`), une base absente est un
échec.
