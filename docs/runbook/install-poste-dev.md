# Poste de développement Windows : prérequis, installation et validation

Procédures **proposées** au propriétaire (ADR 0029). Rien n'est installé ni modifié sans son autorisation explicite,
étape par étape. Chaque étape indique la source officielle, la vérification de provenance, la commande d'installation
et la validation. Les commandes de vérification (lecture seule) peuvent être lancées sans risque.

## 0. État constaté le 2026-12-06 (vérifié, lecture seule)

| Élément | État |
| --- | --- |
| Windows 10 Pro 22H2, 4 cœurs / 8 fils, 16 Go (souvent moins de 2 Go libres), SSD C: (environ 138 Go libres), D: plein | Constaté |
| uv avec CPython 3.13 géré ; `uv sync --locked` fonctionne | Constaté |
| Git 2.45, Docker Desktop 4.64 (WSL2), Ubuntu 22.04 sous WSL2, Node 24 | Constaté |
| PostgreSQL 18.1, service Windows à démarrage automatique | Constaté ; **à conserver intact** |
| Paquet Python MetaTrader5 (dans `.venv`) | S'importe ; inutilisable sans terminal |
| Terminal MetaTrader 5, MetaEditor | **Absents** |
| GitHub CLI (`gh`), Gitleaks | **Installés le 2026-12-06** avec l'accord du propriétaire : gh 2.106.1, Gitleaks 8.29.1 (§2) |

Conseils de ressources : tout installer sur C: (D: est plein) ; arrêter Docker Desktop hors des tests d'intégration ;
ne lancer qu'un terminal MT5 à la fois sur le poste.

## 1. MetaTrader 5 et MetaEditor (démo seulement)

**Source** : la page de téléchargement officielle de XM (site `xm.com`, rubrique plateformes MT5) ou, à défaut,
l'installateur générique de MetaQuotes (site `metatrader5.com`). Ne jamais utiliser un miroir ou un lien reçu par
message.

**Provenance** (PowerShell, lecture seule, avant d'exécuter l'installateur) :

```powershell
Get-AuthenticodeSignature "$env:USERPROFILE\Downloads\xmtrading5setup.exe" | Format-List Status, SignerCertificate
```

Attendu : `Status = Valid` et un certificat émis au nom de l'éditeur (MetaQuotes pour le terminal ; le nom exact
constaté est consigné dans `xm-facts.md`). Toute autre réponse : ne pas exécuter.

**Installation** (par le propriétaire) : installation standard, puis copie en **mode portable** dans un dossier dédié
(par exemple `C:\TraderIA-dev\terminals\xm-demo-a`) lancé avec `terminal64.exe /portable`, pour isoler données,
journaux et dossier `MQL5`. Connexion à un compte de **démo** uniquement ; les identifiants sont saisis par le
propriétaire dans le terminal, jamais dans un fichier du dépôt ni dans la conversation.

**Validation** :

- `Aide > À propos` : version et build du terminal, consignés dans `xm-facts.md` ;
- `Outils > Options > Expert Advisors` : trading algorithmique désactivé tant que le jalon 1.4 n'est pas atteint ;
- MetaEditor (installé avec le terminal) compile un script vide sans erreur ;
- depuis le dépôt, `uv run pytest -m demo --demo-account xm-demo-a` (jalon 1.4 et suivants) sur le compte de démo.

## 2. GitHub CLI et Gitleaks

**Source** : winget (dépôt Microsoft), identifiants à confirmer avant installation :

```powershell
winget show --id GitHub.cli --exact
```

```powershell
winget show --id Gitleaks.Gitleaks --exact
```

Vérifier dans la sortie l'éditeur, l'URL du dépôt officiel (`github.com/cli/cli`, `github.com/gitleaks/gitleaks`) et
la version (Gitleaks 8.29.1 attendu, identique à la CI et au crochet de pré-commit).

**Installation** (sur accord) : `winget install --id GitHub.cli --exact` puis
`winget install --id Gitleaks.Gitleaks --exact --version 8.29.1`. `gh auth login` est fait par le propriétaire
lui-même (navigateur) ; aucun jeton n'est copié dans le dépôt ou la conversation.

**Réalisé le 2026-12-06** (accord du propriétaire) :

| Outil | Source constatée (winget) | Contrôle | Résultat |
| --- | --- | --- | --- |
| GitHub CLI 2.106.1 | `github.com/cli/cli/releases/download/v2.106.1/gh_2.106.1_windows_amd64.msi`, éditeur GitHub, Inc. | Empreinte SHA-256 vérifiée par winget ; signature Authenticode de `gh.exe` valide, émise à « GitHub, Inc. » | `gh --version` : 2.106.1 |
| Gitleaks 8.29.1 | `github.com/gitleaks/gitleaks/releases/download/v8.29.1/gitleaks_8.29.1_windows_x64.zip`, éditeur Gitleaks LLC | Empreinte SHA-256 vérifiée par winget ; version identique à la CI et au pré-commit (8.30.1 existe, non retenue pour rester aligné) | `gitleaks version` : 8.29.1 |

Une nouvelle fenêtre PowerShell est nécessaire pour que `gh` et `gitleaks` soient dans le `PATH`. `gitleaks dir .`
parcourt aussi `.venv` (ignoré par git) et y signale des exemples de clés de bibliothèques tierces : la vérification
du dépôt se fait avec `gitleaks git` (historique) et `gitleaks git --pre-commit` (modifications en cours).

**Validation** : `gh --version`, `gh auth status` ; `gitleaks version`, puis
`gitleaks git --config .gitleaks.toml --redact` à la racine du dépôt (aucune fuite attendue).

## 3. PostgreSQL 16 dans Docker (sans toucher à PostgreSQL 18)

Fichier : `ops/dev/docker-compose.yml` (image officielle `postgres:16.15` épinglée par empreinte, écoute sur
`127.0.0.1:5434` par défaut, 1 Go et 2 processeurs au plus, projet `traderia-dev`, conteneur `traderia-pg16`, volume
nommé propre au projet). Le service PostgreSQL 18 reste sur son port et n'est ni arrêté ni modifié.

**Constat du 2026-12-06 (lecture seule)** :

| Port | État | Déclaré par |
| --- | --- | --- |
| 5432 | Écouté par le service PostgreSQL 18 | aussi `vision-plateforme` (`127.0.0.1:5432`) |
| 5433 | Libre à l'instant du contrôle | **projet Epicure** (`epicure-db-1`, `5433:5432`, conteneur arrêté) |
| 5434 | Libre ; dans aucun fichier compose lu ; hors des plages réservées par Hyper-V | — |
| 55432 | — | projet ziga |

Le port 5433 validé par le propriétaire est donc **réservé de fait par Epicure** : démarrer traderia dessus
empêcherait Epicure de démarrer (ou l'inverse). Le fichier compose utilise 5434 par défaut ; la variable
`TRADERIA_PG_PORT` permet un autre choix sans modifier le fichier. L'image `postgres:16.15` est déjà présente
(téléchargée par le projet ziga depuis Docker Hub) : son empreinte
`sha256:f9a7b9eb…029657` est épinglée, aucun téléchargement n'est nécessaire.

**Avant le premier démarrage** (lecture seule) :

```powershell
Get-NetTCPConnection -LocalPort 5434 -State Listen -ErrorAction SilentlyContinue
```

Aucune ligne attendue (port libre).

**Démarrage** (sur accord) : le propriétaire définit le mot de passe dans sa session PowerShell (jamais dans un
fichier versionné), puis :

```powershell
$env:TRADERIA_PG_PASSWORD = Read-Host "Mot de passe PostgreSQL de développement"
docker compose -f ops/dev/docker-compose.yml up -d
```

**Validation** : `docker compose -f ops/dev/docker-compose.yml ps` (état `healthy`) ; connexion sur le port 5434 (ou `TRADERIA_PG_PORT`) ;
`SELECT version();` renvoie PostgreSQL 16.15. Arrêt : `docker compose -f ops/dev/docker-compose.yml stop`. La commande
`down -v`, qui efface les données, n'est jamais lancée sans accord.

## 4. Docker Desktop et WSL2 (étude, rien n'est appliqué)

**Configuration existante** (lecture seule, 2026-12-06) : `%USERPROFILE%\.wslconfig` a été écrit par le projet
**BRVM Intelligence System** : `memory=10GB`, `processors=6`, `swap=4GB`, `localhostForwarding=true`. Docker Desktop
dispose donc de 6 processeurs et d'environ 9,7 Go. WSL 3.0.5, distributions `Ubuntu-22.04` et `docker-desktop` en
marche. Mémoire libre constatée : 0,9 Go sur 16 Go (navigateur et outils de développement).

**Besoins connus** :

| Projet | Services Docker | Besoin estimé |
| --- | --- | --- |
| traderia | PostgreSQL 16 (plafonné à 1 Go, 2 processeurs) | 0,3 à 1 Go |
| ziga | PostgreSQL 16, Redis, SeaweedFS, PowerSync, Gotenberg avec LibreOffice | 2 à 3 Go en marche |
| vision-plateforme | API, travailleurs d'analyse d'image, pgvector, Redis, Prometheus, Grafana | 4 Go ou plus |
| Epicure | PostgreSQL 17 | 0,3 à 0,5 Go |
| BRVM | inconnu (auteur du réglage actuel à 10 Go) | à confirmer |

Le réglage `.wslconfig` est **global** : il s'applique à tous ces projets, pas seulement à traderia.

**Proposition** (à valider ; modification du fichier personnel puis `wsl --shutdown`, qui arrête Docker Desktop et
la distribution Ubuntu en cours d'utilisation) :

```ini
[wsl2]
memory=6GB
processors=4
swap=2GB
localhostForwarding=true

[experimental]
autoMemoryReclaim=gradual
```

- `memory=6GB` plutôt que les 4 Go indicatifs : 4 Go suffisent à traderia seul (et à Epicure), mais pas à
  vision-plateforme et peu à ziga ; 6 Go laissent environ 10 Go à Windows, au terminal MT5 et au navigateur.
  Si seul traderia doit tourner dans les prochains mois, 4 Go conviennent.
- `processors=4` : la moitié des 8 processeurs logiques, comme proposé.
- `swap=2GB` : comme proposé (contre 4 Go aujourd'hui), le disque C: n'ayant qu'environ 138 Go libres.
- `autoMemoryReclaim=gradual` : rend progressivement à Windows la mémoire que WSL2 n'utilise plus (le processus
  `vmmem` ne garde plus des gigaoctets après l'arrêt des conteneurs).
- PostgreSQL de traderia : 1 Go et 2 processeurs au plus, comme proposé (déjà dans le fichier compose).
- Conserver une copie du fichier actuel (`.wslconfig.brvm-2026-12-06`) avant toute modification ; aucune
  modification sans accord, aucun redémarrage de WSL2 ou de Docker pendant qu'un autre projet travaille.

## 5. Contrôles du dépôt après installation

```powershell
uv sync --locked --all-extras --group dev
```

```powershell
uv run pytest -m "not demo"
```

Puis `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy`, `uv run lint-imports`,
`uv run python scripts/export_schemas.py` (aucun changement attendu dans `schemas/`).
