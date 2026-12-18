# Démarrage de l'interface en lecture seule

Trois éléments, dans cet ordre : la base, l'API de lecture, l'interface. Chacun écoute seulement sur la boucle locale.
Aucune de ces commandes ne se connecte à XM, n'envoie d'ordre, ni n'écrit dans la base : l'API lit sous le rôle
`tia_ui`, qui n'a aucun droit d'écriture.

| Élément | Adresse | Lancé par |
| --- | --- | --- |
| Base PostgreSQL 16 (conteneur `traderia-pg16`) | `127.0.0.1:5434` | le propriétaire |
| API de lecture (`traderia api serve`) | `http://127.0.0.1:8765/api/v1` | le propriétaire |
| Interface (serveur Vite, mode opérationnel) | `http://127.0.0.1:5173` | le propriétaire |

Procédure de démarrage essayée dans l'ordre : base, API, interface. `traderia api serve` lit le mot de passe tia_ui
dans le coffre : c'est le propriétaire qui la lance, aucune session ne lit le coffre. Si elle s'arrête sur un secret
manquant, la procédure s'arrête et la décision revient au propriétaire (UI-SECRET : décidé au besoin, rien n'est
recréé sans nécessité).

## Prérequis

- Dépendances installées : `uv sync --locked --all-extras --group dev`, puis `npm ci` dans `ui/` (une fois).
- Docker Desktop démarré, avec WSL2.
- Fichiers de configuration sans secret, présents dans le dépôt : `config/storage/database.yaml` (base),
  `config/ui/freshness.yaml` (seuil de fraîcheur du relevé), `config/ui/simulations.yaml` (séances simulées).
- Fichier local `config/demo/accounts.yaml` (non versionné) : l'API n'en lit que la référence et le type de chaque
  compte. S'il est absent, l'écran des comptes dit « non déployé », sans rien inventer.
- Secret `db.tia-ui` dans le coffre, et rôle `tia_ui` ouvert. Voir l'étape 2.

## 1. Base

Vérifier, sans rien démarrer :

```powershell
docker ps --format "{{.Names}}`t{{.Status}}`t{{.Ports}}"
```

Attendu : `traderia-pg16  Up … (healthy)  127.0.0.1:5434->5432/tcp`.

Si le conteneur n'apparaît pas, le propriétaire le démarre (`docs/runbook/postgresql.md`, section 1) :

```powershell
uv run traderia db up
```

Aucune migration n'est à appliquer pour l'interface ; `db migrate` n'est pas lancé ici.

## 2. Secret et rôle `tia_ui`

`traderia api serve` se connecte sous `tia_ui`, avec le mot de passe lu dans le coffre (secret `db.tia-ui`). Il n'est
jamais passé en argument, jamais affiché, et il est retiré des journaux.

**Si ce secret n'existe pas encore, la procédure s'arrête ici, et la décision revient au propriétaire** (UI-SECRET :
décidé au besoin, rien n'est recréé sans nécessité). Sa création (`traderia db role-secret tia_ui`) et
l'ouverture du rôle (`traderia db role-open tia_ui`) demandent un accord distinct du propriétaire, donné pour ce rôle
(`docs/runbook/postgresql.md`, « Connexion d'un rôle de service »). L'API le signale elle-même au démarrage :
`Refus : secret « db.tia-ui » absent du coffre : connexion refusée`.

## 3. API de lecture

```powershell
uv run traderia api serve
```

- Écoute sur `127.0.0.1:8765` ; `--host` n'accepte que `127.0.0.1` ou `::1`.
- Base `OPERATIONAL` attendue (provenance `XM_DEMO`). Pour lire une base de simulation : `--simulation`
  (provenance `SIMULATED`). Toute autre combinaison est refusée au démarrage.
- Ligne attendue : `API de lecture sur http://127.0.0.1:8765/api/v1 (base …, rôle tia_ui, provenance …). Arrêt : Ctrl+C.`
- Arrêt : Ctrl+C dans la même fenêtre.

Refus possibles au démarrage, sans que l'API écoute :

| Message | Cause |
| --- | --- |
| `Refus : base injoignable (…Error)` | conteneur arrêté ou port 5434 indisponible : revenir à l'étape 1 |
| `Refus : secret « db.tia-ui » absent du coffre …` | étape 2 non faite : arrêt, accord du propriétaire |
| `Refus : connexion sous … au lieu de 'tia_ui'` | rôle inattendu : arrêt |
| `Refus :` suivi d'un message de configuration | fichier de `config/ui/` invalide : corriger le fichier |

## 4. Interface

```powershell
cd ui
```

```powershell
npx vite --mode operational
```

Ouvrir `http://127.0.0.1:5173`. Le serveur Vite transmet `/api` à `127.0.0.1:8765`. Sans `--mode operational`,
l'interface montre les maquettes, sous le bandeau « Maquette — données fictives ».

## 5. Parcours de démonstration

Une fois l'interface ouverte, le propriétaire parcourt `/`, `/system`, `/mandates`, `/risk` et `/lab` en suivant
`demonstration-lecture-seule.md` (partie 1) : pour chaque écran, l'origine de la donnée, sa fraîcheur et ses limites.
Il ne modifie rien : l'interface n'a aucune action active.

## Ce qui s'affiche quand un élément manque

- **API arrêtée** : chaque section dit « API locale injoignable », avec « Aucune valeur n'est affichée à la place :
  ni maquette, ni zéro ». L'environnement est « Inconnu ». La vue d'ensemble résume en tête : « Aucune des quatre
  lectures de l'API locale n'a abouti ».
- **Base perdue après le démarrage de l'API** (lu dans le code, non essayé) : l'API continue de répondre, mais chaque
  lecture échouée est marquée indisponible et `meta.database` n'est plus `AVAILABLE`. La vue d'ensemble met en tête,
  en critique, « Base de données indisponible pour l'API » ; les sections concernées n'affichent aucune valeur.
- **Base absente au démarrage** : l'API ne démarre pas (`Refus : base injoignable`) ; l'interface se comporte comme
  pour une API arrêtée.
- **Toujours** : le bandeau « Horloge non qualifiée » reste affiché tant que les horloges ne sont pas qualifiées, et
  aucune action financière n'est possible depuis l'interface.

## Ce qui a été essayé, et ce qui ne l'a pas été (2026-12-18)

Essayé sur le poste de développement :

- `uv run --no-sync traderia api serve --help` : options et valeurs par défaut ci-dessus.
- `docker ps`, en lecture seule : `traderia-pg16` en marche, `healthy`, `127.0.0.1:5434->5432/tcp`.
- L'interface seule, sans API (`npx vite --mode operational`) : `/`, `/lab` et `/risk` affichent « API locale
  injoignable » section par section, l'environnement « Inconnu » et le bandeau d'horloge ; aucune valeur.
- Contrôle automatique `npm run check:browser:operational` : les mêmes écrans sans API, puis avec une API factice
  (réponses `SIMULATED` de `ui/scripts/api-sample.json`, servies par le contrôle lui-même et jamais par l'interface),
  avec les captures de référence de `demonstration-lecture-seule.md` (partie 2).

Non essayé, car c'est un geste du propriétaire :

- `traderia api serve` réel : il lit le coffre ;
- l'étape 2 (secret et rôle `tia_ui`) ;
- tout démarrage ou redémarrage de la base ou de Docker.
