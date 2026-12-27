# Service de contrôle simulé : préparer, démarrer, arrêter une session

Pour une session **simulée** seulement : base DEV-SIM, courtier factice, compte `sim-s01` à `sim-s99`. Rien ici ne
touche à XM, et aucun résultat n'y est mesuré. Code : `traderia.runtime.entry_point` et
`traderia.runtime.simulated_service`.

Rien ici n'autorise un lancement. Toute exécution se fait sur accord explicite du propriétaire, qui signe lui-même le
mandat de chaque session.

Les trois commandes prennent la session, et rien d'autre : ni la base, ni le courtier, ni le type de compte ne se
choisit.

```powershell
uv run traderia-runtime start --session config/ops/sessions/sim-s01.yaml
uv run traderia-runtime stop --session config/ops/sessions/sim-s01.yaml
uv run traderia-runtime constate --session config/ops/sessions/sim-s01.yaml
```

**Toutes les commandes de cette page se lancent depuis la racine de la même copie du dépôt.** La demande d'arrêt,
l'arrêt d'urgence et le calendrier vivent dans son dossier `state/simulation`. Lancées depuis une autre copie, elles
viseraient d'autres fichiers. `start`, `stop` et toute commande `kill-switch --simulation` affichent donc ce dossier en
entier : les chemins doivent être identiques d'une fenêtre à l'autre.

## Avant la première session

- DEV-SIM démarrée et migrée à la tête du code, comme pour le producteur (`producteur-simulation.md`, « Prérequis »).
  Les rôles `tia_control` et `tia_exec` ont aussi `SELECT` sur `public.alembic_version`.
- Le jeu de prix simulé en place, comme pour le producteur.
- La clé publique du propriétaire dans `config/keys`.
- L'arrêt d'urgence de la simulation initialisé, une seule fois :

  ```powershell
  uv run traderia kill-switch init --simulation
  ```

  Sans ce fichier, le service refuse de démarrer. Le service ne le crée jamais lui-même.

## Préparer une session

1. **Déclarer le compte.** Un fichier par session dans `config/ops/sessions`, au nom du compte, avec une seule ligne :
   `account_ref: sim-s02`. Un compte ne sert qu'une fois : pertes et résultats de l'ancien restent en base. **Ne jamais
   retirer un fichier de session, même d'une session finie** : son verrou ne serait plus lu, et un arrêt qui la nomme ne
   pourrait plus être levé tant que le fichier manque.
2. **Signer le mandat**, sur le poste du propriétaire. Il porte le nom de la session (`mandate_id: sim-s02`), vise ce
   seul compte et fixe un budget total de perte (`loss_budget.total_usd`). Modèle commenté :
   `config/ops/simulation-mandate.example.yaml`. Copié tel quel, il refuse le démarrage : ses dates sont à remplacer, et
   chacune de ses conditions est à relire par le propriétaire.

   ```powershell
   uv run traderia doc sign --simulation --type Mandate --in sim-s02.yaml --out sim-s02.signed.json --key C:\TraderIA-Secure\owner-2026.key.pem
   ```

   Plusieurs mandats peuvent être signés à l'avance. Une validité courte est conseillée : la session prévue, plus une
   marge.
3. **Enregistrer le mandat** dans DEV-SIM :

   ```powershell
   uv run traderia doc register-session --in sim-s02.signed.json
   ```

4. **Déclarer le calendrier** du jour dans `state/simulation/calendar.yaml` (`faits-simules.md`, « Calendrier »). Il
   vaut 24 heures. Sans lui, le service démarre, mais aucune entrée n'est acceptée.

**Après une limite atteinte, un arrêt d'urgence ou une fin non constatée**, un mandat signé d'avance ne suffit plus. Il
en faut un signé **et** enregistré après l'événement. L'ordre est toujours : constater, signer, enregistrer, démarrer.
Un arrêt d'urgence compte quelle que soit la session qu'il visait, même levé depuis.

Le registre refuse deux fois la même version d'un mandat. Pour une session dont le mandat attendait déjà, au choix :

- la **version 2** du même mandat : même fichier, avec `version: 2` et une ligne de plus, `supersedes_version: 1` ;
- la session suivante : un nouveau numéro, son fichier de session et son mandat, en version 1.

## Démarrer

1. Première fenêtre, le service :

   ```powershell
   uv run traderia-runtime start --session config/ops/sessions/sim-s02.yaml
   ```

2. Vérifier la ligne « Session sim-s02 commencée ».
3. Dans une autre fenêtre, le producteur (`producteur-simulation.md`).

Le marché simulé doit être ouvert : sans prix à jour, le démarrage est refusé. Il est fermé du vendredi au dimanche,
17:00 à New York (22:00 UTC en hiver, 21:00 en été), et à chaque trou du jeu de prix. Empêcher la mise en veille du
poste pendant toute la session : une veille est une coupure.

Le journal technique du service, une ligne JSON par événement, et ses messages simples vont d'abord dans un fichier :
`state/simulation/journaux/sim-s02-service.log`. La fenêtre les montre ensuite, sans jamais retenir le service : un
texte sélectionné ou une fenêtre figée ne le met plus en pause. Le producteur fait de même, dans
`sim-s02-producteur.log`.

- Une ligne que la fenêtre n'a pas pu montrer est dans le fichier. La fenêtre dit combien il lui en manque
  (« [écran] … »), et la dernière ligne du fichier le compte (`screen.lines_dropped`).
- Un nouveau démarrage écrit à la suite, après une ligne « ===== Démarrage : … ===== ».
- Une erreur imprévue donne son type et l'endroit du code, sans son texte ni la trace de Python.
- Fichier impossible à écrire, ou moins de 1 Go libre : le service ne prend plus aucune entrée, ses sorties continuent,
  la fenêtre dit « [journal] fichier non écrit » et l'écran « Services et intégrité » passe à « Dégradé ». Tout reprend
  dès que l'écriture reprend. Le producteur, lui, s'arrête. Dans le même état, un démarrage est refusé.
- **Ne jamais copier ce fichier tel quel hors du poste** : il porte le chemin complet du dossier, donc le nom du compte
  Windows. Il n'entre ni dans le dépôt, ni dans un compte rendu.
- Avant que la session soit connue (option oubliée, fichier de session refusé), le message ne va qu'à l'écran.
- `stop` et `constate` s'adressent à une personne : elles écrivent à l'écran seulement.

Ce qui compte reste en base : l'audit, les commandes, le registre et les transactions.

Un refus au démarrage donne toutes ses raisons à la fois. Rien n'a alors commencé.

| Raison donnée | Que faire |
| --- | --- |
| ce compte a déjà eu une session ; déjà une commande signée | prendre le numéro suivant, avec son mandat |
| numéro fictif déjà porté par un autre compte | prendre le numéro suivant |
| une session précédente n'a pas de fin constatée | le refus vient d'écrire cette fin : signer un nouveau mandat, l'enregistrer, relancer |
| nouvelle décision nécessaire | signer un nouveau mandat, l'enregistrer, relancer |
| aucun mandat signé pour cette session ; mandat expiré ou pas encore valide ; mandat d'une autre session | signer et enregistrer le bon mandat |
| arrêt d'urgence de la simulation absent ou illisible | absent : `kill-switch init --simulation` ; illisible : garder le fichier, prévenir la coordination |
| arrêt d'urgence non levé : les sessions qu'il vise | le lever (`arret-urgence.md`, « Simulation »), puis signer un nouveau mandat. Le verrou de **chaque** session déclarée compte, même si le journal n'en dit rien |
| demande d'arrêt déjà présente ou illisible | rien n'est consommé : ni le compte, ni le mandat. Vérifier d'où vient le fichier `sim-sNN.stop` (une base refaite sans son dossier, par exemple), le déplacer hors du dossier `state/simulation` de cette copie du dépôt, par exemple sur le Bureau, sans le supprimer, puis relancer. S'il ne se déplace pas, prévenir la coordination |
| registre non ouvert | le plus souvent, aucun prix à jour : marché simulé fermé, ou trou dans le jeu. Relancer à l'ouverture ; le même mandat sert |
| portée de simulation refusée | la base n'est pas DEV-SIM à la bonne révision, ou un droit de lecture manque : prévenir la coordination, ne rien contourner |
| journal des commandes abîmé | la base répond, la relancer ne sert à rien : prévenir la coordination, ne rien réparer |
| base de simulation indisponible | relancer la base, puis la même commande : elle dit si une session avait commencé |
| heure antérieure à un fait déjà enregistré | corriger l'horloge du poste ou de la base ; ne pas contourner |
| une session simulée est déjà en cours sur cette base | elle tourne encore : l'arrêter normalement. Si elle vient d'être coupée, attendre la fin de l'ancien programme, puis constater |

## Arrêter

**L'arrêt normal est `traderia-runtime stop --session FICHIER` dans une seconde fenêtre. Jamais Ctrl+C, ni la fermeture
de la console.**

1. Arrêter d'abord le producteur, par Ctrl+C dans **sa** fenêtre.
2. Dans une seconde fenêtre :

   ```powershell
   uv run traderia-runtime stop --session config/ops/sessions/sim-s02.yaml
   ```

3. La commande demande une confirmation. Taper le nom de la session, puis Entrée :

   ```text
   L'arrêt de sim-s02 est définitif : ses positions se ferment et elle ne reprend pas.
   Pour confirmer, tapez sim-s02:
   ```

   Toute autre réponse, une ligne vide ou Ctrl+C n'écrit rien : « Refus : arrêt non confirmé : aucune demande n'est
   écrite ». Aucune option ne saute cette question. L'arrêt d'urgence, lui, ne demande jamais rien.
4. Attendre la ligne de fin dans la première fenêtre, sous cinq minutes (`stop_wait_seconds`).

Dès la demande, plus aucune entrée ne part. Les positions se ferment par des commandes signées, puis la session finit.
La commande refuse une session qui n'est pas celle en cours. Un fichier de demande illisible vaut demande d'arrêt.

| Ligne de fin | Sens | Session suivante |
| --- | --- | --- |
| session finie | plus rien d'ouvert, aucune règle encore active | un mandat signé d'avance suffit |
| session finie sur une limite | plus rien d'ouvert, mais une règle du registre interdit encore toute entrée | nouveau mandat |
| fin non constatée | une position, un ordre ou une issue inconnue reste, ou n'a pas pu être lu | nouveau mandat |

Deux lignes suivent :

- **« Limites touchées pendant la session »** : les règles du registre qui ont interdit une entrée à un moment, même
  levées depuis. Elles informent, sans rien changer à la session suivante. « inconnues » : registre non suivi (un
  passage manqué, une veille de plus d'une à deux minutes) ou base illisible. Ce n'est jamais « aucune ». Celles
  d'une session coupée le restent toujours.
- **« Limites encore actives à la fin »** : celles qui l'interdisent encore. Elles seules font une fin sur une limite.
  « non établies » accompagne une fin non constatée.

Les règles : plancher de capital, budget de perte, trades du jour, pause après pertes, risque ouvert. Les trois qui
suivent le prix (plancher, budget, risque ouvert) se jugent une fois par passage, toutes les deux secondes : un prix
venu et reparti entre deux passages n'est pas vu. Une entrée refusée pour une autre raison n'y figure pas : risque
restant trop petit pour le volume minimal (`risk.sizing.below_min_volume`), ou nombre de positions atteint
(`risk.ledger.max_positions`), par exemple.

**Après une coupure** (Ctrl+C, console fermée, veille, panne), les positions simulées ont disparu avec le programme.
Constater la fin :

```powershell
uv run traderia-runtime constate --session config/ops/sessions/sim-s02.yaml
```

## Codes de sortie

| Code | Sens | Que faire |
| --- | --- | --- |
| 0 | fait ; pour `start`, session finie | rien |
| 1 | « Refus » : rien n'a commencé ; seule la fin manquante d'une session précédente a pu être écrite | lire la raison |
| 2 | fin non constatée, ou erreur **après** un début ou une demande | lire le message : il dit ce qui est fait et ce qui reste à faire |

Si la base tombe pendant une commande, relancer la même commande : elle dit où en sont les choses. Une demande d'arrêt
déjà enregistrée reste enregistrée ; le message le dit.

## Pendant la session

- **Écran dégradé une dizaine de secondes après une fermeture** : c'est normal (`boucle-simulee.md`).
- **Arrêter les entrées sans finir la session** : l'arrêt d'urgence de la simulation (`arret-urgence.md`, « Simulation
  »).
- **Issue inconnue** : le service cherche la trace de la commande chez le courtier factice. S'il la trouve, il la
  règle. Sinon elle reste inconnue, retient toute entrée, et la fin sera non constatée. Ne rien renvoyer à la main.
- **Fermeture refusée dont le refus n'a pas pu s'écrire** : elle devient une issue inconnue, car rien ne prouve le
  refus. Au journal : `simulated_steps.sending_interrupted` une fois, puis à chaque passage
  `runtime.exit_advice_alert` avec `RECONCILE`. La position reste ouverte et aucune autre fermeture n'est signée : la
  fin sera non constatée.
- **Base lente, ou verrou tenu par un autre programme** : le service attend au plus 5 secondes un verrou, et au plus
  10 secondes une instruction. Au-delà, l'opération compte comme échouée, jamais comme faite : une entrée ne part pas,
  une sortie reste due, une issue non écrite se relit chez le courtier factice. Le passage suivant réessaie. Une
  commande déjà signée qui n'a pas pu partir attend son expiration, 30 secondes, avant qu'une autre fermeture soit
  signée. Si ces échecs se répètent, vérifier la base. Aucun autre programme n'a ces limites.
- **Entrées retenues alors que l'état affiché est `running`** : deux causes que l'état affiché ne montre pas.
  `runtime.integrity_unknown` : la vérification de la base n'a pas abouti, délai compris ; aucune entrée jusqu'à la
  suivante, 600 secondes plus tard. Le journal donne le code de la base (`sqlstate`), jamais son texte ; un code qui
  revient à chaque vérification est un défaut à corriger, pas une panne passagère.
  `order_command_issue_audit_failed` : l'entrée est signée mais n'a pas pu être auditée ; elle ne part pas et expire.
  Les sorties partent dans les deux cas.
- **Verrou perdu** (`Fin à constater`) : un autre processus a pris la base, ou la lecture du verrou a échoué, délai
  compris (`simulation_lock.unreadable`). Dans le doute, le service n'écrit plus rien, pas même son état « arrêté ».

### Fermetures qui attendent, numéros de position

Lignes du journal technique. Aucune ne retient ni ne presse une sortie.

| Événement | Niveau | Sens | À faire |
| --- | --- | --- | --- |
| `exit_alert.overdue` | critique | une fermeture est due depuis 60 secondes ou plus ; redit toutes les 5 minutes, avec `cause` | lire la cause : base, courtier, marché fermé, fermeture précédente sans issue, doute sur la position |
| `exit_alert.sent` | avertissement | cette fermeture vient de partir ; l'alerte reste ouverte | attendre `cleared` : partie ne veut pas dire exécutée |
| `exit_alert.cleared` | avertissement | la position a disparu | rien |
| `exit_alert.watching` | information | toutes les 60 secondes, même quand rien n'attend | son silence, `book_read` faux ou `exits_decided` faux est une alerte |
| `outcome_report.number_missing` | critique | le courtier annonce une exécution sans numéro d'ordre : issue inconnue, puis relue | rien, sauf si l'issue reste inconnue |
| `outcome_report.number_refused` | critique | ce numéro est déjà à une autre entrée, ou l'entrée en a déjà un autre ; l'issue s'écrit seule | prévenir la coordination ; ne rien corriger à la main |
| `outcome_report.not_written` | critique | la base refuse l'issue d'une entrée et son numéro, ou ne répond pas : les entrées restent fermées, et chaque passage réessaie ; redit toutes les 5 minutes tant que l'écriture échoue. Le numéro et l'état annoncés par le courtier sont dans la ligne | si elle revient, vérifier la base ; ne rien corriger à la main |
| `outcome_report.written_at_last` | avertissement | l'issue est enfin écrite ; `outcome_report.number_refused` dit si le numéro manque. Cette fin ne se dit pas après un redémarrage, ni si une écriture restée sans réponse avait tenu | rien |
| `outcome_report.malformed` | critique | le compte rendu ne peut pas se former ; l'issue n'attend pas pour toujours | prévenir la coordination |
| `runtime.exit_target_ambiguous` | critique | deux positions répondent aux numéros d'une même sortie : rien n'est signé | regarder les positions ; ne rien renvoyer à la main |
| `runtime.position_origin_unread` | avertissement | la provenance d'une position n'a pas pu se relire : elle reste possible | rien, sauf si cela dure |
| `simulation_settling.one_failed` | erreur | une commande n'a pas pu se régler ; les autres le sont, et le passage suivant réessaie | vérifier la base si cela se répète |

Une position se reconnaît à ses **deux numéros**, son ticket et son identifiant. Si le courtier change son ticket, une
fermeture déjà partie la retient encore, et aucune seconde ne part tant que la première n'a pas d'issue. L'identifiant
est le numéro de l'ordre d'ouverture : il s'écrit dans la même transaction que l'issue de l'entrée. Quand cette écriture
échoue, seules les entrées attendent (`gateway.entries_held`) ; les sorties continuent.

## Limites

- **Le gardien n'est pas demandé.** Le courtier factice n'a pas de terminal, et ses positions disparaissent avec le
  programme. Le service l'écrit au démarrage et dans l'événement de début de session. Une session simulée ne prouve rien
  sur le gardien.
- **La simulation n'exerce pas l'exécution « au marché ».** Le courtier factice travaille en exécution instantanée : il
  refuse un prix qui s'est éloigné de plus que l'écart signé. En exécution « au marché », le courtier donne son prix,
  sans plafond. Une session simulée ne prouve donc rien sur ce mode, ni sur les prix que XM donnera. Le service lit le
  prix et envoie dans le même passage : ce refus ne se produit pas de lui-même en session.
- **Entrées au marché seulement.** Une intention avec un ordre en attente est refusée. S'il restait malgré tout un ordre
  en attente à la fin, elle serait « non constatée ».
- **La clé des commandes ne vit qu'en mémoire.** Elle est neuve à chaque démarrage et jamais écrite. Aucune commande
  d'une session passée ne peut donc repartir. Son identifiant et l'empreinte de chaque commande restent en base.
- **Un journal d'arrêt d'urgence copié à la main n'est pas reconnu comme tel.** Le service refuse un journal qui nomme
  un compte autre que `sim-s01` à `sim-s99`. Un journal du poste dont aucun arrêt ne nomme de compte passerait pour
  celui de la simulation. Ne jamais copier un fichier d'un dossier d'état vers l'autre.
- Les mises en garde de `boucle-simulee.md` et de `faits-simules.md` valent aussi.
