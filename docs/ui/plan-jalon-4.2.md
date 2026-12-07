# Plan du jalon 4.2 — API de lecture (proposition, à valider)

Roadmap : « API de lecture FastAPI liée à 127.0.0.1, sous le rôle `tia_ui` (lecture seule prouvée), contrats de
réponse typés, client TypeScript généré, tests sans réseau ». Dépend du jalon 1.2, fusionné (PR n°7). Aucun code
n'est écrit avant la validation de ce plan par le propriétaire.

## Ce que le 4.2 livre

1. **Application FastAPI** (`src/traderia/api/app.py`, `routers.py`, `read/`, `schemas/`), uniquement des routes
   `GET` sous `/api/v1/`. Un test énumère toutes les routes et échoue s'il en trouve une autre méthode. Le routeur
   d'exploitation `ops` (jalon 1.9, chantier 1) reste hors de ce jalon.
2. **Lecture seule prouvée deux fois** : connexion sous `tia_ui` (droits `SELECT` seulement, migrations 0001 à
   0003) et transactions `READ ONLY` imposées par la session. Les tests d'intégration vérifient qu'un `INSERT`, un
   `UPDATE` ou un `DELETE` tenté par l'API est refusé par PostgreSQL.
3. **Contrats de réponse typés** (Pydantic v2, immuables, champs inconnus refusés). Chaque réponse est enveloppée
   avec `data_origin`, l'instant de mesure, l'environnement de la base (`tia.environment`, ADR 0034 §3) et la
   fraîcheur. Les montants voyagent en chaînes décimales.
4. **Client TypeScript généré** depuis l'OpenAPI de l'application, avec l'outil déjà présent
   (`json-schema-to-typescript`, aucune nouvelle dépendance). Un contrôle `api:check`, analogue à `contracts:check`,
   échoue si le client n'est plus à jour. L'interface reçoit une `HttpDataSource` qui implémente le port existant
   `DataSource` ; la source fictive reste celle par défaut tant qu'aucune donnée XM n'existe.
5. **Tests sans réseau** : client ASGI en mémoire (httpx, déjà épinglé) sur des dépôts de lecture factices pour les
   unitaires ; base jetable PostgreSQL 16 sous `tia_ui` pour les tests d'intégration, comme le job `integration-pg`.

## Lecture des états demandée par le propriétaire (2026-12-07)

Les vues doivent distinguer l'état de **chaque terminal MT5**, de **chaque compte** et des **services associés**.
Le 4.2 expose donc, par compte de démonstration A, B et C :

- le compte, par son alias (`account_ref`, par exemple `xm-demo-a`), son type déclaré (Ultra Low Standard ou
  Standard), son mode de marge (Hedging) et sa devise ;
- le dernier instantané (`account_snapshots`) : solde, équité, marge, instant serveur et fraîcheur ;
- l'état du terminal et du connecteur (`service_states` : en marche, dégradé, arrêté, battement) ;
- l'horloge serveur (`server_clock`).

Le numéro de compte (`login`) et le nom du serveur ne sortent **jamais** de l'API. Le contrat de réponse ne contient
pas ces champs, et un test vérifie qu'aucune réponse ne les contient. Tant que la collecte (1.5 à 1.7) n'a rien écrit,
ces vues affichent un état vide explicite (« aucune mesure XM »), jamais une valeur inventée.

## Premières routes

| Route | Source | Remarque |
| --- | --- | --- |
| `/api/v1/environment` | `tia.environment` | type de base, origine attendue des données |
| `/api/v1/accounts` | `account_snapshots`, `service_states`, `server_clock` | un état par compte et par terminal, sans `login` |
| `/api/v1/services` | `service_states` | état, battement, version |
| `/api/v1/alerts` | `alerts` | pagination par clé |
| `/api/v1/kill-switch` | `kill_switch_states` | état seulement ; aucune commande |
| `/api/v1/audit` | `audit_events`, `checkpoint_log` | pagination par clé ; état de vérification du chaînage |
| `/api/v1/lab/*` | schéma `lab` | expériences, stratégies, connaissances |
| `/api/v1/costs` | `costs` | neuf postes |
| `/api/v1/positions`, `/deals`, `/ledger` | tables du registre | vides avant les jalons 1.5 à 1.7 |

Les vues sans source en base (décisions détaillées, conversation, intelligence) restent sur les fixtures marquées
jusqu'aux jalons des lots 2 et 3.

## Sécurité

- Écoute sur `127.0.0.1` seulement : la configuration refuse tout autre hôte. Pas d'authentification avant le 4.7
  (passkeys) ; l'API n'est donc jamais joignable hors du poste.
- En-têtes : `Cache-Control: no-store` sur toute réponse `/api/`, `X-Content-Type-Options: nosniff`,
  `Referrer-Policy: no-referrer`, `Content-Security-Policy: frame-ancestors 'none'`. Pas de CORS : en
  développement, Vite relaie `/api` vers l'API.
- Le mot de passe de `tia_ui` vient du coffre-fort par le port `SecretStore`, comme pour les autres services. Il ne
  figure dans aucune réponse, aucun journal et aucun test.
- `import-linter` : l'API n'importe ni `traderia.mt5` ni `traderia.collect` (contrats existants). Je propose d'y
  ajouter `traderia.control` et `traderia.agent` (fichier transversal, par la coordination).
- Le contenu des files (`queue_messages`) n'est pas exposé, seulement des agrégats (nombre par file et par statut).

## Réponses de la coordination (2026-12-07), soumises au propriétaire avec ce plan

1. **Vue d'agrégats des files pour `tia_ui`** : migration acceptée sur le principe.
   - Aucun numéro n'est plus réservé : développée contre la tête de `main` avec un numéro provisoire, fixé par
     l'ordre d'arrivée.
   - Le schéma est soumis à la coordination **avant** d'être écrit : la vue, ses colonnes (file, statut, nombre,
     instant le plus ancien), un `GRANT SELECT` à `tia_ui` seulement, aucun contenu de ligne.
   - Conditions : une seule tête de migration, et `integration-pg` vert sur des bases filles SIMULATION et
     OPERATIONAL.
2. **`traderia api serve`** : autorisé dans `src/traderia/cli/` pour cette seule sous-commande, dans la PR du 4.2,
   le reste de `cli/` restant intact. Conditions, chacune avec un test de refus :
   - `127.0.0.1` par défaut, une autre adresse seulement par une option explicite ;
   - rôle `tia_ui` en lecture seule ;
   - aucun chemin vers le mode réel, aucune route d'écriture ;
   - `check_startup` appelé avec la bonne origine ;
   - aucun secret dans les arguments ni dans les journaux.

   Port proposé : 8765.
3. **Schémas de réponse** : dans `schemas/api/`, générés depuis les modèles Pydantic typés de `traderia.api` par une
   extension de `scripts/export_schemas.py`, jamais écrits à la main. L'extension est revue par la coordination dans
   la PR, et le contrôle de fraîcheur des exports la couvre. Ce ne sont pas des contrats du noyau et ils ne sont pas
   figés : toute évolution apparaît dans le diff généré. Le client TypeScript est généré depuis ces schémas.
4. **Type de compte** : l'API n'expose que `account_ref` et `account_type`, ce dernier lu dans le fichier local
   `config/demo/accounts.yaml` (ignoré par git).
   - Il est affiché « déclaré par le propriétaire » tant que la lecture en lecture seule du chantier 1 ne l'a pas
     confirmé.
   - Une fois le fait XM consigné, l'interface montre la valeur vérifiée et signale tout écart.
   - `login` et `server` ne sortent jamais de l'API, et un test le prouve.

Aucun code du 4.2 n'est écrit avant la validation de ce plan par le propriétaire.

## Critères de fin du 4.2

`pytest -m "not demo"`, ruff, mypy strict et lint-imports verts ; `npm run check` et `npm run check:browser` verts ;
test « GET seulement » ; tests d'intégration de lecture seule sous `tia_ui` ; test « aucun `login` ni secret dans
une réponse » ; client TypeScript à jour ; documentation `docs/ui/` et runbook de lancement local.
