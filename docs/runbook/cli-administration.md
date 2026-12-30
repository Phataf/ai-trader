# CLI d'administration `traderia` (jalon 1.1)

Commande : `uv run traderia …` (ajoutez `--help` à chaque niveau). Toutes les commandes fonctionnent sans réseau.
Aucune n'affiche, ne prend en argument ni ne journalise un secret : les valeurs se saisissent au clavier, masquées,
deux fois.

## Ce que la CLI refuse toujours

- Signer un `RealUnlockDocument` ou un mandat `REAL` : le mode réel est verrouillé (ADR 0006 et 0026, règle absolue 7).
- Écrire une clé privée dans un arbre de travail git. Sur le poste du propriétaire, le dossier de profil
  `C:\Users\Administrateur` est lui-même un dépôt git avec un dépôt distant : la clé privée va dans
  `C:\TraderIA-Secure` (procédure complète : `cle-proprietaire.md`).
- Réécrire une clé ou une enveloppe signée qui existe déjà.

## Clés Ed25519 du propriétaire (poste du propriétaire seulement)

```powershell
uv run traderia keys generate --key-id owner-2026 --private-dir C:\TraderIA-Secure --public-dir config\keys
uv run traderia keys check --key C:\TraderIA-Secure\owner-2026.key.pem --public config\keys\owner-2026.pub
```

- La clé privée `owner-2026.key.pem` est chiffrée par une phrase de passe (12 caractères au moins), saisie deux fois.
  Elle ne va jamais sur le VPS ni dans le dépôt.
- La clé publique `config\keys\owner-2026.pub` (base64 de 32 octets) entre dans le dépôt **par revue de code**. Le
  préfixe du nom (`owner-`, `gate-`) est le rôle du signataire ; un document est refusé s'il est signé par un autre
  rôle.
- Rotation (ADR 0023) : nouvelle paire datée, ajout de la clé publique, re-signature des documents en vigueur, puis
  retrait de l'ancienne clé publique.

## Documents signés

```powershell
uv run traderia doc sign --type Mandate --in mandat.yaml --out mandat.signed.json --key C:\TraderIA-Secure\owner-2026.key.pem
uv run traderia doc verify --type Mandate --in mandat.signed.json
uv run traderia doc register --type Mandate --in mandat.signed.json --registry state\mandates.jsonl
```

- Types : `Mandate`, `GlobalLossBudget`, `RearmDocument`, `CalendarVerification`, `RecettePhasePlan`. Un document
  expiré n'est pas signé ; un mandat de démo ne vise que des comptes `xm-demo-*`.
- **Plan de phase de recette** (ADR 0049 et ses amendements 1 et 2) : `sign --type RecettePhasePlan` affiche, avant la
  phrase de passe, le mandat cité, l'horizon, les durées maximales, chaque plafond, chaque rang en distances et la somme
  des risques estimés au stop. Un plan qui signe une sortie prévue est refusé avant la phrase de passe. La date
  de fin de campagne n'est affichée qu'au premier plan : **en le signant, vous signez aussi les plafonds et la durée de
  toute la campagne**. Aucun plan réel. `--simulation` pour un compte de session `sim-sNN`. Le plan ne s'enregistre pas
  encore : `register` ne le prend pas, et aucune entrée de recette n'en dépend.
- **Mandat d'une session simulée** : `sign` et `verify` avec `--simulation`, puis `register-session --in FICHIER` au
  lieu de `register`. Il vise un seul compte `sim-sNN`, porte son nom et fixe un budget total de perte. Il ne
  s'enregistre que dans DEV-SIM (`service-simule.md`).
- `register` tient le registre anti-rejeu. Il refuse, y compris après un redémarrage :
  - une version déjà vue, plus ancienne ou qui saute une version ;
  - une enveloppe rejouée ;
  - un changement de mode.
- Prise d'effet (ADR 0032) :
  - un mandat de **démo**, première version comprise, s'active dès son enregistrement (au plus tôt à `valid_from`) ;
  - en **réel**, la première version et toute hausse de risque s'activent 24 heures après leur réception, comptées
    sur l'horloge du service ; un resserrement s'active immédiatement.

## Arrêt d'urgence (jalon 1.8)

`uv run traderia kill-switch init | engage | status | sync | draft | rearm` : procédure complète dans
`arret-urgence.md`. Aucune de ces commandes ne demande de clé ni de phrase de passe ; `rearm` ne lit qu'une enveloppe
signée.

## Coffre-fort

```powershell
uv run traderia vault set hmac.order-hmac-2026-12
uv run traderia vault check hmac.order-hmac-2026-12
```

- `--store auto` (par défaut) prend le Gestionnaire d'identification Windows s'il est utilisable sous le compte,
  sinon le repli DPAPI (`--dir`, répertoire créé avec des droits réservés au compte). `check` dit seulement si le
  secret existe.
- Clé HMAC des commandes : 32 octets au moins, en base64. Les identifiants acceptés et la clé active se règlent dans
  `config/control/hmac_keys.yaml` (exemple : `hmac_keys.example.yaml`) ; rotation avec chevauchement, ADR 0023.

## Audit et configuration

```powershell
uv run traderia audit verify state\audit.jsonl
uv run traderia audit verify state\audit.jsonl --checkpoint 128:<empreinte notée la veille>
uv run traderia config check
```

- `audit verify` contrôle la chaîne des événements (`AuditEvent`, contrat v1) et celle du fichier ; code de sortie 1
  à la moindre ligne modifiée, supprimée, déplacée ou insérée. Il affiche le point de contrôle courant
  (`seq:empreinte`) à conserver **hors du poste** (papier, sauvegarde, rapport quotidien).
- `--checkpoint` compare le journal à un point de contrôle conservé ailleurs : seul ce contrôle détecte la
  restauration d'un état ancien ou une réécriture cohérente du journal et de son ancre (ADR 0033). Sans lui, la chaîne
  ne prouve que la cohérence interne.
- `keys check` vérifie qu'une clé privée restaurée correspond à la clé publique publiée et affiche l'empreinte
  SHA-256 à comparer au papier (`cle-proprietaire.md`).
- `config check` charge les fenêtres d'évaluation (refus sous un plancher), `compliance.yaml`, les mandats de démo
  d'exemple et les clés publiques, et refuse toute configuration dans `config/real`.

## Base de données (jalon 1.2)

Commandes `traderia db` (`role-secret`, `role-open`, `role-close`, `up`, `stop`, `status`, `migrate`, `backup`,
`restore`, `verify`, `checkpoint`, `ckpt-keygen`, `import-chain`) : voir `postgresql.md`. Aucun mot de passe en argument ni dans git.

## Import d'un dossier de lecture HISTO-XM

`traderia lab import-histo-xm` range une unité (M15, puis M1 si présente) d'un dossier de lecture dans un catalogue de
jeux de données. Elle lit ce dossier et le fichier de licence, jamais le terminal, le coffre-fort ni la base, et
n'écrit que dans le catalogue, hors de tout dépôt. **Un dossier de lecture n'entre au catalogue que par
`traderia lab import-histo-xm`** : ni à la main, ni par un autre importeur. Toujours `--dry-run` d'abord : le même import se fait dans un
dossier temporaire retiré à la fin, et rien n'est importé.

```powershell
uv run traderia lab import-histo-xm <dossier de la lecture> --catalog <catalogue hors dépôt> --licence <licence.yaml> --dataset-id <identifiant> --version 1.0.0 --title "<titre>" (--server-ny-offset <heures> | --server-eastern-europe) --dry-run
```

- `--server-ny-offset` : écart entre l'heure du serveur et l'heure de New York, en heures, tel que D12 l'a établi.
  `--server-eastern-europe` déclare à la place un serveur à l'heure d'Europe de l'Est. Une base et une seule : sans
  déclaration, pas d'import, aucune conversion n'est supposée et le programme n'en choisit aucune.
- **Règle H1 2.0.0** (adaptateur 1.4.0), jeu du compte de démo : toutes les semaines ouvrent et ferment aux heures
  de la base déclarée, les autres bases échouent, et l'activité (nombre de ticks seulement) se décale comme la base
  le prévoit. Un refus donne le nombre de fautes de chaque base et n'en propose aucune.
- `--timeframe M1` pour la seconde unité, sous un autre `--dataset-id`.
- `--before <date et heure à la minute, avec fuseau>` (par exemple `2026-01-01T00:00:00Z`, date d'exemple) : seules
  les barres finies à cette date entrent au jeu ; les suivantes restent dans le dossier, leurs prix ne sont pas lus. Le
  dossier entier passe toujours les empreintes, la règle H1 et les contrôles C1 à C7. La date s'écrit à chaque
  commande, `--dry-run` compris : sans elle, tout entre. Le reste s'importe plus tard depuis le même dossier,
  inchangé, sous une nouvelle version.
- **Comptes de jours**, affichés avec ou sans `--dry-run`, pour les barres gardées d'avant le 2025-01-01 : les jours
  que compterait la porte 2 (lundi au vendredi, en UTC, 520 exigés) ; puis, à l'heure du serveur, les journées avec au
  moins une barre, les jours de semaine sans aucune barre depuis la première journée du jeu, le nombre de barres d'une
  journée pleine (le plus fréquent) et le nombre de journées à qui il manque plus d'une heure, plus de 4 heures et plus
  de 7 h 30. Des nombres seulement, aucune date ni aucun prix ; ils ne refusent rien. L'UTC vient de la convention
  horaire déclarée ; les journées du serveur sont les dates de son horloge telles qu'écrites dans l'export, début à 0 h
  supposé, non mesuré, et l'affichage le dit. Journées avec au moins une barre et jours sans aucune font ensemble le
  nombre de jours de semaine, de la première journée du jeu au 2024-12-31. Avec `--before` avant 2025, les jours retirés
  comptent parmi les jours sans aucune barre.
- **Contrôles d'import C1 à C7** (adaptateur 1.3.0) : sur un jeu lu sur le compte de démo, avant toute écriture, l'appel
  doit tomber en séance, la dernière barre être fermée et récente, les semaines ouvrir à l'heure attendue de la base déclarée (10 %
  d'écarts au plus) et l'heure de cotation ne pas venir après l'appel. Un refus nomme le contrôle (`contrôle d'import C<n>`), rien
  n'entre au catalogue et le dossier de lecture reste tel quel. Aucune option ne les contourne.
- Un jeu du compte de démo importé par un adaptateur antérieur à 1.3.0 ne s'ouvre ni pour un backtest ni pour une
  lecture de barres : le réimporter sous une nouvelle version. **La lecture de A ne s'importe qu'avec la version 1.3.0 au moins.**
- Si l'essai est coupé brutalement, un dossier `traderia-essai-import-…` peut rester dans le dossier temporaire de
  Windows, avec des prix : le propriétaire le retire lui-même.
- **La licence est écrite par le propriétaire** (champs du contrat `DatasetLicence`, `checked_by: OWNER`). La commande
  n'en compose aucun champ ; un fichier absent, incomplet ou d'un autre déclarant refuse.

## Modèles d'IA (jalon 3.1, ADR 0037)

```powershell
uv run traderia models check --registry config\models\registry.yaml --budget config\models\budget.yaml
uv run traderia models list --registry config\models\registry.yaml
```

- `models check` charge le registre et la politique de budgets et vérifie leur cohérence, **hors ligne**. Il ne fait
  aucun appel à un fournisseur et ne lit aucun secret. Code de sortie 1 si la passerelle refuserait de démarrer
  (modèle distant sans prix, fichier non conforme aux contrats), ou si un prix est inférieur au relevé de tarifs daté
  (`--tariffs`, par défaut `config/models/tariffs.anthropic.yaml`).
- Il affiche aussi des avertissements à examiner :
  - date de connaissance inconnue : l'évaluation historique est alors refusée ;
  - rôle sans modèle actif ;
  - relevé de tarifs périmé, ou fournisseur désactivé : la passerelle refuse alors tout appel ;
  - données de compte ou conversations transmises hors du poste.
- `models list` affiche, pour chaque modèle : statut, emplacement (local ou distant), rôles, classes de données, date
  de connaissance, prix et repli.
- Les clés des fournisseurs se saisissent avec `traderia vault set <secret_ref>`. Le registre ne contient que leur nom.
- Exemples : `config/models/*.example.yaml`. Fonctionnement : `docs/intelligence/passerelle-modeles.md`.

### Autorisation de dépense d'IA (intégrité, phase 1)

```powershell
uv run traderia models authorization --authorization config\modelsuthorization.yaml
```

- Vérifie l'autorisation comme au déploiement, **hors ligne**, sans base ni réseau. Le contrôle est **fermé** :
  autorisation absente, illisible, non conforme, datée dans le futur, modifiée pendant la vérification ou **positive**
  → refus, code de sortie 1. Modifier le YAML seul ne permet jamais une dépense : une autorisation positive exigera la
  signature du propriétaire (ADR 0041, proposée, numéro provisoire).
- Affiche le montant, la date de décision et l'empreinte SHA-256, et la compare à `--previous-sha256` (empreinte du
  dernier déploiement) quand elle est fournie.
- Le déploiement des plafonds en base (`deploy_caps`, rôle `tia_ops`) applique la même vérification avant toute
  écriture et inscrit l'empreinte des octets vérifiés (chaque fichier est lu une seule fois). Le jour de référence est
  le jour UTC de l'horloge du service.
- **Contre une base persistante (`traderia_dev`), seule la coordination exécute `deploy_caps`, après accord du
  propriétaire.** Les chantiers et les tests n'utilisent que des bases jetables.
- Limite : ce contrôle ne protège pas d'un administrateur du poste qui modifierait le code ou écrirait en base avec les
  droits de `tia_ops`. L'historique des plafonds en garde la trace, sans l'empêcher.

### Inscription au registre des dépenses d'IA (ADR 0041, n°7)

```powershell
uv run traderia models inscribe --document <document signé> [--kind authorization|revocation] [--deployment-id <id>]
uv run traderia models create-identity --deployment-id <id>
```

- **Sans `--write`, rien n'est écrit.** La commande vérifie la signature et le contenu, puis contrôle le document
  contre le registre : clé de la bonne famille, document non déjà inscrit, horloge sans recul, clé et document non
  révoqués, séquence croissante, première autorisation de 7 jours au plus, échéance à 30 jours au plus de la
  réception. Elle affiche le genre, l'identifiant, la clé et l'empreinte, jamais le contenu signé ni la signature.
- **Avec `--write`**, elle appelle une seule fois `tia.ai_spend_inscribe` ou `tia.ai_spend_create_identity` sous
  `tia_spend_admin`, que le propriétaire ouvre pour un temps court selon sa procédure. La base refait les mêmes
  contrôles sous verrou. Il n'y a jamais de nouvel essai. Un refus donne le code de sortie 1, avec la règle en cause.
- **État actuel : fermée.** Le vérificateur de l'enveloppe signée (N7-3) et l'écrivain PostgreSQL ne sont pas
  branchés : la commande refuse avec le code 1 et n'écrit rien. L'écrivain attend l'authentification de test par fichier et un
  créneau PostgreSQL. Aucune inscription persistante sans accord du propriétaire.

## Observation du compte de démo A (texte n° 2, hors de `traderia`)

```powershell
uv run python -m traderia.mt5.observation_launch
```

**La première exécution demande un feu vert distinct du propriétaire**, donné après l'accord sur le texte
(`docs/reports/2026-12-13-projet-mode-observation-a.md`, complément 2-a). Le relevé des symboles demande un second feu
vert : ce lanceur n'en lit aucun. La checklist de l'opérateur est dans
[`observation-compte-a-checklist.md`](observation-compte-a-checklist.md).

- **Pourquoi pas sous `traderia`.** Seul le connecteur importe MetaTrader5 (contrat `import-linter`) ; la CLI n'atteint
  donc pas le paquet officiel. Le lanceur vit dans `traderia.mt5` et ne s'appelle pas depuis la CLI. Il n'est inscrit
  dans aucun service, aucune tâche planifiée ni aucun script : le propriétaire le lance lui-même.
- **Prérequis du texte, avant de lancer** :
  1. un terminal portable dans `C:\TraderIA\terminals\xm-demo-a`, ouvert et connecté au compte A par le propriétaire ;
     « Algo Trading » coupé, l'option « désactiver le trading par l'API Python » cochée, les serveurs internes
     (ports 22345 et 22346) éteints, aucun programme chargé ;
  2. `config/demo/accounts.yaml` rempli pour `xm-demo-a` avec les valeurs relevées dans le terminal (levier, type de
     compte). Tant que la configuration dit autre chose que le terminal, le lanceur refuse.
- **Ce qu'il fait.** Il lit le poste (ports, terminaux en marche), se rattache au terminal ouvert sans identifiant ni
  mot de passe, applique les contrôles 1 à 6 du texte, puis se détache. Le terminal reste ouvert : le propriétaire le
  ferme. Il ne lit jamais le coffre, n'écrit ni en base ni dans un fichier.
- **Ce qu'il affiche.** Un rapport JSON sur la sortie standard, avec `data_origin` : les faits du rattachement, « droits
  de négociation présents » ou « absents », et « mot de passe principal déclaré par le propriétaire, non prouvé par
  l'API ». Aucun numéro de compte, serveur, nom, solde ni équité. Les journaux vont sur la sortie d'erreur.
- **Refus.** Code de sortie 1, `"result": "refus"` et les codes des motifs (`INTERNAL_SERVER_LISTENING`,
  `TERMINAL_NOT_RUNNING`, `TERMINAL_NOT_UNIQUE`, `UNEXPECTED_LAUNCH`, `LAST_ACCOUNT_MISMATCH`, `LAST_ACCOUNT_UNREADABLE`, `TERMINAL_API_TRADING_NOT_OFF`, `ACCOUNT_LEVERAGE_MISMATCH`, `POSITION_OPEN`…). Un poste
  illisible, un délai dépassé sur un port ou une panne imprévue valent un refus, jamais « rien d'ouvert ». Après un
  refus, aucune nouvelle lecture sans l'accord du propriétaire (critères d'arrêt du texte).

## Première lecture du compte de démo B ou C (hors de `traderia`)

```powershell
powershell.exe -NoProfile -File .\ops\windows\account-observation-launch.ps1 -Compte 'xm-demo-b' -Accounts 'config\demo\accounts.yaml' -Compliance 'config\compliance.yaml' -Rapport 'C:\TraderIA-Observation\observation-b.json'
```

**Une confirmation écrite du propriétaire par compte, une seule lecture, B avant C.** Rien ne lance ce script : le
propriétaire le tape dans une console PowerShell ordinaire, non élevée, depuis la racine du dépôt.
**Toujours sous cette forme, avec `powershell.exe -NoProfile -File`** : les autres lectures reconnaissent le script
à la ligne de commande de son PowerShell. Tapé seul dans la console, il n'y figure pas, et elles ne le verraient pas
pendant son attente de 60 secondes.

- **Ce qui ne change pas.** Mêmes contrôles et même rapport que pour A, sauf `account` et `mt5_called`. Le script attend
  60 secondes, lit une fois, n'écrase aucun fichier et n'arrête jamais un terminal. Il prend le verrou des lectures.
- **La lecture est-elle consommée ?** `mt5_called: false` : refus avant tout rattachement, elle ne l'est pas ;
  `mt5_called: true` : tentative effective, même en échec, elle l'est. `attached` et `attach_error_code` servent de
  confirmation.
  - Issue « refusé » du script (`<rapport>.issue.json`) : rien n'a été lancé, le rapport est absent, rien n'est
    consommé.
  - Sans cette issue, un rapport absent, vide ou illisible : la lecture est tenue pour consommée jusqu'à ce que la
    coordination ait lu les fichiers.
  - Dans tous les cas, un nouvel essai demande un nouvel accord écrit du propriétaire et un autre nom de rapport ; on
    n'efface rien.
- **Contrôle à l'écran par le propriétaire, avant de lancer** : le terminal affiche le compte de démo attendu, et sa
  liste de comptes ne contient aucun compte hors démo. Sinon, ne rien lancer. Ce contrôle reste obligatoire : avant le
  rattachement, le programme ne compare que le dernier compte écrit dans le fichier de réglages du terminal
  (`LAST_ACCOUNT_MISMATCH`, `LAST_ACCOUNT_UNREADABLE`). Il ne voit ni un compte présent dans la liste sans être connecté,
  ni un changement que le terminal n'aurait pas encore écrit.
- **Ce qui change pour B et C** :
  - le terminal du compte lu doit être le seul en marche (`TERMINAL_NOT_ALONE`) : fermer d'abord celui de A. Le
    programme ne voit pas un terminal que le compte Windows courant ne peut pas interroger : le propriétaire vérifie
    lui-même, dans le Gestionnaire des tâches (onglet « Détails »), qu'un seul `terminal64.exe` est en marche ;
  - le fichier des comptes est examiné avant le verrou : un compte absent (`ACCOUNT_B_NOT_CONFIGURED`,
    `ACCOUNT_C_NOT_CONFIGURED`) ou non rempli (`CONFIGURATION_REFUSED`) est refusé sans rien demander d'autre ;
  - l'API locale doit être arrêtée : ce script ne la tolère pas.
- **Isolation, pour tous les comptes, A compris.** Le dossier du terminal porte le nom du compte
  (`TERMINAL_NOT_DEDICATED`). Deux entrées qui désignent le même compte (`ACCOUNT_DECLARED_TWICE`) ou le même terminal
  (`TERMINAL_SHARED`) font refuser la lecture.
- **Hors de portée.** R et le laboratoire sont refusés. La boucle, D12 et HISTO-XM restent limitées à A. L'interface
  n'affiche pas encore un rapport de B ou de C.
- **B ou C dans `config\demo\accounts.yaml` fait refuser D12 et HISTO-XM**, qui exigent un fichier ne décrivant que A
  (`ACCOUNTS_NOT_ONLY_A`, [`d12-lecture-unique.md`](d12-lecture-unique.md),
  [`histo-xm-lecture-unique.md`](histo-xm-lecture-unique.md)). Le lanceur de A et la boucle l'acceptent.
  Un second fichier pour B seul ne serait pas une solution : le contrôle « un compte, un terminal » n'y verrait plus A.
  Faire d'abord une lecture qui exige A seul, puis déclarer B.
- **Ne pas renommer ce script** : le lanceur de A, la boucle, D12 et HISTO-XM le reconnaissent à son nom, dans la
  ligne de commande.
