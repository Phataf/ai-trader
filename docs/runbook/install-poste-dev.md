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

Conseils de ressources : logiciels sur C: ; D: réservé aux données financières et aux sauvegardes (décision du
propriétaire du 2026-12-07, 245 Go libres ce jour-là, plancher d'espace vérifié avant chaque écriture volumineuse) ; arrêter Docker Desktop hors des tests d'intégration ;
ne lancer qu'un terminal MT5 à la fois sur le poste.

## 1. MetaTrader 5 et MetaEditor (démo seulement)

Procédure officielle du projet (version du 2026-12-06, chantier 1, jalon 1.4). Le propriétaire exécute lui-même
chaque étape qui installe un logiciel, crée un compte ou saisit un identifiant. Aucune opération réelle : seuls des
comptes de **démonstration** XM sont créés et utilisés.

### 1.1 Disposition retenue (Windows natif)

| Élément | Emplacement | Remarque |
| --- | --- | --- |
| Terminal de démo A (approche déterministe) | `C:\TraderIA\terminals\xm-demo-a\` | Mode portable : données, journaux et dossier `MQL5` dans ce dossier |
| Terminaux B et C (plus tard) | `C:\TraderIA\terminals\xm-demo-b\`, `xm-demo-c\` | Un terminal et un compte de démo par expérience (ADR 0003, 0030) ; un seul lancé à la fois sur le poste |
| Python du projet | `uv` avec CPython 3.13, extra `mt5` (`MetaTrader5`, `keyring`, `pywin32`, versions de `uv.lock`) | Déjà installé : `uv sync --locked --all-extras --group dev` |
| Mots de passe des comptes de démo | Coffre-fort du projet (`traderia vault set`), saisie masquée par le propriétaire | Jamais dans un fichier, une configuration, un test, un journal ou la conversation |

`C:\TraderIA` est hors du profil et hors de tout dépôt git. Les terminaux s'installent sur C: ; les données de marché
vont sur D: (`D:\TraderIA-Data`).

Avant toute connexion d'un terminal par le système : serveurs MCP internes désactivés (« Outils > Options », onglet
« MCP », « Enable internal server » décoché dans le terminal et dans MetaEditor ; onglet « AI Assistant » : « Trading »
désactivé). Ils exposent la gestion d'ordres en local, hors de la chaîne de contrôle (H-MT5-07, `xm-facts.md`).

### 1.2 Téléchargement et provenance

1. Source : page officielle de XM (rubrique plateformes, MetaTrader 5 pour Windows), adresse tapée soi-même ; à
   défaut, l'installateur générique de MetaQuotes (`metatrader5.com`). Jamais un miroir ni un lien reçu par message.
2. Vérification de la signature avant d'exécuter (lecture seule) :

   ```powershell
   Get-AuthenticodeSignature "$env:USERPROFILE\Downloads\xmtrading5setup.exe" | Format-List Status, SignerCertificate
   ```

   Attendu : `Status = Valid`, certificat de l'éditeur (MetaQuotes). Nom exact du fichier et du signataire consignés
   dans `docs/runbook/xm-facts.md`. Toute autre réponse : ne pas exécuter.

### 1.3 Installation

1. Lancer l'installateur ; dans « Paramètres », choisir le dossier `C:\TraderIA\terminals\xm-demo-a`. Décocher tout
   logiciel tiers proposé.
2. Fermer le terminal s'il s'ouvre, puis le lancer **toujours** en mode portable :

   ```powershell
   & "C:\TraderIA\terminals\xm-demo-a\terminal64.exe" /portable
   ```

3. MetaEditor est installé avec le terminal (`metaeditor64.exe`, même dossier) ; le lancer aussi avec `/portable`
   pour qu'il utilise le dossier `MQL5` du terminal.
4. Mises à jour : automatiques chez MetaQuotes ; le build est relevé à chaque session de travail dans `xm-facts.md`,
   car un changement de build peut modifier le comportement du paquet Python.

### 1.4 Compte de démonstration XM

1. Le propriétaire ouvre lui-même un compte de **démo** MT5 sur le site de XM ou depuis le terminal
   (`Fichier > Ouvrir un compte`) : devise USD si possible (hypothèse H-ACC-02), levier noté.
2. Il note hors du dépôt le numéro de compte et le nom du serveur (non secrets) ; le mot de passe ne figure en clair
   nulle part hors d'un gestionnaire de mots de passe.
3. Connexion **dans le terminal** (`Fichier > Se connecter à un compte de trading`) ; l'onglet « Journal » doit
   montrer un serveur de démo.
4. Numéro et serveur vont dans la configuration de démo du jalon 1.4 ; le mot de passe va au coffre par
   `uv run traderia vault set` (saisie masquée ; nom du secret fixé au jalon 1.4).
5. Le connecteur vérifie avant toute action numéro, serveur, `ACCOUNT_TRADE_MODE` = démo, devise, levier et mode de
   marge ; un compte réel est refusé (ADR 0006, 0026).

### 1.5 Réglages du terminal

- `Outils > Options > Expert Advisors` : **trading algorithmique désactivé** jusqu'au point d'arrêt du jalon 1.7
  (premier ordre en démo, accord du propriétaire) ; requêtes Web désactivées.
- Notifications push désactivées ; aucun identifiant supplémentaire enregistré.
- Market Watch : ne rien ajouter à la main ; la découverte des instruments est faite par le connecteur.

### 1.6 Validation (lecture seule)

- `Aide > À propos` : version et build, consignés dans `xm-facts.md`.
- MetaEditor compile un script vide sans erreur (`Fichier > Nouveau > Script`, puis `Compiler`).
- Le paquet Python voit le terminal, sans identifiant transmis et sans ordre :

  ```powershell
  uv run python -c "import MetaTrader5 as mt5; ok = mt5.initialize(path=r'C:\TraderIA\terminals\xm-demo-a\terminal64.exe', portable=True); print(ok, mt5.last_error()); i = mt5.terminal_info(); print(i.build if i else None, i.trade_allowed if i else None); mt5.shutdown()"
  ```

  Attendu : `True`, le build, et `trade_allowed` à `False` tant que le trading algorithmique est désactivé. La
  commande se rattache au compte déjà connecté dans le terminal, sans lire ni transmettre d'identifiant.
- À partir du jalon 1.4 : `uv run pytest -m demo --demo-account xm-demo-a tests/demo/<fichier accordé>.py` sur le compte
  de démo. Sans nom de fichier, tous les essais sur terminal partiraient, dont `test_mt5_timestamps.py`, qui demande un
  accord distinct du propriétaire.

### 1.7 Suite (chantier 1)

- S1 (session 0 et déconnexion RDP) et S3 (plusieurs processus sur un terminal) : `experiences-s1-s3.md`, chacune
  sur accord, avec preuves ; puis V1 (lecture seule).
- Hypothèses H-ACC-01, H-ACC-02, H-SYM-01, H-SYM-02, H-RATE-01, H-MT5-01, H-MT5-02 : réponses datées dans
  `xm-facts.md` ; chaque écart devient un scénario du `FakeBroker`.
- Reconnexion automatique, limites de requêtes (`config/compliance.yaml`) et découverte dynamique : jalons 1.4 et 1.5.
- Sur le VPS (jalon 1.10) : même disposition, un compte de service par terminal, S1 à S3 refaites.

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

**Confirmé définitivement par le propriétaire (2026-12-06)** : PostgreSQL 16 dans Docker, port local 5434, volume
dédié, image épinglée par empreinte, 1 Go de mémoire et 2 processeurs au départ. PostgreSQL 18 et les autres
projets restent inchangés. Démarrage au jalon 1.2, après une nouvelle vérification du port.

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

## 4. Docker Desktop et WSL2 (paramètres validés, application reportée avant le jalon 1.2)

**Décision définitive (2026-12-06)** : 6 Go, 4 processeurs, 2 Go d'échange, récupération automatique de la mémoire si
compatible. **Application reportée** : avant le jalon 1.2, quand les services Docker seront nécessaires, après
vérification par le propriétaire de ses autres projets actifs. La sauvegarde et les procédures ci-dessous sont
conservées ; aucun redémarrage de WSL2 ou de Docker sans son accord explicite.

**Décision du propriétaire (2026-12-06)** : principe validé pour 6 Go de mémoire, 4 processeurs, 2 Go d'échange et la
récupération automatique de la mémoire. Conditions :

- sauvegarder d'abord la configuration existante ;
- présenter les conséquences sur les autres projets ;
- ne redémarrer ni WSL2 ni Docker sans autorisation explicite ;
- prévoir la restauration.

**Configuration existante** (lecture seule, 2026-12-06). `%USERPROFILE%\.wslconfig` a été écrit par le projet
**BRVM Intelligence System** : `memory=10GB`, `processors=6`, `swap=4GB`, `localhostForwarding=true` (669 octets,
SHA-256 `7A92C6FED6CB9F8D2832D7575C0DC0B79EE663E4AC297EA27D4FC73CCD2581CD`). WSL 3.0.5, noyau 6.18.58.1-1,
distributions `Ubuntu-22.04` et `docker-desktop`.

**Sauvegarde faite le 2026-12-06** : `%USERPROFILE%\.wslconfig.brvm-2026-12-06`, copie octet pour octet (même
empreinte SHA-256). Le fichier `.wslconfig` lui-même **n'a pas été modifié**.

**Besoins connus** :

| Projet | Services Docker | Besoin estimé |
| --- | --- | --- |
| traderia | PostgreSQL 16 (plafonné à 1 Go, 2 processeurs) | 0,3 à 1 Go |
| ziga | PostgreSQL 16, Redis, SeaweedFS, PowerSync, Gotenberg avec LibreOffice | 2 à 3 Go en marche |
| vision-plateforme | API, travailleurs d'analyse d'image, pgvector, Redis, Prometheus, Grafana | 4 Go ou plus |
| Epicure | PostgreSQL 17 | 0,3 à 0,5 Go |
| BRVM | inconnu (auteur du réglage actuel à 10 Go) | à confirmer |

**Proposition** : `ops/dev/wslconfig.proposed.ini` (non appliquée).

```ini
[wsl2]
memory=6GB
processors=4
swap=2GB
localhostForwarding=true

[experimental]
autoMemoryReclaim=gradual
```

**Prise en charge de `autoMemoryReclaim`**. D'après la documentation Microsoft `wsl-config` (page datée du
2026-10-16, lue le 2026-12-06) :

- le réglage se place dans la section `[experimental]` ;
- valeurs : `disabled`, `gradual`, `dropCache` ; **valeur par défaut `dropCache`**. La récupération est donc déjà
  active par défaut ; `gradual` la rend progressive plutôt qu'immédiate ;
- la page ne donne pas de version minimale, et les notes de version consultées (2.7.14 à 3.0.5) n'annoncent aucun
  déplacement hors de `[experimental]`.

La prise en charge effective par WSL 3.0.5 sera constatée après application : une clé inconnue déclenche un
avertissement de WSL au démarrage. Sans avertissement, et avec les valeurs ci-dessous relues dans Ubuntu, le réglage
est accepté. Si le propriétaire préfère ne rien ajouter d'expérimental, la section peut être omise : le comportement
par défaut (`dropCache`) s'applique.

**Inventaire avant application** (lecture seule, 2026-12-06 en fin de journée) :

- **Conteneurs en marche : aucun.** 14 conteneurs arrêtés : ziga (5, arrêtés depuis environ 5 heures), Epicure (1,
  depuis 3 semaines), vision-plateforme (5) et un projet `docker` (3), depuis environ 3 mois. 8 volumes nommés, dont
  aucun pour traderia. Aucun n'est touché par l'application : un `wsl --shutdown` n'efface ni conteneur ni volume.
- **WSL2** : `Ubuntu-22.04` (en marche depuis plus de 2 jours) et `docker-desktop`. Dans Ubuntu, aucun processus
  applicatif : seulement systemd, la session de l'utilisateur et le relais de Docker Desktop ; aucun serveur VS Code
  distant. VS Code est ouvert sous Windows : une fenêtre connectée à WSL perdrait sa connexion, mais aucune ne l'est
  à cet instant.
- **Docker Desktop** : en marche depuis le 2026-11-29 ; il s'arrête avec WSL2, à relancer ensuite.
- **Hors WSL2, sans effet** : le service Windows `postgresql-x64-18` (port 5432) ne dépend pas de WSL2 et n'est pas
  touché. Les ports 5433 et 5434 sont libres.
- **Sauvegarde** : `.wslconfig.brvm-2026-12-06` et `.wslconfig` ont toujours la même empreinte `7A92C6FE…81CD`.

**Conséquence immédiate d'un arrêt aujourd'hui** : rien ne tourne côté conteneurs, donc aucun travail n'est
interrompu. Seuls Docker Desktop et la distribution Ubuntu inactive redémarrent. La conséquence durable reste la
baisse des plafonds pour BRVM et vision-plateforme, décrite dans le tableau ci-dessous, au prochain lancement de leurs
conteneurs.

**Conséquences potentielles sur les autres projets** :

| Projet | Avant | Après | Conséquence |
| --- | --- | --- | --- |
| BRVM | 10 Go, 6 processeurs, 4 Go d'échange | 6 Go, 4 processeurs, 2 Go d'échange | Charges lourdes plus lentes ; risque d'arrêt d'un conteneur par manque de mémoire si BRVM dépassait 6 Go. Son besoin réel est inconnu : à confirmer avant d'appliquer |
| vision-plateforme | idem | idem | 4 Go ou plus : tient seul, mais pas en même temps que ziga ou BRVM |
| ziga | idem | idem | 2 à 3 Go : tient seul ou avec traderia et Epicure |
| Epicure, traderia | idem | idem | Aucun effet notable (moins de 1,5 Go à eux deux) |
| Tous | — | — | Les projets lourds ne tournent plus tous en même temps ; Windows récupère environ 4 Go pour MT5, le navigateur et les outils |

- **Application** = arrêt complet de WSL2 (`wsl --shutdown`). Cela arrête Docker Desktop, **tous les conteneurs de
  tous les projets**, la distribution `Ubuntu-22.04` et les sessions qui en dépendent : terminaux, VS Code distant,
  travaux en cours. Les conteneurs en `restart: unless-stopped` repartent au redémarrage de Docker Desktop ; les
  autres doivent être relancés à la main.
- Avec le moteur WSL2, Docker Desktop ne règle plus lui-même ses ressources : c'est ce fichier qui les fixe.
- Les volumes Docker et les données des projets ne sont pas touchés ; seule la mémoire disponible change.

**Procédure d'application** (seulement sur autorisation explicite, au moment choisi par le propriétaire) :

1. Vérifier qu'aucun projet ne travaille : `docker ps` ; terminaux Ubuntu et VS Code distant fermés.
2. Vérifier la sauvegarde : `(Get-FileHash "$env:USERPROFILE\.wslconfig.brvm-2026-12-06").Hash` doit valoir
   `7A92C6FE…81CD`.
3. Copier la proposition : `Copy-Item ops\dev\wslconfig.proposed.ini "$env:USERPROFILE\.wslconfig"`.
4. `wsl --shutdown`, puis attendre au moins 8 secondes (règle des 8 secondes de la documentation).
5. Relancer Docker Desktop. Contrôler : `wsl -d Ubuntu-22.04 -- nproc` (4), `wsl -d Ubuntu-22.04 -- free -g`
   (environ 6 Go de mémoire, 2 Go d'échange), et l'absence d'avertissement de clé inconnue.
6. Relancer les projets nécessaires et vérifier leurs conteneurs.

**Procédure de restauration** (même condition d'autorisation pour l'arrêt de WSL2) :

1. `Copy-Item "$env:USERPROFILE\.wslconfig.brvm-2026-12-06" "$env:USERPROFILE\.wslconfig" -Force`.
2. Vérifier l'empreinte : `(Get-FileHash "$env:USERPROFILE\.wslconfig").Hash` =
   `7A92C6FED6CB9F8D2832D7575C0DC0B79EE663E4AC297EA27D4FC73CCD2581CD`.
3. `wsl --shutdown`, attendre 8 secondes, relancer Docker Desktop, puis contrôler `nproc` (6) et `free -g` (environ
   10 Go).

**Appliqué le 2026-12-06 en soirée** (autorisation explicite du propriétaire) :

| Étape | Résultat constaté |
| --- | --- |
| Inventaire final | Seul `traderia-pg16` en marche ; une seule connexion (la vérification) ; aucun processus Python du projet ; autres projets arrêtés |
| Empreinte avant arrêt | 45 tables (`tia`, `lab`, `public`), 16 lignes, révision `0001`, empreinte MD5 par table |
| Arrêt de PostgreSQL | `traderia db stop` : point de reprise d'arrêt écrit, « database system is shut down », code 0 |
| Sauvegarde de l'ancien fichier | `.wslconfig.brvm-2026-12-06` identique à l'ancien `.wslconfig` (SHA-256 comparé), conservée |
| Application | `ops/dev/wslconfig.proposed.ini` copié vers `%USERPROFILE%\.wslconfig` ; `docker desktop stop` ; `wsl --shutdown` ; aucune distribution en marche |
| Relance | `docker desktop start` ; Docker 29.2.1 voit 4 processeurs et 5,8 Gio ; Ubuntu : `nproc` = 4, mémoire 5 928 Mio, échange 2 048 Mio ; aucun avertissement sur `autoMemoryReclaim` (WSL 3.0.5) |
| PostgreSQL | `traderia db up` : sain, `127.0.0.1:5434`, même volume (créé le 2026-12-06 à 17:37:37 UTC) ; **empreintes identiques sur les 45 tables** ; 100 tests d'intégration réussis |
| Autres projets | Conteneurs BRVM, ziga, vision-plateforme et Epicure inchangés (arrêtés) ; service PostgreSQL 18 en marche, intact |

Retour à l'ancienne configuration (même précaution : arrêter d'abord `traderia-pg16`) :

```powershell
uv run traderia db stop
Copy-Item -LiteralPath $env:USERPROFILE\.wslconfig.brvm-2026-12-06 -Destination $env:USERPROFILE\.wslconfig -Force
docker desktop stop
wsl --shutdown
docker desktop start
uv run traderia db up
```

Si Docker Desktop se comportait mal avec `autoMemoryReclaim=gradual`, remplacer la valeur par `dropcache` (même
procédure d'arrêt et de relance).

## 5. Contrôles du dépôt après installation

```powershell
uv sync --locked --all-extras --group dev
```

```powershell
uv run pytest -m "not demo"
```

Puis `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy`, `uv run lint-imports`,
`uv run python scripts/export_schemas.py` (aucun changement attendu dans `schemas/`).
