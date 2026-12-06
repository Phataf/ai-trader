# Migration de gitleaks-action v2 vers v3 (contrôle `secrets-scan`)

Date : 2026-12-06. Autorisée par le propriétaire. Branche `ci/gitleaks-v3`.

## Sources officielles vérifiées

- Dépôt `gitleaks/gitleaks-action` :
  - étiquette `v3.0.0`, identique à `v3`, sur le commit `e0c47f4f8be36e29cdc102c57e68cb5cbf0e8d1e` ;
  - signature vérifiée par GitHub (`verified: true`) ;
  - message « chore: migrate to Node 24 runtime (v3) » ; `action.yml` : `using: "node24"`.
- Note « Migrating from v2 to v3 » du README de cette version :
  - « no changes to inputs, outputs, or behavior » ;
  - mise à jour recommandée de `actions/checkout` vers la v6 ;
  - exige un runner GitHub 2.327.1 ou plus récent, ce que tous les runners hébergés par GitHub remplissent ;
  - fin de Node 20 sur les runners hébergés annoncée, d'où la fin de la v2.
- Licence : non requise pour un dépôt de compte personnel (FAQ du README).
- `actions/checkout` : étiquette `v6.1.0` sur le commit `d23441a48e516b6c34aea4fa41551a30e30af803` (signature
  vérifiée, `using: node24`).

## Modification

Dans le job `secrets-scan` seulement :
- `actions/checkout` passe de v4.2.2 à v6.1.0 ;
- `gitleaks/gitleaks-action` passe de v2.3.9 à v3.0.0 ;
- les deux sont épinglés par l'empreinte complète du commit.

Inchangés :
- le nom du job, contrôle obligatoire de `main` ;
- l'analyse de tout l'historique (`fetch-depth: 0`) ;
- la version du moteur (`GITLEAKS_VERSION: 8.29.1`) et la configuration `.gitleaks.toml` ;
- l'échec de la CI en cas de fuite.

Aucune exclusion n'a été ajoutée.

## Test de détection (isolé, non publié)

Le dépôt git jetable a été créé dans le répertoire temporaire de la session, hors du projet, puis supprimé. Il
contenait :
- de faux secrets générés aléatoirement, au format d'un jeton GitHub (`ghp_…`) dans `src/` et `tests/` ;
- une fausse clé d'accès AWS dans `config/` ;
- la même fausse clé dans un fichier `schemas/*.schema.json`.

Commande : `gitleaks git --config .gitleaks.toml --redact`, avec Gitleaks 8.29.1, le moteur utilisé par l'action.

| Fichier | Résultat |
| --- | --- |
| `src/leak.py` | Détecté (`github-pat`) |
| `tests/leak_test.py` | Détecté (`github-pat`) |
| `config/leak.yaml` | Détecté (`aws-access-token`) |
| `schemas/Leak.schema.json` | Non signalé : exception volontaire et étroite de `.gitleaks.toml` pour les schémas générés à partir du code, lui-même analysé |

Code de sortie : **1** (échec). Rien n'a été poussé sur GitHub. Le comportement de l'action elle-même face à une
fuite n'est pas rejoué sur GitHub, puisqu'il faudrait y publier un faux secret. Selon la note de migration, la v3 ne
change pas ce comportement. Son exécution réelle est vérifiée par la CI de la PR (job `secrets-scan` réussi sur le
dépôt sans fuite).

## Point restant, non traité ici

Le job `quality` utilise encore `actions/checkout` v4.2.2 et `astral-sh/setup-uv` v6.4.3, tous deux sur le moteur
`node20`. Ils fonctionnent au 2026-12-06. Leur migration vers des versions Node 24 est à autoriser séparément.
