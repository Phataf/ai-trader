# Recette locale réelle du jalon 4.2 : API et vue d'ensemble sur le vrai PostgreSQL

Cette recette vérifie la première tranche réelle avec la base `traderia_dev`, sans API factice et sans fixture.
Le propriétaire l'exécute sur son poste, dans une console **non élevée**, depuis la racine du dépôt.

Les captures déjà produites utilisaient une API factice ou absente : elles ne prouvent rien sur la vraie base.
Seule cette recette le fait.

> **Recette suspendue (décision du propriétaire, 2026-12-12).** Ne lancez aucune commande de cette page avant que les
> quatre prérequis du § 0 soient remplis. En particulier, **ne lancez ni `traderia db secrets-init`, ni
> `traderia db migrate` depuis un ancien code** : ensemble, ils ouvrent la connexion de tous les rôles.

## 0. Prérequis : quatre points d'arrêt

1. **Les droits de `tia_ui` sont réduits** aux dix objets lus (`proposition-droits-tia-ui.md`) : DDL revue, PR fusionnée
   par le propriétaire, migration appliquée à `traderia_dev` par la coordination seule, avec sauvegarde et contrôles.
2. **Le secret `db.tia-ui` est dans le coffre, généré par le propriétaire avec
   `traderia db role-secret tia_ui`** (§ 1), puis `tia_ui` seul est ouvert (`procedure-secret-tia-ui.md`). Le secret ne
   figure dans aucun fichier, aucune commande, aucun journal ni aucune conversation.
3. **La coordination confirme** que seul `tia_ui` a été ouvert, que `tia_models` reste fermé, et joint le relevé des
   droits effectifs de `tia_ui` sur `traderia_dev`.
4. **Le propriétaire autorise** explicitement la recette.

Personne n'accède à la base persistante en dehors de cette procédure : pas de `psql`, pas de requête manuelle, pas
de test d'intégration (les tests utilisent des bases jetables, sous créneau de la coordination).

`traderia_dev` est de type `OPERATIONAL` (provenance attendue `XM_DEMO`) : l'API se lance donc **sans**
`--simulation`. Le mode réel reste inaccessible.

## 1. Le secret du rôle `tia_ui`

Vérifiez sa présence ; la commande dit seulement s'il existe, jamais sa valeur.

```powershell
uv run traderia vault check db.tia-ui
```

S'il est absent ou refusé (`trop faible`), **arrêtez-vous** et reprenez `procedure-secret-tia-ui.md` : le propriétaire le
génère avec `traderia db role-secret tia_ui` (`--replace` s'il existe), jamais par une saisie à la main ni par
`traderia vault set db.tia-ui`. Un secret nouveau ne prend effet qu'après `traderia db role-open tia_ui`, lancé par la
coordination avec l'accord du propriétaire.

L'API refuse de démarrer avec un secret de moins de 32 caractères ou de moins de 16 caractères distincts. Le secret
présent aujourd'hui a été contrôlé par son nom seulement : on ignore s'il a été généré, il est donc à remplacer.

**Non-divulgation.** Elle ne dépend ni de la longueur du secret ni du filtre des journaux :

- la valeur n'entre dans aucun message, aucune réponse, aucune erreur ;
- une erreur de connexion n'affiche que sa classe (`base injoignable (OperationalError)`) ;
- une erreur de lecture ne garde que sa classe et son SQLSTATE ;
- le filtre des journaux masque en plus la valeur, s'il la rencontre.

Des tests le vérifient : une erreur de pilote qui cite l'URL complète, secret compris, ne laisse rien passer, même
quand le filtre ignore la valeur (`tests/unit/test_api_serve.py`, `test_api_read.py`).

## 2. Lancer l'API

```powershell
uv run traderia api serve
```

Au démarrage, l'API vérifie dans l'ordre :

- l'adresse d'écoute : boucle locale seulement ;
- le secret : présent, et généré (long et varié) ;
- le type de la base : `OPERATIONAL` attendu ;
- le rôle connecté : `current_user = tia_ui`.

Chaque refus affiche un message, sort en code 1 et n'ouvre aucun port :

| Message | Cause | Que faire |
| --- | --- | --- |
| `secret « db.tia-ui » absent du coffre` | procédure ciblée non faite | S'arrêter ; reprendre au § 0 |
| `secret de tia_ui trop faible` | secret de moins de 32 caractères ou peu varié : saisi à la main | S'arrêter ; remplacement par la procédure ciblée |
| refus du type de la base | `traderia_dev` n'est pas `OPERATIONAL`, ou l'API a été lancée avec `--simulation` | Relancer sans l'option ; ne pas forcer |
| rôle inattendu | la connexion ne s'est pas faite sous `tia_ui` | Arrêter et prévenir la coordination |
| erreur de connexion (SQLSTATE seul) | conteneur arrêté, ou connexion non ouverte pour `tia_ui` | `uv run traderia db status`, puis la coordination |

Vérifiez que l'API n'écoute **que** sur la boucle locale. Le résultat attendu est une seule ligne, `127.0.0.1` :

```powershell
Get-NetTCPConnection -LocalPort 8765 -State Listen | Select-Object LocalAddress, LocalPort
```

## 3. Les quatre lectures

Dans une seconde console, lisez chaque route :

```powershell
Invoke-RestMethod http://127.0.0.1:8765/api/v1/environment | ConvertTo-Json -Depth 8
```

```powershell
Invoke-RestMethod http://127.0.0.1:8765/api/v1/services | ConvertTo-Json -Depth 8
```

```powershell
Invoke-RestMethod http://127.0.0.1:8765/api/v1/integrity | ConvertTo-Json -Depth 8
```

```powershell
Invoke-RestMethod http://127.0.0.1:8765/api/v1/accounts | ConvertTo-Json -Depth 8
```

Dans chaque réponse, `meta` doit porter :

- `api_version` : `v1` ;
- `read_only` : `true` ;
- `database` : `AVAILABLE` ;
- `environment` : `OPERATIONAL` ;
- `generated_at` : l'instant UTC de la lecture.

| Route | Attendu sur `traderia_dev` aujourd'hui |
| --- | --- |
| `environment` | `kind` vaut `OPERATIONAL` et `expected_data_origin` vaut `XM_DEMO`. `source.name` vaut `tia.environment`. |
| `services` | Un service sans état en base apparaît en `NOT_DEPLOYED`, `tia_models` compris, et l'interface le nomme « non déployé ». Pour un service qui a déjà déclaré un état, le battement et l'âge sont exacts. Il est `STALE` au-delà de 120 s. |
| `integrity` | Chaînes recalculées, chacune avec un état : `VERIFIED`, `BROKEN`, ou bien `TOO_LONG` ou `WITHHELD`, affichés « non démontrée », jamais verts. `WITHHELD` sur le registre signale un document inattendu, retenu par la base : arrêtez-vous et prévenez la coordination. Arrêt d'urgence : niveau et instants. Files : `availability` vaut `AVAILABLE` grâce à la vue 0009. Les nombres sont des agrégats, sans aucun contenu de message. |
| `accounts` | `declared_availability` vaut `NOT_DEPLOYED` si `config/demo/accounts.yaml` (local, hors Git) n'existe pas. Il ne contient que la référence, l'approche et le type. Tant que MT5 ne collecte rien, aucune photographie n'existe : `snapshot.availability` n'est jamais `AVAILABLE`, et aucun solde n'est affiché. |

**Non-divulgation.** Aucune réponse ne doit contenir de numéro de compte, de nom de serveur, d'identifiant de
connexion, de mot de passe, de jeton, ni de texte libre de service. Contrôle : la commande suivante n'affiche rien.

```powershell
"environment","services","integrity","accounts" | ForEach-Object { (Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:8765/api/v1/$_").Content } | Select-String -Pattern '"(login|server|password|secret|token|detail|body|payload)"'
```

**Fraîcheur.** Relisez `services` après 30 s :

- `generated_at` avance ;
- `heartbeat_age_seconds` augmente d'autant ;
- un service qui ne bat plus passe à `STALE` au-delà de 120 s, jamais au vert.

Aucune réponse n'est mise en cache. Le contrôle suivant doit afficher `no-store` :

```powershell
(Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8765/api/v1/services).Headers["Cache-Control"]
```

## 4. Refus et erreurs

`curl.exe`, livré avec Windows, affiche le code sans lever d'exception :

```powershell
curl.exe -s -o NUL -w "%{http_code}`n" -X POST http://127.0.0.1:8765/api/v1/environment
```

| Essai | Commande (variante de la ligne ci-dessus) | Attendu |
| --- | --- | --- |
| Écriture | `-X POST` (de même `PUT`, `PATCH`, `DELETE`) | `405`, corps `{"error":"method_not_allowed"}` |
| Origine étrangère | `-H "Origin: https://example.com"` | `403` |
| Requête intersite | `-H "Sec-Fetch-Site: cross-site"` | `403` |
| Hôte étranger | `-H "Host: example.com"` | `400` |
| Chemin inconnu | `http://127.0.0.1:8765/api/v1/deals` | `404` |
| Documentation | `http://127.0.0.1:8765/docs` et `/openapi.json` | `404` |

Le corps d'erreur ne contient qu'un code fixe : aucun SQLSTATE, aucun nom de table, aucun chemin.

**Refus d'accès dans la base.** La recette n'envoie aucune requête SQL. La lecture des tables interdites à `tia_ui`
(commandes, files brutes, baux, certificats, photographies brutes) est refusée par les tests d'intégration prévus avec la
réduction des droits ; la coordination joint à la recette le relevé des droits effectifs de `tia_ui` sur `traderia_dev`.

Le refus d'écriture n'est pas éprouvé ici non plus. Le test
d'intégration `test_pg_queue_summary.py` le prouve : une écriture dans la transaction de lecture est refusée avec le
SQLSTATE `25006`, sous `tia_ui` et sous un rôle qui aurait le droit d'écrire.

Les erreurs de lecture sont contrôlées à l'étape suivante, dans l'interface, en arrêtant l'API.

## 5. L'interface sur la vraie base

Avec l'API lancée :

```powershell
Set-Location ui
```

```powershell
npm run build:operational
```

```powershell
npx vite preview --outDir dist-operational
```

Ouvrez `http://127.0.0.1:4173`. Le build opérationnel ne contient aucune fixture et n'appelle que `/api/`, relayé vers
`127.0.0.1:8765`.

| Contrôle | Attendu |
| --- | --- |
| Outils de développement, onglet réseau | seulement `127.0.0.1` ; aucune fixture ni ressource tierce |
| Pastille d'environnement | « Démo », déduite de `expected_data_origin`, jamais d'une fixture |
| Bandeau de maquette | absent |
| Chaque bloc | source (`tia.…`), instant de lecture, provenance |
| Services non déployés | nommés dans « À surveiller en premier », jamais « En marche » ni « Arrêté » |
| Couleur verte | seulement pour un service en marche au battement frais, ou une chaîne vérifiée |
| Arrêt d'urgence | état affiché, aucun bouton |
| Comptes | si `config/demo/accounts.yaml` existe, type « déclaré par le propriétaire, non vérifié » ; sinon « Aucun compte déclaré ni photographié ». Aucune photographie, donc aucun solde ni zéro |
| Autres vues (Traders, Décisions, Lab…) | « Non disponible : aucune source opérationnelle », sans contenu de maquette |

**Téléphone** : outils de développement, appareil de 375 px de large.

- « À surveiller en premier » et « Protections » viennent en tête.
- Les blocs Services, Intégrité, Files et Comptes se replient sur une ligne d'état, par exemple « 0 en marche sur 7 ·
  7 non déployés ».
- Un bloc qui demande l'attention s'ouvre seul.

**Panne de l'API** : arrêtez l'API (Ctrl+C dans sa console) sans fermer l'onglet. En une vingtaine de secondes (relecture toutes les 15 s, puis un nouvel essai) :

- un bandeau unique indique « Aucune des quatre lectures de l'API locale n'a abouti » ;
- chaque bloc affiche « API locale injoignable » ;
- la pastille passe à « Inconnu » ;
- aucun zéro, aucune ancienne valeur, aucune maquette.

Relancez l'API : les lectures reviennent seules.

Fermer l'onglet efface tout : aucune réponse n'est gardée sur disque, et le service worker ne met jamais `/api/` en
cache.

## 6. Captures expurgées

- Enregistrez les captures **hors du dépôt** : `%USERPROFILE%\Downloads\traderia-captures\recette-4.2\`. Aucune image
  n'entre dans Git.
- Faites la capture de la page seule, sans la barre d'adresse ni le bureau. Dans les outils de développement :
  Ctrl+Maj+P, puis « Capture full size screenshot ».
- Prises utiles :
  - bureau 1440 px, thème sombre et thème clair ;
  - téléphone 375 px, sections repliées et ouvertes ;
  - API arrêtée (bandeau).
- Avant tout partage, relisez chaque image. Rien de ce qui suit ne doit apparaître :
  - numéro de compte ;
  - nom de serveur ;
  - nom d'utilisateur Windows ;
  - chemin personnel ;
  - adresse autre que `127.0.0.1` ;
  - notification ou onglet étranger.

  L'API ne sert aucune de ces données : leur présence viendrait de l'environnement de capture. Masquez-la ou refaites
  la capture.
- `npm run check:browser:operational` ne sert pas ici : il lance sa propre API factice et refuse de démarrer si le
  port 8765 est occupé.

## 7. Compte rendu

Notez le résultat dans `docs/chantiers/etat-chantier-4.md`, ou transmettez-le à la session du chantier 4, sans valeur
sensible :

- date et heure UTC, révision de `traderia_dev` ;
- pour chacune des quatre routes : état, source, provenance ;
- services non déployés ;
- refus obtenus (codes) ;
- comportement de l'interface en panne de l'API ;
- emplacement des captures, hors dépôt.

Arrêt : Ctrl+C dans la console de l'API, puis dans celle de la prévisualisation. Si l'API ne sert plus ensuite, la
coordination peut refermer le rôle avec `traderia db role-close tia_ui`.
