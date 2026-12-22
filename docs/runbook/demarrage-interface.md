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

## Copie de travail

- **Toutes les commandes de ce runbook se lancent depuis la racine d'une copie de `main` à jour, distincte de l'arbre
  de D11** (`%USERPROFILE%\Downloads\tia-c1-paliers`). Cet arbre ne reçoit ni `git pull`, ni `uv sync`, ni `npm ci`, ni
  aucune commande de ce runbook : il garde l'environnement de D11, et l'API ne tourne que sur le code de `main`.
- Les chemins par défaut de `traderia api serve` sont relatifs à cette copie : `config\storage\…`, `config\ui\…`,
  `config\demo\accounts.yaml` et le répertoire du coffre `vault`.
- `config/demo/accounts.yaml` est **facultatif** dans cette copie. S'il est absent, l'écran des comptes affiche « non
  déployé », sans rien inventer. Le propriétaire peut l'y créer lui-même ; aucune session ne le lit ni ne le copie.
- **Avant l'exécution de D11**, l'API est arrêtée (Ctrl+C dans sa fenêtre) et aucun autre programme Python du projet
  ne tourne. L'interface (Vite) et la base peuvent rester ouvertes.

### Coffre choisi par défaut

`traderia api serve` prend `--store auto` par défaut (`traderia.vault.stores.open_secret_store`) :

- **keyring**, s'il est utilisable sous ce compte Windows : le gestionnaire d'identification de Windows, service
  `traderia`. `keyring` ne vient que de l'extra `mt5`, installé par `uv sync --locked --all-extras` (prérequis).
  Un secret rangé là est commun à toutes les copies du dépôt ouvertes sous ce compte ;
- **sinon, des fichiers DPAPI** dans le répertoire `vault` **relatif à la copie** (`--dir`, par défaut `vault`), un
  fichier `<nom>.dpapi` par secret. Un secret rangé ainsi n'existe que dans la copie qui l'a créé.

Pour une copie neuve : si `keyring` y est installé et utilisable, elle lit le secret `db.tia-ui` déjà rangé dans le
gestionnaire d'identification. Sinon, elle cherche `vault\db.tia-ui.dpapi` dans son propre répertoire, qui est vide.
**Si une copie neuve refuse avec `secret « db.tia-ui » absent` alors que le secret a été créé depuis une autre copie,
ce refus est signalé au propriétaire avant toute autorisation A** : le secret n'est pas recréé pour autant.

## Prérequis

- Dépendances installées : `uv sync --locked --all-extras --group dev`, puis `npm ci` dans `ui/` (une fois).
- Docker Desktop démarré, avec WSL2.
- Fichiers de configuration sans secret, présents dans le dépôt : `config/storage/database.yaml` (base),
  `config/ui/freshness.yaml` (seuil de fraîcheur du relevé), `config/ui/simulations.yaml` (séances simulées).
- Fichier local `config/demo/accounts.yaml` (non versionné, facultatif, voir plus haut) : l'API n'en lit que la
  référence et le type de chaque compte.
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

L'API exige le schéma de `main` (révision `0016`) : elle compare les droits de `tia_ui` à la liste exacte posée par la
0012 et complétée jusqu'à la 0016. Sur une base à jour, aucune migration n'est à appliquer et `db migrate` n'est pas
lancé ici. Sur une base plus ancienne, l'API refuse de démarrer (étape 3) : voir « Base antérieure à la 0012 » à la fin
de l'étape 2. Aucune migration ne se lance sans l'autorisation écrite et spécifique du propriétaire.

**Révision du schéma (facultatif)**, geste du propriétaire, qui n'est pas nécessaire au démarrage :

```powershell
uv run traderia db status
```

Elle lit le secret d'administration (`db.traderia`) dans le coffre, se connecte sous le rôle d'administration et
n'écrit rien. Attendu : `Révision du schéma : 0016`. Le rôle `tia_ui` ne peut pas lire cette révision ; l'API vérifie
en revanche elle-même, au démarrage, les droits dont elle a besoin (étape 3).

## 2. Secret et rôle `tia_ui`

`traderia api serve` se connecte sous `tia_ui`, avec le mot de passe lu dans le coffre (secret `db.tia-ui`). Il n'est
jamais passé en argument, jamais affiché, et il est retiré des journaux.

**Si ce secret n'existe pas encore, la procédure s'arrête ici, et la décision revient au propriétaire** (UI-SECRET :
décidé au besoin, rien n'est recréé sans nécessité). L'API le signale elle-même au démarrage :
`Refus : secret « db.tia-ui » absent du coffre : connexion refusée`.

Deux autorisations ciblées, chacune un accord distinct du propriétaire, demandé seulement si un refus de l'étape 3
l'exige (`docs/runbook/postgresql.md`, « Connexion d'un rôle de service ») :

| | Commande | Ce qu'elle lit | Ce qu'elle écrit |
| --- | --- | --- | --- |
| **A** | `uv run traderia db role-secret tia_ui` | rien dans la base | un seul secret, `db.tia-ui`, dans le coffre du compte Windows courant : 43 caractères tirés au hasard, jamais affichés. S'il existe déjà : « déjà présent, conservé », rien n'est écrit. Aucune connexion à la base. |
| **B** | `uv run traderia db role-open tia_ui` | le secret `db.tia-ui` **et le secret d'administration `db.traderia`** | une seule commande, sous le rôle d'administration : `ALTER ROLE tia_ui LOGIN PASSWORD '<empreinte SCRAM-SHA-256>'`, calculée sur le poste (le mot de passe ne part pas en clair). Aucun autre rôle, aucun droit, aucune migration. Retour en arrière : `uv run traderia db role-close tia_ui`. |

`tia_ui` ne peut que lire : la migration 0012 lui retire tout, puis n'accorde que la lecture des dix objets de l'API ;
ses transactions sont en lecture seule par défaut dans cette base. L'API vérifie ces droits à chaque démarrage.

### Base antérieure à la 0012

Signe : au démarrage, `Refus : droits de tia_ui différents de la liste exacte (N écarts : …) : schéma antérieur à la
0012 ou droits modifiés ; l'API n'applique aucune migration`. Le secret, la connexion et le type de base sont alors déjà
vérifiés : seul le schéma est en cause.

Chaque commande est un geste du propriétaire, depuis la copie de `main`. La migration n'a lieu qu'après son
autorisation écrite et spécifique, qui vaut pour cette seule séquence et cette seule base.

1. Lire la révision (lecture seule, secret d'administration `db.traderia`) :

   ```powershell
   uv run --no-sync traderia db status
   ```

2. Sauvegarder d'abord, dans un dossier hors de tout dépôt git (la commande refuse sinon) et hors de tout espace
   partagé, puisque la copie contient les tables d'identité du compte :

   ```powershell
   uv run --no-sync traderia db backup --out <dossier de sauvegarde>
   ```

   Elle écrit `traderia_dev-<horodatage>.dump` (`pg_dump -Fc`) et son manifeste (révision, taille, SHA-256, têtes des
   journaux chaînés). Elle n'écrase jamais rien. Noter le SHA-256 affiché.

3. Migrer jusqu'à la tête, **sans** `--environment-kind` : cette option n'est lue que par la 0003, à la création de la
   base.

   ```powershell
   uv run --no-sync traderia db migrate
   ```

   Attendu : `Révision : 0016 ; aucune connexion de rôle modifiée`.

4. Relire la révision (`db status`), puis relancer l'API (étape 3).

Ce qu'il faut savoir avant d'autoriser :

- **Tout ou rien.** Toutes les migrations s'exécutent dans une seule transaction. Un refus, ou une garde de droits qui
  trouve un écart, annule la chaîne entière : la base reste à sa révision. Après un refus : arrêt et rapport du message
  exact, aucune nouvelle tentative.
- **Refus possibles.**
  - La 0010 refuse si une expérience du laboratoire a un `registered_at` éloigné de son `recorded_at` (horloge de la
    base) de plus de 5 minutes avant ou d'une minute après. Un recul de l'horloge de la base suffit à le provoquer.
  - La 0013 refuse si des stratégies ou des expériences existantes dépassent le budget de variantes par famille.
  - Les gardes de la 0012, de la 0014 et de la 0016 refusent tout droit inattendu.
  - Le message donne un nombre ou un nom d'objet, jamais un contenu.
- **Aucune donnée écrite.** Les migrations n'insèrent ni ne modifient aucune ligne. Elles créent des tables, des
  droits, des déclencheurs et trois rôles sans connexion (`tia_models`, `tia_sources`, le rôle d'écriture de la
  dépense). Ces rôles sont créés au niveau du serveur PostgreSQL, donc visibles de toutes ses bases.
- **Irréversible par descente.** Les descentes de la 0012 et de la 0014 refusent dès qu'une des cinq tables qui portent
  l'identité du compte a une ligne. Le retour en arrière passe par la restauration de la sauvegarde dans une base neuve
  (`db restore <manifeste> --into <base neuve>`) ; la bascule reste un geste du propriétaire.
- **Rien d'autre ne doit être connecté** à la base pendant la migration, à cause des verrous sur les tables d'identité
  et du laboratoire. L'interface (Vite) peut rester ouverte : elle ne touche pas la base.

## 3. API de lecture

```powershell
uv run traderia api serve
```

- Écoute sur `127.0.0.1:8765` ; `--host` n'accepte que `127.0.0.1` ou `::1`.
- Base `OPERATIONAL` attendue (provenance `XM_DEMO`). Toute autre combinaison est refusée au démarrage. Une base de
  simulation se lit avec `traderia api serve-sim` (étape 8) : à partir de la révision `0019`, ses vues sont ouvertes à
  `tia_ui` et `traderia api serve --simulation` refuse, ces droits n'étant pas dans la liste de l'API du propriétaire.
- Ligne attendue : `API de lecture sur http://127.0.0.1:8765/api/v1 (base …, rôle tia_ui, provenance …). Arrêt : Ctrl+C.`
- Arrêt : Ctrl+C dans la même fenêtre.

Refus possibles au démarrage, dans l'ordre où l'API les contrôle, sans qu'elle écoute :

| Message | Cause | Suite |
| --- | --- | --- |
| `Refus : port hors de la plage …` ou `Refus : adresse '…' refusée : boucle locale seulement …` | option `--port` ou `--host` | corriger l'option |
| `Refus :` suivi d'un message de configuration | fichier de `config/ui/` invalide | corriger le fichier |
| `Refus : secret « db.tia-ui » absent du coffre : connexion refusée` | secret jamais créé, ou créé depuis une autre copie dans son répertoire `vault` | arrêt ; si le secret a été créé depuis une autre copie, signaler d'abord au propriétaire ; sinon autorisation ciblée **A** |
| `Refus : secret de tia_ui trop faible …` | secret saisi à la main | arrêt ; décision du propriétaire |
| `Refus : base injoignable (…Error)`, alors que `docker ps` montre `traderia-pg16` `healthy` | le plus probable : rôle `tia_ui` fermé, ou secret du coffre différent de celui de la base | arrêt ; autorisation ciblée **B**, qui lit aussi le secret d'administration `db.traderia` |
| `Refus : base injoignable (…Error)`, conteneur absent ou arrêté | base arrêtée | revenir à l'étape 1 |
| `Refus : base sans type d'environnement (migration 0003 absente) …` ou `Refus : démarrage refusé : source … incompatible avec une base …` | base d'un autre type, ou trop ancienne | arrêt et rapport ; aucune migration |
| `Refus : connexion sous '…' au lieu de 'tia_ui'` | rôle inattendu | arrêt et rapport |
| `Refus : droits de tia_ui différents de la liste exacte (N écarts : …) …` | schéma antérieur à la 0012, ou droits modifiés ; le message nomme les objets et les colonnes, jamais une valeur | arrêt et rapport ; aucun droit accordé. Lire la révision (`db status`) : antérieure à `0016`, voir « Base antérieure à la 0012 » (étape 2) ; sinon, droits modifiés à la main : arrêt, rien n'est corrigé en silence |

Le message `base injoignable` ne distingue pas aujourd'hui un rôle fermé d'une base arrêtée : `docker ps` fait la
différence.

## 4. Interface

```powershell
cd ui
```

```powershell
npx vite --mode operational
```

Ouvrir `http://127.0.0.1:5173`. Le serveur Vite transmet `/api` à `127.0.0.1:8765` (par défaut ; section 8).
Sans `--mode operational`, l'interface montre les maquettes, sous le bandeau « Maquette — données fictives ».

## 5. Parcours de démonstration

Une fois l'interface ouverte, le propriétaire parcourt `/`, `/system`, `/mandates`, `/risk` et `/lab` en suivant
`demonstration-lecture-seule.md` (partie 1) : pour chaque écran, l'origine de la donnée, sa fraîcheur et ses limites.
Il ne modifie rien : l'interface n'a aucune action active.

### Écrans du MVP : Simulation, Résultats exploratoires, Incidents (phase 1)

Trois écrans en lecture seule s'ajoutent à la navigation : `/simulation` (groupe Trading), `/lab/results` (Recherche)
et `/incidents` (Gouvernance). Leurs routes d'API (`/api/v1/simulation-chain`, `/api/v1/exploratory-results`,
`/api/v1/incidents`) existent, mais ne lisent encore aucune base : elles répondent « non déployée », et l'écran le dit
(« Lecture non déployée »), sans aucune ligne ni zéro. Le raccordement à la base de simulation viendra en phase 2, sur
un autre port que 8765 et jamais sur la base actuelle du propriétaire ; il attend une autorisation distincte.

- **Maquette** (sans `--mode operational`) : chaque écran montre des exemples fixes, marqués « maquette », tous
  « simulé ». Aucune requête n'est envoyée.
- **Provenance** : chaque bloc porte la sienne : « simulé », « historique externe », « mesure XM démo » ou
  « provenance inconnue ». Une décision ou une commande hérite de celle de son intention, et l'écran le dit
  (« héritée de l'intention »). « Transaction exécutée sur XM (démo) » n'apparaît que pour une exécution remplie,
  d'origine XM démo, dont le courtier a rendu un ticket ; la valeur du ticket n'est jamais affichée.
- **Simulation** : intention, Risk Engine et Compliance Engine avec leurs règles non respectées (l'identifiant de la
  règle seulement), commande « signée » (ni signature ni clé), exécution FakeBroker, positions simulées. Une étape non
  atteinte est dite « non atteint » ; un montant non lu est « non lu », jamais zéro.
- **Résultats exploratoires** : profondeur en jours de bourse, nombre de trades, données utilisées ; chaque résultat
  est « non admissible », sous la note fixe de l'API : aucun ne vaut mesure XM ni preuve pour la porte statistique.
- **Incidents** : état de l'arrêt d'urgence lu sur `/risk` (niveau et depuis quand ; l'origine, le motif et le
  réarmement ne sont pas servis par l'API de lecture et ne sont donc pas affichés), dernière issue de la boucle
  d'observation lue sur `/observation`, blocages durables (genre seulement, sans motif libre), refus (moteur et règle)
  et journal d'audit (sans contenu ni empreinte, provenance inconnue).

## 6. Rapport d'observation D11 sur `/system` (facultatif)

L'écran « Services et intégrité » affiche, dans le bloc « Observation du compte de démo A (D11) », le rapport d'une
observation déjà faite, avec sa preuve d'exécution. C'est une **observation historique, pas une connexion active** :
ce libellé reste affiché en permanence. L'API ne se connecte pas à MT5, n'écrit rien et n'utilise aucune base pour ce
bloc ; elle relit deux fichiers à chaque lecture.

Le réglage est local et non versionné, comme le fichier des comptes : `config/ui/d11.local.yaml`, ignoré par git, écrit
par le propriétaire dans sa copie (modèle : `config/ui/d11.example.yaml`, chemins fictifs).

| Clé | Contenu |
| --- | --- |
| `report_path` | le rapport JSON écrit par le lanceur d'observation ; son issue est cherchée à côté, `<rapport>.issue.json` |
| `checksums_path` (facultatif) | un fichier d'empreintes attendues au format `sha256sum` (`<hex> *<nom>`), rapprochées par nom de fichier exact |

Option de `traderia api serve` : `--observation` (par défaut `config\ui\d11.local.yaml`). Réglage absent : « Aucun
rapport d'observation configuré », rien d'autre. Réglage invalide : l'API refuse de démarrer (`Refus :` suivi d'un
message de configuration, sans le chemin lu).

Ce que le bloc affiche :

- **Preuve d'exécution** : le rapport n'est montré que si son issue dit « terminé » avec le code de sortie attendu (0
  pour « observé », 1 pour un refus du lanceur), et l'empreinte SHA-256 de chacun des deux fichiers. Issue absente ou
  illisible : « Preuve absente », aucun niveau. Code incohérent, observation interrompue, heures incohérentes, ou
  empreinte attendue absente, en double ou différente : « Rapport refusé », avec ses motifs, jamais « Observé ».
- **Horodatage réel** : l'heure de fin de l'issue, jamais l'heure du fichier ni celle de l'affichage ; l'âge se compte
  depuis elle.
- **Provenance** : celle du rapport (`XM_DEMO` pour le paquet officiel), « compte de démo A », sans numéro ni serveur.
- **Niveau atteint** parmi quatre, jamais confondus : JSON valide, attaché, compte contrôlé, solde validé. « Lecture
  complète » seulement pour un rapport « observé » dont les trois résultats sont vrais ; sinon « Lecture partielle,
  niveau atteint : … ».
- **Solde** : « Lecture du solde validée : oui / non » est distinct de « Montant : non disponible ». Le montant n'a
  jamais été lu par le lanceur ; il n'est ni affiché ni conservé. Une clé inconnue dans le rapport (`balance`,
  `equity`…) le fait refuser entièrement.

### Observation périodique : plusieurs passages

Quand la boucle d'observation du propriétaire tourne, le même réglage désigne son dossier final au lieu d'un rapport.
Les deux formes ne se combinent pas : `report_path` ou `reports_dir`, jamais les deux.

| Clé | Contenu |
| --- | --- |
| `reports_dir` | dossier final des passages (`obs-a-AAAAMMJJTHHMMSSZ.json`, `.issue.json`) ; `en-cours` non lu |
| `period_minutes` (facultatif) | la période attendue, de 15 à 240 minutes, 30 par défaut |
| `checksums_path` (facultatif) | comme ci-dessus ; chaque fichier présent d'un passage y est rapproché |

La période affichée et le retard se calculent sur `period_minutes` de ce réglage, pas sur celle de la boucle : les deux
se changent ensemble, sinon « en retard » est faux. Aucune clé ne lève la règle D11 ni n'autorise une relance.

**Cadence initiale : 30 minutes des deux côtés.** La boucle démarre chaque passage à heure fixe, de début à
début : un passage sain suit le précédent d'une période, et finit au plus 240 s après son début. Avec 30 minutes,
le seuil « en retard » (2 × 30 min + 240 s = 3 840 s) laisse donc une période entière de marge. La boucle a encore
60 minutes par défaut : tant que ce défaut n'est pas passé à 30, la lancer avec `-PeriodeMinutes 30`. Avec la
boucle à 60 et ce réglage à 30, un silence sain atteint exactement le seuil, et l'écran afficherait « en retard »
à tort.

Sans la levée réglée côté boucle (option du lanceur décidée par le propriétaire, K1), le lanceur refuse un passage
tant que l'API tourne, et la boucle s'arrête au premier refus : arrêter l'API avant la session et la relancer après.
Aucune clé de ce réglage ne remplace cette levée.

Ce que le bloc affiche alors :

- **Note permanente** : « Un passage prouve le rattachement et la lisibilité du compte, pas une cotation vivante. »
- **Dernière observation prouvée** (issue « terminé », code 0, rapport « observé » conforme) : provenance, niveau,
  lecture du solde validée, montant non disponible, heure réelle de fin et âge. **Dernière tentative**, à part, quand
  c'est un autre passage.
- **« Observation interrompue : seul le propriétaire relance »** quand la dernière tentative n'est pas une observation
  prouvée, quelle qu'en soit la raison. L'écran ne relance rien et ne déduit aucune reprise d'un passage plus ancien ;
  la dernière observation prouvée reste affichée avec son âge.
- **En retard** quand aucune observation prouvée n'est venue depuis deux périodes plus 240 s, la borne d'un passage,
  la même que celle de la boucle. La cause n'est pas devinée : boucle arrêtée, poste en veille ou simple retard. Sans
  aucun passage : « Aucune observation », jamais zéro.
- **Historique** des 20 passages les plus récents, chacun avec son statut : observé, refus prouvé du module, non lancé
  (refus du lanceur), interrompu, publication en cours, preuve absente, refusé par le lecteur. **Compteurs** :
  passages trouvés, non lus au-delà des 20, fichiers hors motif.

Règles de lecture et limites connues :

- Chaque passage est jugé seul : un fichier trop gros, illisible ou incohérent ne refuse que son passage. Un dossier de
  plus de 5 000 entrées est refusé sans lecture.
- Le nom d'un passage est son début réel (`debut_utc` de l'issue) tronqué à la seconde ; un écart le fait refuser
  (« nom différent du début réel du passage »). Une heure de fin en recul sur un passage plus ancien le fait refuser
  aussi ; ce contrôle ne porte que sur les 20 passages lus.
- Après une interruption, un rapport partiel (JSON tronqué) est attendu et reste un motif secondaire. Un autre compte,
  une autre provenance, des niveaux incohérents, un rapport trop gros, des heures incohérentes ou une empreinte en
  écart font refuser le passage.
- Les noms hors du motif exact, les liens symboliques, les sous-dossiers et les horodatages invalides sont comptés,
  jamais ouverts. La sortie d'erreur du lanceur (`.stderr.txt`) reste dans `en-cours` : ni lue, ni comptée.
- **Fenêtre de rangement** : la boucle renomme le rapport, puis l'issue ; l'issue est le marqueur de fin. Lu entre les
  deux, un rapport seul apparaît « publication en cours » tant que son passage (l'heure de son nom) a au plus 240 s,
  sans alerte d'interruption ; au-delà, c'est une anomalie, « preuve absente » avec le motif « issue absente » et
  l'alerte. Jamais « observé » à tort. Une issue « terminé » sans rapport est refusée ; une issue lisible mais
  hors format a son propre motif, « issue non conforme ». Pendant la publication, une ligne d'empreinte pas encore
  écrite ne refuse rien, mais une empreinte différente refuse le passage ; un fichier d'empreintes configuré mais
  absent ou illisible refuse tous les passages, celui en publication compris.
- **Fichier d'empreintes fautif** : une faute de frappe dans ce fichier (ligne mal formée, nom en double, fichier
  déplacé) refuse tous les passages. La dernière observation prouvée disparaît alors de l'écran et l'alerte
  d'interruption s'allume. Marche à suivre : corriger le fichier d'empreintes, sans toucher au dossier des passages.
  Ne jamais recalculer une empreinte à partir d'un fichier de passage pour faire disparaître un refus : une empreinte
  différente se signale, elle ne se corrige pas. Seules la forme d'une ligne, un nom en double ou le chemin du fichier
  se corrigent. Rien n'est perdu, puisque l'API ne lit que les fichiers et n'écrit rien. L'écran revient à la
  lecture suivante, au plus tard au prochain rafraîchissement de la page.
- Une exception du lanceur à son tout début n'écrit ni rapport ni issue : rien n'apparaît, et le bloc passe « en
  retard » au terme du délai.
- **Risques résiduels** : un fichier peut être remplacé entre le listage du dossier et sa lecture, et un lien dur n'est
  pas distingué d'un fichier ordinaire. Les deux supposent un accès en écriture au dossier du propriétaire ; la liste
  fermée des clés du rapport refuse toujours un montant.
- **Rotation** : ni l'API ni l'écran ne nettoient le dossier. Le propriétaire range les anciens passages dans le
  sous-dossier `archives` avec l'outil d'archivage ; ce sous-dossier est ignoré comme `en-cours`, ni lu ni compté.
  Dès 3 000 entrées dans le dossier final (environ 31 jours à 30 minutes), hors ces deux sous-dossiers, l'écran
  affiche « Archivage à prévoir » avec le nombre d'entrées, bien avant le refus à 5 000 (environ 52 jours). Au-delà des
  20 plus récents, les passages sont seulement comptés « non lus ».

Non essayé : aucune boucle n'a été lancée. Ce mode n'a été vérifié que sur des dossiers synthétiques (`SIMULATED`).

## 7. Comptes et verrous (`/accounts`)

L'écran « Comptes et verrous » (groupe Gouvernance) montre, en lecture seule, les unités de compte A, B, C, R, Labo
et une ligne pour le compte réel. Il lit la route `GET /api/v1/account-units`, et `GET /api/v1/accounts` pour la
déclaration. Rien n'est à régler : la liste vient du code, et elle ne change que par une modification relue.

- **Ce que montre chaque unité** : son rôle, son entrée ou non dans la vue des performances (A, B et C seulement ; R
  et Labo jamais), sa déclaration, son observation, son mandat, son budget consommé et les critères de qualification
  Q1 à Q7.
- **Déclaration** : « déclaré » si le compte figure, avec le même nom logique, dans la déclaration lue par `/accounts` ;
  « non déclaré » s'il n'y figure pas, et aussi quand aucune déclaration n'est déployée ; « inconnue » si `/accounts`
  ne répond pas ou si la déclaration n'a pas pu être lue. Jamais « non déclaré » sans lecture.
- **Observation** : reprise de l'observation de A (section 6). Les autres unités sont « non déployée », faute de
  boucle pour elles.
- **Valeurs sans source** : le mandat est « inconnu », le budget consommé « non disponible », et chaque critère de
  qualification « non évalué ». La qualification est affichée, pas appliquée par le contrôle.
- **Compte réel** : toujours « Verrouillé ». Le verrou de code « s'applique » tant que le mode réel est fermé dans le
  code ; les sept autres motifs sont « non évalué », jamais présentés comme levés. L'écran ne propose aucun moyen d'y
  toucher.
- **Ce que l'écran ne fait pas** : aucun champ, aucun formulaire, aucun bouton ; aucun numéro de compte, aucun
  serveur, aucun montant ; aucun appel au terminal, aucune lecture du coffre ni du fichier de comptes par cette route.
- **API arrêtée** : « API locale injoignable », et aucune unité affichée. En maquette, l'écran dit qu'il n'existe qu'en
  mode opérationnel, sans aucune unité fictive.

## 8. Simulation : API de lecture sur 8766

**Un seul mode à la fois.** Observation de A : API du propriétaire, port 8765 (étapes 3 et 4). Simulation : API de
simulation, port 8766. L'API de simulation ne tourne **jamais** en même temps que la boucle d'observation sur A : la
boucle s'arrête.

### Démarrer en simulation

La base DEV-SIM est démarrée. Fenêtre 1, à la racine du dépôt :

```powershell
uv run --no-sync traderia api serve-sim
```

Ligne attendue : `API de SIMULATION sur http://127.0.0.1:8766/api/v1 (base traderia_sim de type SIMULATION, rôle
tia_ui, provenance SIMULATED). Arrêt : Ctrl+C.` Aucun mot de passe n'est demandé.

Fenêtre 2, dans `ui/` :

```powershell
$env:TRADERIA_UI_API_PORT = "8766"; npx vite --mode operational
```

Ouvrir `http://127.0.0.1:5173`.

### Ce que montrent les écrans de la chaîne simulée (révision `0019`)

La base de simulation doit être à la révision `0019` ; la base du propriétaire n'est pas migrée. « Chaîne simulée »
montre les intentions, les décisions, les commandes, l'issue écrite au journal des commandes et les positions ;
« Incidents » montre les refus ; « Risques » montre les positions ouvertes et les trades du jour. Les montants sont
marqués « SIMULÉ ». Ce qui n'est pas lu reste dit comme tel :

- signature d'une commande, résultat en R : « non lu » ;
- prix et volume d'exécution, code du courtier, glissement, ticket du courtier : « non lu » (le service simulé
  n'écrit pas de rapport d'exécution) ;
- issue « inconnue » : le journal ne concorde pas avec sa tête ; ce n'est jamais « pas encore envoyée » ;
- position à l'état « inconnu » : une de ses transactions est illisible ; ni ouverte ni fermée, sans résultat. Une
  transaction illisible rattachée à aucune position rend la section « indisponible » ;
- règles « non lues » : les contrôles d'une décision sont illisibles ; ce n'est jamais « aucune » ;
- blocages durables : « non lu pour le service simulé » ; leur absence n'est pas établie.

### Revenir à l'observation

API du propriétaire comme à l'étape 3, puis, dans `ui/` :

```powershell
Remove-Item Env:TRADERIA_UI_API_PORT -ErrorAction SilentlyContinue; npx vite --mode operational
```

**Après un changement d'API, vérifier l'en-tête avant de lire.** Avec `npx vite` (essayé le 22/12), l'onglet resté
ouvert se recharge seul au redémarrage de Vite et prend le nouveau nom. Avec tout autre mode de service de l'interface
(non essayé), recharger l'onglet : il pourrait garder l'ancien nom tout en lisant la nouvelle API.

### Vérifier à l'écran

Avant de lire quoi que ce soit, et avant toute séance d'observation.

| En-tête | Simulation | Observation |
| --- | --- | --- |
| API lue | « API de simulation · port 8766 » | « API du propriétaire · port 8765 » |
| Environnement | « Simulation » | « Démo » |

Un bandeau qui signale un type de base inattendu pour l'API : tout arrêter, ne rien conclure de l'écran.

À ce stade, la simulation montre le type de la base et les files. Les services et les journaux vérifiés disent « non
déployé » tant que rien ne les a écrits sur DEV-SIM (constaté le 22/12). « Chaîne simulée », « Résultats
exploratoires » et les refus d'« Incidents » disent « Lecture non déployée ». Les comptes simulés apparaissent par
leurs sessions et par leur mandat, marqués « SIMULÉ » à côté du mode signé ; un compte écarté est compté, jamais tu.
L'observation de A ne se lit que sur 8765. Une valeur absente n'est jamais zéro.

**L'arrêt d'urgence de la simulation n'est pas lu par l'écran** : il vit dans un fichier et peut être armé. L'écran le
dit (« Non lu par cet écran »). Pour le savoir, à la racine de la copie du dépôt qui a lancé le service :

```powershell
uv run --no-sync traderia kill-switch status --simulation
```

L'option `--simulation` arrive avec le service simulé.

**« Sessions du service simulé »**, sur l'écran « Simulation » : une ligne par session écrite dans le journal d'audit
(compte `sim-sNN`, début, arrêt demandé, fin, nature de la fin, limites). « sans fin écrite » : la session est en cours
ou a été coupée, l'écran ne tranche pas. « Limites touchées pendant la session » garde aussi une limite levée depuis ;
« Limites encore actives à la fin » ne dit que celles de la fin, dont dépend sa nature. Des limites « inconnues » n'ont
pas été lues ; ce n'est pas « aucune ». « Aucune session écrite » : le journal a été lu et n'en contient pas.
« Journal illisible » : aucune session n'est affichée et la raison est dite ; arrêt, noter le message, ne rien modifier
dans la base.

Quand le service simulé tourne : après chaque fermeture de position, il peut se dire « Dégradé » pendant une dizaine
de secondes. Ce n'est pas une panne : la sortie reste due tant que deux lectures des positions, à 10 s au moins
d'écart, n'ont pas prouvé que la position n'existe plus, et aucune entrée ne part d'ici là. Si « Dégradé » dure,
l'écran n'en donne pas la cause : lire le journal du service simulé.

### Refus de l'API de simulation

Rien n'écoute. On ne modifie jamais une valeur pour passer un refus.

| Message `Refus : base de simulation refusée : …` | Suite |
| --- | --- |
| `hôte`, `port`, `base configurée` ou `sslmode` différent | `config/ops/api-sim.yaml` a été modifié : revenir à la version du dépôt |
| `lecture impossible (…)` | base arrêtée, ou droit de lire la révision absent : arrêt, noter le message |
| `base sans type SIMULATION`, `rôle de session différent`, `base connectée différente` | arrêt, noter le message |
| `révision du schéma différente de la tête du code` | la base n'est pas à la version du code : arrêt, noter le message ; aucune migration |
| `droits de tia_ui différents de la liste exacte (…)` | arrêt, noter le message ; aucun droit accordé |

L'API du propriétaire refuse le port 8766, réservé à l'API de simulation.

### Arrêter et reprendre

Arrêter l'interface (Ctrl+C) puis l'API (Ctrl+C), avant la base. On n'arrête que les programmes que l'on a lancés.
Fermer les programmes n'est pas un arrêt d'urgence.

L'API et l'interface sont en lecture seule et sans état ; les relancer ne modifie rien. Tant que l'API est absente,
l'écran écrit « API locale injoignable » et n'invente aucune valeur. La reprise est réussie quand l'en-tête nomme la
bonne API, que l'environnement est le bon et qu'une lecture récente s'affiche.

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

## Ce qui a été essayé, et ce qui ne l'a pas été (2026-12-18, 2026-12-19, puis 2026-12-20)

Démarrage réel, par le propriétaire, le 2026-12-20, depuis une copie de `main` :

- base en marche ; premier lancement de `api serve` refusé sur les droits de `tia_ui`, avec une base en révision
  `0009` ;
- sur autorisation écrite du propriétaire : sauvegarde, puis `db migrate` jusqu'à `0016`, sans refus de la 0010 ni de
  la 0013 ;
- `api serve` démarré (`base OPERATIONAL, rôle tia_ui, provenance XM_DEMO`) ; la vue d'ensemble lit l'API locale,
  sous le bandeau « Horloge non qualifiée » ;
- après la fusion de l'affichage D11, le bloc de `/system` lit le rapport d'observation existant : preuve d'exécution
  établie, empreintes concordantes, montant non disponible.

Essayé sur le poste de développement :

- `uv run --no-sync traderia api serve --help` : options et valeurs par défaut ci-dessus.
- `docker ps`, en lecture seule : `traderia-pg16` en marche, `healthy`, `127.0.0.1:5434->5432/tcp`.
- Le contrôle des droits de `tia_ui` au démarrage : prouvé par des tests sur un moteur factice et, en intégration
  continue, sur des bases jetables (à la tête, droit retiré, droit en trop, écriture accordée, base antérieure à la
  0012) ; jamais sur la base du poste.
- L'interface seule, sans API (`npx vite --mode operational`) : `/`, `/lab` et `/risk` affichent « API locale
  injoignable » section par section, l'environnement « Inconnu » et le bandeau d'horloge ; aucune valeur.
- Contrôle automatique `npm run check:browser:operational` : les mêmes écrans sans API, puis avec une API factice
  (réponses `SIMULATED` de `ui/scripts/api-sample.json`, servies par le contrôle lui-même et jamais par l'interface),
  avec les captures de référence de `demonstration-lecture-seule.md` (partie 2).

Non essayé, car c'est un geste du propriétaire :

- l'étape 2, secret et rôle `tia_ui` : elle n'a pas été nécessaire le 2026-12-20, le secret existait et le rôle était
  ouvert ;
- tout démarrage ou redémarrage de la base ou de Docker.
