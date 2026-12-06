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
| GitHub CLI (`gh`), Gitleaks | **Absents** |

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

**Validation** : `gh --version`, `gh auth status` ; `gitleaks version`, puis
`gitleaks git --config .gitleaks.toml --redact` à la racine du dépôt (aucune fuite attendue).

## 3. PostgreSQL 16 dans Docker (sans toucher à PostgreSQL 18)

Fichier : `ops/dev/docker-compose.yml` (image officielle `postgres:16`, écoute sur `127.0.0.1:5433`, 512 Mo, volume
nommé `traderia-pg16-data`). Le service PostgreSQL 18 reste sur son port et n'est ni arrêté ni modifié.

**Avant le premier démarrage** (lecture seule) :

```powershell
Get-NetTCPConnection -LocalPort 5433 -State Listen -ErrorAction SilentlyContinue
```

Aucune ligne attendue (port libre).

**Démarrage** (sur accord) : le propriétaire définit le mot de passe dans sa session PowerShell (jamais dans un
fichier versionné), puis :

```powershell
$env:TRADERIA_PG_PASSWORD = Read-Host "Mot de passe PostgreSQL de développement"
docker compose -f ops/dev/docker-compose.yml up -d
```

**Provenance de l'image** : après le premier téléchargement, `docker image inspect postgres:16 --format "{{index .RepoDigests 0}}"`
donne l'empreinte à épingler dans le fichier compose (`postgres:16@sha256:...`).

**Validation** : `docker compose -f ops/dev/docker-compose.yml ps` (état `healthy`) ; connexion sur le port 5433 ;
`SELECT version();` renvoie PostgreSQL 16. Arrêt : `docker compose -f ops/dev/docker-compose.yml stop`. La commande
`down -v`, qui efface les données, n'est jamais lancée sans accord.

## 4. Limite de mémoire de WSL2 (proposition, non appliquée)

Docker Desktop utilise WSL2, qui peut réserver jusqu'à la moitié de la mémoire. Proposition à valider par le
propriétaire, dans `%USERPROFILE%\.wslconfig` (fichier personnel, hors du dépôt), puis `wsl --shutdown` :

```ini
[wsl2]
memory=3GB
processors=2
swap=2GB
```

Effet : moins de pression mémoire sur Windows et sur le terminal MT5 ; contrepartie : les conteneurs disposent de
3 Go au plus, ce qui suffit à PostgreSQL 16 limité à 512 Mo.

## 5. Contrôles du dépôt après installation

```powershell
uv sync --locked --all-extras --group dev
```

```powershell
uv run pytest -m "not demo"
```

Puis `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy`, `uv run lint-imports`,
`uv run python scripts/export_schemas.py` (aucun changement attendu dans `schemas/`).
