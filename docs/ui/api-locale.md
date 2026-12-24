# API de lecture locale et mode opérationnel de l'interface (jalon 4.2)

Première tranche réelle : **services, intégrité, protections et comptes de démo → vue d'ensemble**. L'API lit la
base sous le rôle `tia_ui`, en lecture seule, et n'écoute que sur `127.0.0.1`. Les autres vues de l'interface
affichent « Non disponible » en mode opérationnel jusqu'à leur tranche.

## Ce que l'API sert

Quatre routes `GET`, sous `/api/v1/` ; toute autre méthode reçoit 405, tout autre chemin 404.

| Route | Contenu | Source en base |
| --- | --- | --- |
| `environment` | type de la base (`OPERATIONAL` ou `SIMULATION`) et provenance attendue | `tia.environment` |
| `services` | état déclaré, battement, âge, version de chaque compte de service (sans le texte libre `detail`) | `tia.service_states` |
| `integrity` | chaînes d'audit recalculées, état de l'arrêt d'urgence, agrégats des files | quatre tables chaînées, `tia.kill_switch_states`, vue `tia.queue_summary` |
| `accounts` | référence, approche et type **déclarés** par le propriétaire, dernière photographie du compte, écart d'horloge du serveur | `config/demo/accounts.yaml` (local), `tia.account_snapshot_latest`, `tia.server_clock` |

Les schémas de réponse sont générés depuis les modèles Pydantic (`schemas/api/*.schema.json`, par
`uv run python scripts/export_schemas.py`). Les types TypeScript en sont tirés (`npm run api:gen`, contrôlés par
`npm run api:check` dans `npm run check`). Les deux contrôles de fraîcheur échouent si l'un est périmé.

L'API ne lit jamais `tia.deals` ni aucune table qui porte un numéro de compte ou un nom de serveur. Elle ne lit pas
le contenu des files : la vue `tia.queue_summary` (migration 0009, après la 0008) ne donne que des nombres et des
instants par file et par statut.

## États d'une donnée

Chaque bloc porte son état, sa source, sa provenance et l'instant de sa lecture.

| État | Sens | Affichage |
| --- | --- | --- |
| `AVAILABLE` | lue et fraîche | « À jour », neutre : le vert est réservé à un état démontré (service en marche, chaîne vérifiée) |
| `STALE` | lue, mais plus vieille que le seuil (120 s pour un battement, 300 s pour une photographie) | « Périmée » |
| `UNKNOWN` | lue mais non démontrable (instant dans le futur, montant illisible, chaîne trop longue ou document inattendu retenu) | « Inconnue » |
| `UNAVAILABLE` | lecture impossible (base injoignable, droit refusé, délai dépassé) | « Indisponible » |
| `NOT_DEPLOYED` | objet absent (vue non migrée, service jamais déclaré, fichier de comptes absent) | « Non déployée » |

**Arrêt d'urgence.** La table ne gagne une ligne qu'à un changement de niveau : « aucun arrêt » y reste la dernière
ligne même si le service de contrôle est mort depuis. Il n'est donc dit (`AVAILABLE`) que si le service `tia_control`
bat et se déclare en ordre (seuils de `config/ops/heartbeat.yaml`) ; sinon `UNKNOWN`, sans niveau. Un arrêt actif
reste montré dans tous les cas, `STALE` quand le service ne le confirme plus. `service_beat_at` porte le dernier
battement : « Confirmé à » pour un niveau lu, « Dernier signe du service » pour un arrêt ancien. La veille des
notifications (`traderia ops watch`) suit la même règle.

Une panne ne devient **jamais** `SIMULATED`, ni zéro, ni une valeur de maquette. Une file n'est complétée à zéro que
si la vue a bien été lue. Si l'API ne répond pas, chaque bloc affiche « API locale injoignable » et
l'environnement est « Inconnu ». Quand aucune des quatre lectures n'aboutit, les priorités montrent un bandeau unique
au lieu de quatre lignes, et chaque bloc garde son propre état. Un service sans état en base est « non déployé » et
nommé dans les priorités, sur une seule ligne.

Sur téléphone (767 px ou moins), les blocs Services, Intégrité, Files et Comptes se replient sur une ligne d'état. Ils
s'ouvrent seuls quand leurs données demandent l'attention. Protections et Environnement ne se replient jamais, ni une
lecture en échec.

## Lancer l'API (poste du propriétaire)

**En attente** : sur `traderia_dev`, l'API ne se lance pas avant la réduction des droits de `tia_ui`
(`proposition-droits-tia-ui.md`), son application par la coordination, la procédure ciblée du secret
(`procedure-secret-tia-ui.md`) et l'accord du propriétaire. Le secret existant est conservé ; il se remplace seulement
sur accord, avec `traderia db role-secret tia_ui --replace`, puis `traderia db role-open tia_ui` aligne la base.

Le mot de passe du rôle `tia_ui` (`db.tia-ui`) est dans le coffre. Il est **généré**, jamais
saisi à la main ni écrit dans un fichier ou une conversation : l'API
refuse de démarrer avec un secret de moins de 32 caractères ou de moins de 16 caractères distincts. La non-divulgation
ne dépend pas de ce seuil, car la valeur n'entre dans aucun message, aucune réponse ni aucune erreur ; le filtre des
journaux la masque en plus. La recette complète sur la vraie base est décrite dans `recette-locale-reelle.md`.

```powershell
uv run traderia api serve
```

- L'API écoute sur `127.0.0.1:8765`. Seules `127.0.0.1` (ou une autre adresse de `127.0.0.0/8`) et `::1` sont
  acceptées : `0.0.0.0`, `::`, une adresse du réseau et tout nom d'hôte, `localhost` compris, sont refusés **sans
  exception**. Aucune option n'ouvre l'API au réseau avant l'authentification du jalon 4.7 (décision de la
  coordination du 2026-12-08).
- Le port `8766` est refusé : il est réservé à l'API de simulation (ci-dessous).
- Elle vérifie le type de la base (`check_startup`) et refuse de démarrer si la provenance ne correspond pas :
  `XM_DEMO` par défaut ; avec `--simulation`, elle lit une base `SIMULATION`.
- Elle vérifie aussi `current_user = tia_ui`, et refuse de démarrer sinon.
- Chaque lecture se fait dans une transaction `READ ONLY` avec `statement_timeout` de 3 s.
- Aucun journal d'accès, aucun en-tête `Server`. Les erreurs ne renvoient qu'un code fixe, et le journal ne garde
  que la section, la classe d'erreur et le SQLSTATE. Le mot de passe est ajouté au filtre de rédaction.
- Aucun CORS. `Host` doit être la boucle locale. Une `Origin` étrangère ou `Sec-Fetch-Site: cross-site` reçoit 403.
- Toute réponse porte `no-store`, `nosniff`, `no-referrer`, une CSP `default-src 'none'` et `X-Frame-Options: DENY`.

## Lancer l'interface en mode opérationnel

Le mode se fixe au build : `--mode operational` définit `VITE_DATA_MODE` dans `ui/vite.config.ts`. Les deux modes ne se mélangent
jamais : un build opérationnel ne contient aucune fixture, et un build maquette n'appelle jamais l'API.

Développement, avec l'API ci-dessus lancée :

```powershell
npm run dev -- --mode operational
```

Build et prévisualisation :

```powershell
npm run build:operational
```

```powershell
npx vite preview --outDir dist-operational
```

Vite relaie `/api` vers `127.0.0.1:8765` en gardant l'en-tête `Host`, que l'API contrôle. Le navigateur ne voit
qu'une seule origine. Le service worker ne met jamais `/api/` en cache, et TanStack Query ne garde les réponses
qu'en mémoire : fermer l'onglet efface tout.

## API de simulation (port 8766)

Seconde API de lecture, séparée de celle du propriétaire, qui lit **DEV-SIM et rien d'autre**. Elle ne demande aucun
mot de passe, n'ouvre pas le coffre et ne lit aucun fichier du propriétaire (comptes déclarés, rapports
d'observation).

```powershell
uv run --no-sync traderia api serve-sim
```

- Elle écoute sur `127.0.0.1:8766` (ou `::1`) ; ni le port ni le rôle ne se choisissent.
- La cible est écrite dans `config/ops/api-sim.yaml` et figée dans le code : `127.0.0.1:5436`, base `traderia_sim`,
  `sslmode` `disable`, rôle `tia_ui`, type `SIMULATION`, révision du schéma égale à la tête du code. Les droits de
  `tia_ui` sont ceux de l'API du propriétaire, plus la seule lecture de `public.alembic_version` posée sur DEV-SIM.
  Le moindre écart, ou une lecture impossible, est un refus nommé : rien n'écoute.
- **Jamais en même temps que la boucle d'observation sur le compte A.** La boucle s'arrête et son lanceur refuse tant
  que ce processus tourne, avec ou sans la levée de la règle D11.
- **Intentions perdues** (échues sans issue prouvée). L'écran « Incidents » les compte avec les refus non enregistrés.
  Sans la table des issues d'entrée, leur comptage est dit indisponible. Aucune perte affichée veut dire « aucune perte
  inscrite » : une intention échue pendant que le service est arrêté n'est inscrite qu'à son démarrage suivant.
- **Positions perdues avec la session.** Le courtier simulé disparaît avec le programme. Une position sans fermeture
  écrite d'une session qui a une fin est « perdue avec la session ». Sans fin écrite, elle n'est « ouverte » que si le
  service de contrôle bat en ordre et que sa session est la dernière commencée ; sinon « état non confirmé ». Le nombre
  donné est un minimum, daté du dernier relevé. Une commande sans issue, une exécution sans transaction ou un relevé qui
  ne concorde pas sont dits : « Aucune position lue » n'apparaît alors pas, et la part des limites est inconnue.
  La fin constatée après coup n'est pas un relevé : sa date n'est pas montrée comme celle du dernier relevé.
- **Limite.** Après un arrêt brutal du service, « ouverte » reste affichée jusqu'à ce que son dernier battement soit
  trop ancien.

L'interface la lit quand `TRADERIA_UI_API_PORT` vaut `8766` (absente ou `8765` : l'API du propriétaire ; toute autre
valeur empêche le démarrage) :

```powershell
$env:TRADERIA_UI_API_PORT = "8766"; npx vite --mode operational
```

La variable reste dans la fenêtre PowerShell : `Remove-Item Env:TRADERIA_UI_API_PORT` avant de relire l'API du
propriétaire. L'en-tête de l'interface nomme en permanence l'API lue, et un bandeau signale une base d'un type
inattendu pour elle. Un build opérationnel porte le nom de son API (`api-target.txt`) : la prévisualisation refuse de
le servir par le relais de l'autre.

## Contrôles

- Python : `tests/unit/test_api_read.py`, `test_api_app.py`, `test_api_serve.py` et `test_export_schemas.py`. Ils couvrent les refus d'accès,
  la non-divulgation (erreurs et journaux compris), CORS et origines, la boucle locale, la fraîcheur des schémas, et
  l'échantillon de l'API factice validé contre les modèles.
- Intégration (créneau PostgreSQL de la coordination) : `tests/integration/test_pg_queue_summary.py`.
- Interface : `src/api/client.test.ts` et `src/app/operational.test.tsx`.
- Navigateur : `npm run check:browser:operational`. Le contrôle se fait d'abord sans API, puis avec une API
  factice sur `127.0.0.1:8765`, qui sert `ui/scripts/api-sample.json` (réponses SIMULATED, instants décalés
  ensemble). Il vérifie axe dans les deux thèmes à 1440 et 375 px, le débordement, les priorités en tête, l'absence
  de commande, le clavier, et l'affichage « non disponible » des autres vues. Le port 8765 doit être libre.
