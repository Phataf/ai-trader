# Journal des modifications

## [Non publié] — 2026-12-24, réconciliation d'un ordre exécuté en partie

- Passerelle : après une réponse perdue, une commande n'est plus réglée tant que le volume que l'ordre dit exécuté n'est
  pas celui des transactions lues. Avant, un ordre annulé après une exécution partielle, dont la transaction tardait,
  passait pour « rien exécuté ». La commande reste `UNKNOWN` : les entrées attendent, les sorties partent. Aucun contrat
  ni migration.

## [Non publié] — 2026-12-23, heure du serveur

- L'heure d'un compte déclaré à l'heure du serveur ne se convertit en UTC que dans une période confirmée par deux
  mesures concordantes. Hors de cette période, ou si elle reste ambiguë, elle est refusée, jamais devinée.
- La convention horaire d'un compte se déclare ; elle n'a plus de valeur par défaut. Un compte à l'heure du serveur,
  sans mesure, ne rend ni heure, ni prix, ni état, ni historique. Aucun compte XM n'a encore de convertisseur branché.
- La convention UTC est réservée à la simulation : toute autre source est refusée sous cette
  convention, même après une mesure nulle.
- Service simulé : il vérifie au démarrage que sa source est bien simulée, avant toute conversion.
- La collecte lit les parties dont l'heure est sûre et nomme les autres dans son compte rendu (`time_refused`). Une
  heure refusée sur un flux n'arrête plus les autres.
- Documentation : une commande d'essai sur terminal nomme toujours le fichier que le propriétaire a accordé.
- Aucun contrat figé, aucune migration, aucune limite ne change.

## [Non publié] — 2026-12-23, journal des appels aux modèles : un échec d'écriture ne passe plus

- Passerelle de modèles : PostgreSQL sait désormais écrire le journal des appels et des coûts (aucune migration). Aucun
  service ne l'utilise encore, et aucun appel à un fournisseur n'est fait.
- Si une écriture échoue (journal, coût, ou régularisation au grand livre), la passerelle se ferme : la réponse est un
  statut, jamais une exception, et n'est pas rendue au demandeur ; le montant réservé ou inscrit reste compté ; plus
  aucun appel ne part avant un redémarrage. Un appel déjà parti ne se rappelle pas. Ce verrou est en mémoire : il ne
  survit pas au redémarrage. Un échec de réservation n'est pas encore couvert.

## [Non publié] — 2026-12-23, un symbole au mode de swap 0 s'explore avec un débit supposé

- Laboratoire : la voie à coûts déclarés accepte un symbole dont le mode de swap est 0. Le coût de nuit y est inconnu, pas
  nul : un débit des deux côtés, au moins aussi lourd que la pire valeur lue, avec la mention « déclaré, non mesuré ». Les
  rapports en texte le disent ; le fichier exploratoire refuse ce mode. La voie mesurée aussi. Aucun contrat ni migration.

## [Non publié] — 2026-12-23, plusieurs hypothèses de coûts dans un même rapport

- Laboratoire : un rapport exploratoire compare le même backtest sous trois hypothèses de coûts au moins, une référence et
  des hypothèses plus défavorables. Chaque hypothèse est une expérience préenregistrée. Chaque coût porte la mention
  « déclaré, non mesuré », et aucune hypothèse n'admet une stratégie. Aucun contrat ni migration.

## [Non publié] — 2026-12-24, l'heure de fermeture d'une position simulée

- Interface : l'écran « Simulation » donne l'heure de fermeture de chaque position, à la seconde. « — » pour une
  position ouverte, « aucune fermeture écrite » pour une position perdue ou non confirmée, « non lu » sinon. La cause de
  la fermeture n'est pas encore affichée. Aucun contrat ni migration.

## [Non publié] — 2026-12-24, règle H1 2.0.0 : serveur à l'heure d'Europe de l'Est

- Importeur HISTO-XM (adaptateur 1.4.0) : deux bases horaires déclarables, New York + 7 h et Europe de l'Est
  (`--server-eastern-europe`), jamais choisies par le programme. Sur chaque base, toute barre hors des heures du marché
  et toute ouverture décalée sont des fautes ; les trois autres bases doivent échouer ; un contrôle d'activité, sur le
  seul nombre de ticks, doit conclure pour la base déclarée. Décision 10 du propriétaire : code et essais ; aucun jeu
  réel n'a été contrôlé avec cette règle. Aucun contrat ni migration.

## [Non publié] — 2026-12-23, un écran figé ne retient plus le service simulé

- Service simulé et producteur : chaque ligne va dans un fichier (`state/simulation/journaux`), puis à l'écran par un
  fil à part. Un texte sélectionné dans la fenêtre ne met plus le programme en pause. Les lignes que l'écran n'a pas
  montrées sont comptées. Une erreur imprévue donne son type et l'endroit, sans la trace de Python. Aucun contrat ni
  migration.
- Journal impossible à écrire, ou moins de 1 Go libre : plus aucune entrée, sorties libres, battement dégradé.
- Passerelle : le motif d'une commande refusée avant l'envoi garde son code fixe, par exemple `QUOTE_STALE`, sans texte ni
  valeur.

## [Non publié] — 2026-12-24, preuve d'audit des entrées

- Contrôle : une ouverture ne part que si son événement d'audit et son issue sont écrits. Une intention refusée, non
  jugée ou perdue garde aussi une trace. Tant qu'une issue manque, les entrées du compte attendent, même après un
  redémarrage. Les fermetures n'attendent jamais cette preuve.
- Base : la migration `0020` crée `tia.entry_outcomes` et `tia.record_entry_outcome`, et ajoute deux conditions à
  `tia.move_command`. Elle ne s'applique qu'aux bases jetables de la CI. Le service exige une base à la révision du
  code : une session lancée depuis cette version demande donc une base en `0020`.
- Limites : une coupure totale de moins de 2 secondes peut ne pas arrêter le service. Après 30 secondes de coupure
  partielle, la première fermeture peut attendre jusqu'à 42 secondes.

## [Non publié] — 2026-12-22, rapport exploratoire sur barres XM

- Laboratoire : le rapport exploratoire en fichier accepte les barres `XM_DEMO` de la voie à coûts déclarés (format
  `2.0.0`), avec ses trois mentions. Sous 30 trades dans un scénario ou un tiers, tous les montants sont retenus. Le
  format `1.0.0` ne change pas. Aucun contrat ni migration.
- Laboratoire : les textes du rapport exploratoire et de la porte 2 suivent la même limite de 30 trades sur toute barre
  XM, et portent les mentions des coûts déclarés.

## [Non publié] — 2026-12-22, exploration de barres XM à coûts déclarés

- Laboratoire : une exploration sur des barres `XM_DEMO` peut tourner avec des coûts tous « déclarés, non mesurés », si
  elle le demande explicitement. Aucun coût n'y est nul ; un swap inconnu est un débit. Le résultat est non admissible
  et ne tient jamais la porte 2. Sans cette demande, le refus d'avant ne change pas. Aucun contrat ni migration.

## [Non publié] — 2026-12-23, essais de démo sur accord distinct

- Documentation : `CLAUDE.md`, `docs/TESTING.md` et deux pages du runbook ne donnent plus de commande qui lance tous les
  essais de démo. Chaque essai demande un accord distinct du propriétaire. Avancement et prochaines étapes à jour.

## [Non publié] — 2026-12-23, des libellés qui ne disent que ce qui est établi

- Interface : un refus se dit « refusé » sans nommer le courtier, le résumé de la chaîne distingue « non exécuté »,
  « issue incertaine » et « non établi », et la page Risques ne dit plus positions et trades non lus quand ils sont comptés.

## [Non publié] — 2026-12-23, boucle d'observation : ligne de l'API

- Observation : la ligne de l'interpréteur de base de `traderia api serve` porte deux espaces après son exécutable.
  La liste fermée des processus tolérés l'attend désormais ainsi, sans normaliser les espaces. Le constat
  `h-obs-1.local.json` se refait depuis le runbook. Aucun code Python, aucun contrat, aucune migration.

## [Non publié] — 2026-12-23, une base restaurée garde ses réglages

- Sauvegardes : `traderia db restore` pose dans la base neuve les réglages attachés à l'ancienne (délais des rôles,
  lecture seule par défaut de l'écran), lus dans la copie, avant les données. Un réglage non compris fait refuser la
  restauration ; aucune base n'est alors créée. Aucun contrat ni migration.

## [Non publié] — 2026-12-23, les positions perdues avec une session simulée sont dites perdues

- Une position sans fermeture écrite d'une session finie est « perdue avec la session », jamais « ouverte », « fermée »
  ni comptée zéro ; sans fin écrite ni service de contrôle en ordre, « état non confirmé ».
- L'écran « Simulation » donne par session le nombre minimal de positions perdues et la date du dernier relevé, et dit
  les commandes sans issue, les exécutions sans transaction et les relevés qui ne concordent pas.
- Base coupée : la chaîne simulée, les refus et la part des limites sont « indisponibles », plus « non déployés ».

## [Non publié] — 2026-12-23, les intentions perdues sont comptées

- Une intention perdue (échue sans issue prouvée, `entry_intent.lost` à l'audit) entre dans le nombre des refus non
  enregistrés, et l'écran « Incidents » en dit la part : une perte n'est pas présentée comme un refus.
- Tant que la base ne porte pas la table des issues d'entrée, l'écran dit que leur comptage est indisponible, jamais
  qu'il n'y en a aucune. L'API cherche la table au catalogue : aucun droit nouveau, elle démarre aussi sans elle.

## [Non publié] — 2026-12-22, « aucun arrêt d'urgence » seulement quand le service de contrôle le confirme

- Une ligne « aucun arrêt » en base n'est plus lue comme telle quand le service de contrôle ne bat plus, se déclare
  dégradé ou ne peut pas être lu : l'état est alors « Inconnue ». Un arrêt actif reste affiché, marqué « Périmée »
  quand le service ne le confirme plus.
- Les écrans montrent « Confirmé à » (niveau lu) ou « Dernier signe du service » (arrêt ancien). En simulation,
  « Inactif » n'apparaît qu'avec cette heure ; sans elle, « Non lu par cet écran ».
- La veille des notifications suit la même règle : elle n'annonce pas un réarmement qu'aucun service ne confirme.

## [Non publié] — 2026-12-22, ce que la liste des refus ne contient pas

- Écran « Incidents » en simulation : une phrase dit qu'une intention non jugée par le service n'est ni listée ni
  comptée parmi les refus, et qu'elle reste sans décision enregistrée sur la chaîne simulée. Le service ne l'écrit
  nulle part en base : son nombre n'est pas lisible.

## [Non publié] — 2026-12-22, rapport exploratoire en fichier

- Laboratoire : un résultat `SIMULATED` peut s'écrire en rapport exploratoire, en texte ou dans un fichier JSON par
  résultat (format `1.0.0`). Il ne porte aucun verdict et reste non admissible. Aucune commande ne l'écrit encore. Aucun
  contrat ni migration.

## [Non publié] — 2026-12-22, lancement d'un backtest sans prix à l'écran

- Laboratoire : `launch_backtest` lance une exploration et n'affiche que des agrégats, ou le seul nombre de trades s'il
  y en a moins de 30. Le reste va dans un dossier de sortie hors de tout dépôt. Données `SIMULATED` seulement ; aucune
  commande de la CLI ne l'appelle encore. Aucun contrat ni migration.

## [Non publié] — 2026-12-22, une interruption clôt l'exécution

- Laboratoire : un Ctrl-C ou une sortie du programme pendant un backtest ou un walk-forward laisse un résultat `ABORTED`
  au registre, avec le type seul. L'exposition reste comptée. Aucun contrat ni migration.

## [Non publié] — 2026-12-22, aucun prix dans un résultat interrompu

- Laboratoire : le résultat d'un backtest ou d'un walk-forward interrompu ne garde plus le texte de l'erreur, qui
  pouvait citer un prix. Il garde son type et la fonction où elle est survenue. L'erreur remonte entière à l'appelant,
  comme avant. Aucun contrat, aucun schéma, aucune migration.

## [Non publié] — 2026-12-22, import : un refus ne recopie plus ce qu'il a lu

- `traderia lab import-histo-xm` et les lecteurs de CSV nomment un fichier, une ligne ou un champ et un motif,
  jamais la valeur lue (barre, manifeste, licence). Avant, un CSV sans en-tête, un manifeste ou une licence fautifs
  pouvaient afficher des prix.
- Un CSV à l'en-tête non reconnu est un refus traité (ligne 1), plus une trace Python.
- Le constat `INVALID_ROW` du rapport de qualité ne cite plus les valeurs des lignes écartées.

## [Non publié] — 2026-12-22, copie en base de l'arrêt d'urgence (pas encore branchée)

- `control/kill_switch_copy_pg.py` recopie l'arrêt local dans `tia.kill_switch_commands` et `tia.kill_switch_states`,
  tables déjà présentes : aucune migration. L'arrêt local reste la seule source ; la copie ne le pose, ne le lève ni
  ne le retarde.
- Une ligne d'état ne s'ajoute que si le niveau change. Au moindre doute, « aucun arrêt » n'est jamais écrit.
- `confirmed(compte)` rend l'arrêt « tout fermer » dont la copie est relue identique en base : ce sera la seule source
  d'une fermeture `KILL_SWITCH`.
- Aucun service ne l'appelle encore : les écrans doivent d'abord savoir dire qu'une ligne est ancienne.

## [Non publié] — 2026-12-22, écrans de la chaîne simulée (migration 0019)

- Migration `0019` : sept vues de lecture sur les tables de la simulation, sans texte libre ni identité ; `tia_ui` les
  lit sur une base `SIMULATION` seulement. La liste des droits de l'API du propriétaire (port 8765) est inchangée.
- `traderia api serve-sim` lit la chaîne simulée : « Simulation » (intentions, décisions, commandes, issues,
  positions), « Incidents » (refus) et « Risques » (positions ouvertes et ouvertures du jour). Une valeur non lue
  s'affiche « non lu » ou « inconnu », jamais zéro ; les montants portent « SIMULÉ ».
- Non lus à cette version : signature, prix et volume d'exécution, code du courtier, glissement, ticket, résultat en R
  et blocages durables du service simulé.
- `traderia api serve --simulation` refuse une base à la tête `0019` : utiliser `serve-sim`.
- API : nouveau champ `unrecorded_refusals` ; plusieurs champs de la chaîne simulée deviennent nullables.

## [Non publié] — 2026-12-22, décisions d'une intention refusée enregistrées

- Quand l'assemblage refuse une intention, l'émetteur enregistre aussi ses deux décisions (risque et conformité),
  ensemble et sans commande. Jusqu'ici le refus n'était que dans le journal d'audit : la règle qui avait refusé ne se
  relisait pas en base.
- C'est au mieux, comme l'audit : un échec est journalisé (`order_command_refused_decisions_not_stored`) et le refus
  reste un refus. Rien n'est enregistré sous une intention absente, modifiée ou déjà commandée.
- Une décision sans commande ne consomme rien et ne compte ni au registre ni dans les trades du jour. Aucun contrat,
  aucune migration, aucune limite ne change. Les refus déjà passés ne sont pas repris.

## [Non publié] — 2026-12-22, vérification d'intégrité du service simulé

- **Défaut corrigé** : la recherche des tables cachées au rôle de contrôle pouvait échouer selon le plan choisi par
  PostgreSQL. La vérification n'aboutissait pas et toute entrée était refusée (`risk.integrity`). Les droits se
  demandent maintenant par numéro de colonne ; une réponse inconnue compte comme « cachée ».
- Le journal `runtime.integrity_unknown` donne le code de la base (`sqlstate`), jamais son texte.
- Sessions simulées `sim-s03` et `sim-s04` déclarées. Aucune migration, aucun contrat, aucun droit.

## [Non publié] — 2026-12-22, segment final scellé fermé et durée vérifiée

- Laboratoire : une confirmation sur des données de marché est refusée avant tout enregistrement, en séance comme seule.
  Aucune preuve de marché n'est définie pour le segment scellé : la lecture n'aurait rien pu confirmer et l'aurait
  consommé. Aucun paramètre ne lève ce refus.
- Sa durée minimale, 120 jours de trading, est vérifiée à l'enregistrement, puis dans les données avant l'exposition,
  sans lire un prix. Aucun contrat, aucun schéma ni aucune migration ne change.

## [Non publié] — 2026-12-22, contrôles d'import HISTO-XM (adaptateur 1.3.0)

- Laboratoire : sept contrôles (C1 à C7) avant l'import d'un jeu du compte de démo lu par HISTO-XM (séance de l'appel,
  dernière barre fermée et récente, ouverture des semaines, heure de cotation). Un jeu en défaut n'entre pas au
  catalogue ; aucun paramètre ne les contourne. Un jeu `SIMULATED` n'y est pas soumis et ses notes le disent. Un jeu du
  compte de démo importé avant la version 1.3.0 ne s'ouvre plus : le réimporter. Aucun contrat ni migration.
- CLI : `traderia lab import-histo-xm` importe un dossier de lecture au catalogue, avec un essai `--dry-run`.

## [Non publié] — 2026-12-22, sessions du service simulé à l'écran

- L'écran « Simulation » liste les sessions du service de contrôle simulé, lues dans le journal d'audit d'une base
  `SIMULATION` : nouvelle route `GET /api/v1/service-sessions`. Aucun droit, aucune requête et aucune migration de plus.
- Une session sans événement de fin est « sans fin écrite » ; un journal rompu, trop long, retenu ou illisible ne donne
  aucune session.
- La fin d'une session montre les limites touchées pendant la session, même levées depuis, à part de celles encore
  actives à la fin : champ `limits_touched`, « inconnues » distinct d'« aucune ». Un événement de fin sans ce champ ne
  se lit pas.
- La lecture des sessions est copiée dans `traderia.core.simulated_sessions`, que l'API peut importer.
- Sur une base `SIMULATION`, l'arrêt d'urgence n'est plus dit « non déployé » : « Non lu par cet écran », avec la
  commande qui le donne. Un arrêt enregistré en base reste montré. Hors simulation, rien ne change.
- Sur une base `SIMULATION`, le compte `sim-sNN` d'un mandat est listé, marqué « SIMULÉ » ; un compte écarté est compté.
  Deux champs de plus sur `/mandates` et `/risk` : `simulated_account_refs`, `withheld_account_refs`.

## [Non publié] — 2026-12-22, écrans en simulation : environnement et séances

- « Préférences » affiche l'environnement que l'API déclare, comme l'en-tête, au lieu de « Inconnu ».
- « AI Research Lab » distingue un dossier de séances non configuré ou absent, un dossier lu sans séance et un dossier
  illisible.
- Runbook de l'interface : l'onglet resté ouvert après un changement d'API, et « Dégradé » après une fermeture.

## [Non publié] — 2026-12-22, API de lecture de simulation sur 8766

- Nouvelle commande `traderia api serve-sim` : lecture de DEV-SIM seulement, sous `tia_ui`, sans mot de passe ni
  coffre ; toute différence d'hôte, de port, de base, de type, de rôle, de révision ou de droits est un refus nommé.
  L'API du propriétaire refuse désormais le port 8766, et rien d'autre. Aucune migration.
- Interface : `TRADERIA_UI_API_PORT` choisit 8765 (défaut) ou 8766 ; l'en-tête nomme l'API lue et un bandeau signale
  une base d'un type inattendu pour elle.

## [Non publié] — 2026-12-22, continuité à `336afa2`

- Documentation : état au 22/12 (n°166 à n°182), décisions du propriétaire du 21/12 à 20:08 et du 22/12 à 00:30, cibles
  du 26 et du 28 décembre, règle sur le compte réel. Nouveau runbook `docs/runbook/demarrage-arret-reprise.md`, partie
  générale. Index des ADR : état de l'ADR 0043. Aucun code, aucun test, aucune migration.
- Contrôle : lectures de positions vers le carnet des sorties (n°169), signataire des sorties (n°171), journal durable
  des commandes (migration 0018, n°175), passerelle d'un compte fermée quand son journal n'est pas sûr (n°181), trace de
  bout en bout dans les bancs (n°178). Rien n'est branché.
- Lectures MT5 : verrou exclusif par session Windows (n°172) ; entrée d'exemple `xm-demo-r` (n°173) ; constats de D12
  (n°179).
- Stratégies : producteur en simulation (n°176), marché simulé rejoué à l'heure réelle et refus d'un démarrage
  incomplet (n°180). Il ne démarre pas encore : la série D1 manque.
- Laboratoire : évaluation de la porte 2 (n°168), test de fraîcheur de la tendance journalière (n°170).
- Interface : écrans Simulation, Résultats exploratoires et Incidents, sans source branchée (n°174).
- Tests : bancs PowerShell insensibles à la réutilisation d'un PID par Windows (n°182).

## [Non publié] — 2026-12-21, fichiers compagnons d'un jeu de données (ADR 0053, option B)

- Contrat `DatasetDescriptor` en version 2 : champ `companion_files`, facultatif, écrit même vide, sous la seule racine
  `server_times/`. Il entre dans `content_sha256` (`dataset_content_digest(files, companions=())`, lignes préfixées
  `companion:`) et reste hors de `row_count` ; sans compagnon, l'empreinte est celle d'avant. `catalog.verify` contrôle
  `server_times/`. L'importateur HISTO-XM y inscrit le fichier des heures brutes et n'en copie plus l'empreinte dans
  les notes. Un jeu importé avant ce changement n'est plus ouvert et se réimporte. Schéma exporté, contrats de
  l'interface régénérés. Aucune migration.

## [Non publié] — 2026-12-21, continuité à `b1b27ac`

- Documentation : état au 21/12 (n°147 et n°149 à n°165), décisions du propriétaire du 21/12, cible du 26 décembre et
  ses six résultats. Aucun code, aucun test, aucune migration.
- Contrôle : journal durable des sorties sur PostgreSQL (migration 0017, n°158) ; le registre compte encore sous un
  mandat expiré, sans rouvrir les entrées (n°149) ; lecteurs de faits pour la racine de composition (n°161) ; contrôle
  d'entrée du gardien sur les bancs FakeBroker (n°164).
- Observation de A : lanceur D11 tel qu'exécuté (n°151), boucle périodique et ses corrections (n°155, n°156, n°159),
  lecture unique D12 (n°157). Code seul : ni la boucle ni D12 n'ont été lancées.
- Interface : observation périodique dans `/system` (n°153), écran « Comptes et verrous » (n°160), arrêt d'urgence
  « Non déployée » quand aucun état n'existe (n°165), démarrage sur une base antérieure à la 0012 (n°150).
- Laboratoire : un objectif n'est exécuté qu'un pas au-delà du cours visé (moteur 1.3.0, n°152) ; importateur commun et
  voie HISTO-XM avec garde H1 (n°162) ; générateur simulé 1.1.0 (n°163). ADR 0046, amendement 1 (n°154).

## [Non publié] — 2026-12-20, continuité à `bc43a23`

- Documentation : état au 20/12 (`main` = `bc43a23`, n°137 à n°143 fusionnées) ; première lecture XM réussie (D11,
  quatre niveaux) et H-XM-PYTHON-API-KEY vérifiée sur A connecté, dans une nouvelle section de constats de
  `docs/runbook/xm-facts.md`, avec l'avertissement « outdated server build » consigné sans conclusion ; ADR 0048
  acceptée et ajoutée à l'index ; décision MANDAT-EXPIRÉ pas encore appliquée à son point d'usage ; droits de
  `tia_ui` au niveau du schéma `public` et de la base à vérifier ; décisions du propriétaire du 19/12 (18:22,
  reposté à 20:08) consignées dans `docs/PROGRESS.md`. Aucun code, aucun test, aucune migration.
- Documentation : décisions du propriétaire du 20/12 consignées ; démarrage réel de l'interface sur le poste, après
  sauvegarde et migration de la base locale jusqu'à 0016 sur autorisation écrite du propriétaire.

## [Non publié] — 2026-12-20, calendrier officiel intérimaire EURUSD (ADR 0046, piste 2)

- Contrats `ScheduledRelease`, `ScheduledReleaseList` et `CalendarVerification` en version 1 ; `SignedEnvelope` passe
  en version 3 pour admettre le type `CalendarVerification`, format signé inchangé : rien n'est à resigner. Producteur
  `collect/calendar` : il lit la liste saisie par le propriétaire, la table d'importance v1 et la vérification
  quotidienne signée ; dans chaque cas de refus (14 motifs typés), aucune capture n'est produite, donc toute entrée est
  refusée. Aucun accès réseau. Dépendance `tzdata==2026.6` épinglée (conversion identique sous Windows et Linux).
  Aucune liste réelle n'est livrée. Runbook `docs/runbook/calendrier.md` ; hypothèses H-C5-CAL-SCOPE, -RIGHTS et -TZ.
  AC1-23 reste « intérimaire, piste 2 », jamais « qualifié ». Aucune migration.

## [Non publié] — 2026-12-19, continuité à `89a0d04`

- Documentation : état au 19/12 à 08:20 UTC (`main` = `89a0d04`, n°130 à n°133 fusionnées). Le contrôle des droits
  de `tia_ui` au démarrage n'a été prouvé que par la CI. D'ici la correction du runbook, l'interface démarre depuis une
  copie de `main` distincte de l'arbre de D11. Effets des n°132 et n°133 sur le laboratoire ; chantier 1 injoignable.
  `docs/runbook/xm-facts.md` reçoit l'hypothèse H-XM-LIMIT-TICK, non vérifiée. Aucun code, aucun contrat, aucune
  migration.

## [Non publié] — 2026-12-19, continuité

- Documentation : état au 19/12 à 04:30 UTC (`main` = `2a4bd0e`, n°124 à n°129 fusionnées), décisions du propriétaire
  du 19/12 à 04:07 UTC (dossier AppData de N2-e propre à cette instance, accord de principe sur la fiche D11, option (a)
  hors couverture à titre provisoire), priorités opérationnelles (première lecture du compte A, interface locale,
  sauvegarde). `docs/runbook/xm-facts.md` précise que le nom du dossier AppData est propre à chaque installation.
  Aucun code, aucun contrat, aucune migration.

## [Non publié] — 2026-12-18, continuité

- Documentation : état au 18/12 à 21:10 UTC (`main` = `1ad1c4b`), décisions du propriétaire du 18/12 à 16:52 UTC,
  résultat de la séance N2-e. Faits établis sur une instance MT5 portable vierge dans `docs/runbook/xm-facts.md` (clé
  `Api` de `[Experts]`, dossier AppData en mode portable, isolation réseau, arrêt des blocs PowerShell) et hypothèse
  nommée H-XM-PYTHON-API-KEY. Aucun code, aucun contrat, aucune migration.

## [Non publié] — 2026-12-18, validation v2 du laboratoire

- Validation v2, incrément A (PR n°111) : en version 2, une exploration `MARKET` de `trend-breakout` ou
  `mean-reversion` n'est plus `SUPPORTED` sans les critères de rejet R1 à R7 ; un critère qui rejette donne
  `NOT_SUPPORTED`, un rapport absent ou une autre stratégie `INCONCLUSIVE`. Le walk-forward produit le rapport des
  critères. Le témoin aléatoire de R7 se déclare, en solution intérimaire, dans une ligne de `failure_criteria` au
  format fermé. Les décisions ne deviennent que plus strictes ; aucun contrat figé, aucune migration.
- Validation v2, incrément B : séance du segment final scellé (`run_sealed_session`) : admission avant toute lecture
  (exploration `SUPPORTED` de la même stratégie, une finaliste par famille, une graine de séance), lectures exposées
  sous un même lot (`batch_id`), jugement de Holm et R8. Toute confirmation v2 reste `INCONCLUSIVE` (« R7 :
  déclaration du témoin non structurée ») tant que l'ADR 0047 n'est pas adoptée. Limite nommée : le registre ne
  refuse pas la réutilisation d'un lot existant. Aucun contrat figé, aucune migration.
- Garde applicative contre la réutilisation d'un lot d'exposition (texte du propriétaire du 2026-12-18 à 07:10),
  dans le code des registres du laboratoire, et non une contrainte d'intégrité de la base : un lot est « déjà
  employé » dès qu'une exposition le porte, et toute exposition ultérieure sous ce lot est refusée ; une séance
  consigne toutes ses expositions en un seul appel (`record_session_exposures`), avant toute lecture ; une exposition
  isolée n'ouvre jamais de lot. Avec `PgLabRegistry`, la vérification et les insertions se font dans une seule
  transaction, sous le verrou consultatif existant. Limite nommée : une écriture SQL directe n'est pas arrêtée ; le
  renfort en base demande une migration, après D11, sur demande distincte. Aucune migration ; le verrou R7 ne change
  pas.
- Inventaire des écrivains de `lab.data_exposures` (texte du propriétaire du 2026-12-18) : un test fige les modules
  qui nomment la table, le seul écrivain (`lab/registry/store.py`) et ses deux méthodes d'écriture, chacune derrière
  la garde applicative ; un nouvel écrivain échoue jusqu'à sa relecture.
- ADR 0047, code : contrat figé `RandomWitnessDeclaration` (version 1) et champ facultatif
  `ExperimentSpec.random_witness` ; `ExperimentSpec` passe en version 2. Absent, le champ est omis de toute forme
  sérialisée : `spec_sha256` et `payload_sha256` d'une spécification existante sont inchangés (valeurs épinglées).
  Schémas `ExperimentSpec` et `RandomWitnessDeclaration` exportés. R7 se lit sur le champ, sur la ligne de
  `failure_criteria` ou sur les deux concordantes ; la décision d'exploration consigne la forme lue. Le verrou des
  décisions scellées (`R7_UNSTRUCTURED`) reste en place. Aucune migration.
- Levée du verrou R7 des décisions scellées (ADR 0047 § 5) : une finaliste n'entre dans la séance du segment scellé
  que si sa décision d'exploration a jugé R7 sur la forme structurée du témoin (forme consignée
  `witness_declaration` et relecture de la spécification d'exploration, toutes deux `random_witness`) ; sinon la
  séance est refusée avant toute exposition, et le segment n'est pas consommé. Pour une finaliste admise, la décision
  suit le verdict de la séance (`NOT_SUPPORTED` par R8 ou Holm, `INCONCLUSIVE` sous 30 trades) ; un verdict
  `SUPPORTED` passe par les refus de marché. Limite nommée : aucune preuve de marché n'est encore définie pour le
  segment scellé, donc aucune décision scellée n'est `SUPPORTED` (« preuves de marché absentes ») ; ces preuves
  feront l'objet d'une demande distincte. Sans la forme admise, `decide(..., sealed=...)` garde le verrou
  (`R7_UNSTRUCTURED`). Aucune décision consignée n'est réécrite ; aucun contrat, schéma ni migration.

## [Non publié] — 2026-12-15, prompt V21-r1

- PR n°67 (complément D12) et n°68 (continuité) fusionnées par le propriétaire ; `main` = `60182bd`, tête `0012`.
- Confirmation du propriétaire de 22:56 UTC consignée : E1, E2, E3 (voie A), E4, E5a à E5d et la conservation de
  `9af7a71` accordées ; D11 accordée, exécution suspendue jusqu'à la qualification des protections.
- Feuille de route vers le premier ordre technique en démo, dans `docs/NEXT_STEPS.md`.
- `trend-breakout` 1.1.0 : stop et objectif comptés depuis la cotation exécutable lue à la décision (demande pour un
  achat, offre pour une vente), et non plus depuis la clôture ; aucune entrée sans cotation à jour. Composants
  `range-stop` et `range-target` en `1.1.0` ; cotation du backtest = dernière clôture + spread du scénario ;
  `mean-reversion` inchangée (identifiants et empreinte de code modifiés seulement). Aucun contrôle modifié.
- Backtest : une cotation datée après l'instant de la décision lève `LookAheadError` (`MarketView.quote`). La
  stratégie ancrée sur l'exécution reste inchangée : elle refuse toujours une cotation antérieure à la clôture. Une
  limite est écrite pour l'appelant en direct : décider au premier tick reçu à la clôture ou après, en attendant au plus
  `quote_max_age_seconds`. Empreinte de code des stratégies modifiée (docstring de `MarketReader.quote`).
- `mean-reversion` : stop compté depuis la cotation exécutable lue à la décision (demande pour un achat, offre pour une
  vente), et non plus depuis la clôture ; objectif inchangé, à la moyenne lue à la décision, porté comme niveau absolu
  (`Proposal.target_price`). Aucune entrée sans cotation à jour, ni si la cotation a déjà atteint la moyenne.
  Composant `deviation-stop` en `1.1.0`, `mean-target` inchangé. Les sorties à −1,32 R attribuées dans la PR n°95 au
  biais d'ancrage viennent en fait du glissement au stop de la séance simulée (ticks espacés de 5 minutes). Aucun
  contrôle modifié.

## [Non publié] — 2026-12-15, prompt V20-r1

- PR n°58, n°59, n°66 et n°64 fusionnées par le propriétaire ; `main` = `449887a`, tête Alembic `0012`.
- Confirmation du propriétaire du 2026-12-15 à 20:40 UTC consignée : D11 (option A), D12, D13 et D13-b, D14 accordées ;
  D9 favorable, erratum ciblé à présenter.
- Registre des migrations : rang 2 garde du Lab (`0013`), rang 3 journal des lectures (D6), puis confidentialité,
  registre des dépenses d'IA, gestion 0039, familles du laboratoire.

## [Non publié] — 2026-12-15, prompt V19-r1

- PR n°63 (identité du processus du terminal) et n°65 (codes de retour du n°11) fusionnées par le propriétaire ;
  `main` = `b5e3ca2`, tête Alembic `0011`.
- Confirmation V19 du propriétaire (17:32 UTC) consignée mot pour mot : D1, D4, D5, D6, D7 et D8 accordées ; D9 en
  attente d'un addendum ; D10 fermée ; D2, D3, D11, D12 et D13 ouvertes.
- Demande de feu vert de la première observation du compte A préparée par la coordination (hors dépôt).

## [Non publié] — 2026-12-15, prompt V18-r2

- Confirmation V17 du propriétaire consignée mot pour mot (« Oui » de 15:12 UTC, lecture confirmée à 15:46 UTC) :
  V17-a, b, c, d, f, g, i, j, k et l accordées ; V17-e et V17-h à préciser ; partie B non décidée.
- Historique Git local protégé (V17-d) : `gc.auto 0` et 110 références locales de conservation.

## [Non publié] — 2026-12-15, prompt V17

- Lignes V17 non remplies au relevé de 14:46 UTC : rien n'est autorisé de nouveau ; état et prochaines étapes mis à
  jour pour la V17.
- `gc.auto` non désactivé dans le dépôt local, faute de V17-d : risque signalé.

## [Non publié] — 2026-12-15, prompt V16

- PR n°62, n°60 et n°61 fusionnées par le propriétaire ; `main` = `b00757f`, tête Alembic `0011`.
- Moratoire sur les worktrees et l'historique local après l'incident de 11:38 UTC (trois worktrees supprimés par un
  nettoyage trop large, aucun commit perdu).
- Registre des migrations : rangs d'atterrissage, pas de numéros ; versions suivantes de `SignedEnvelope` réservées
  au N7-3 puis au n°6.
- État et prochaines étapes mis à jour ; lignes V16 non remplies, donc non autorisées.

## [Non publié] — 2026-12-15, décisions V13 et V14

- PR n°56 (réparation de la n°55) et n°57 (mode observation du compte A) fusionnées par le propriétaire ; `main` =
  `8c1ae7b`, tête Alembic `0011`.
- Confirmation V13 consignée mot pour mot ; n°6 v3 refusé (v4 demandée) ; n°11 approuvé hors ligne ; sauvegarde
  chiffrée en P0 ; contrôle `base-is-main` autorisé en brouillon.
- Registre des réservations de migrations et de versions de `SignedEnvelope` (`COORDINATION.md` § 4) : `0012` réservé
  aux droits de `tia_ui`.
- Proposition de sauvegarde corrigée : deux archives chiffrées et essai de restauration.

## [Non publié] — 2026-12-15, décisions V11 et V12

- PR n°51 à n°54 fusionnées par le propriétaire (`main` = `2fd5edc`, tête Alembic `0011`).
- PR n°56 (brouillon) : réparation de la n°55, fusionnée par erreur dans `lot1/pr-arret-urgence` ; PR n°57 (brouillon) :
  mode observation du compte de démo A.
- Décisions du propriétaire sur les textes n°1 à 10, avec leurs empreintes : `docs/reports/2026-12-15-decisions-du-proprietaire.md` ;
  index des ADR et registre des migrations (`COORDINATION.md` § 4) mis à jour ; numéro de migration fixé à l'atterrissage.
- Études et propositions, sans opération : horloge et PostgreSQL, protocole de recette 1.11, sauvegarde du code,
  contrôle `base-is-main`, passage en privé.

## [Non publié] — contrats v2 et décisions de statut signées

- `traderia db secrets-init` supprimée et `traderia db migrate` n'ouvre plus aucune connexion : `role-secret`,
  `role-open` et `role-close` agissent sur un seul rôle, limité à `login_roles` ; le serveur ne reçoit plus de mot de
  passe en clair (vérificateur SCRAM-SHA-256).

- PR n°38 (jalon 4.2 : API de lecture locale, migration `0009`), n°37 (jalon 3.2-b), n°34 (jalon 2.4), n°36
  (coordination), n°40 (jalon 1.6 partie 2 : commandes signées, anti-rejeu), n°39 (proposition de calendrier, non
  fixée) et n°41 (arrêt sur `trade_allowed` vrai) fusionnées ; `main` = `67cfbe8`, CI verte.
- `0009` appliquée à `traderia_dev` après sauvegarde restaurée et comparée ; décisions du propriétaire du
  2026-12-08 soir (cycles, calendrier, plan 1.7/1.8, `tia_sources`, ADR 0041 et 0042 en principe, plan 2.5).

- PR n°30 (coordination), n°31 (test de lecture bornée du compte A, non lancé), n°32 (ajustements 4.1, démarrage de
  Chrome durci), n°33 (migration `0008` : budgets d'IA, journal des appels) et n°35 (jalon 1.6 partie 1 : Risk
  Engine et Compliance Engine hors ligne) fusionnées ; `main` = `7198b5b`, CI verte.
- `0008` appliquée à `traderia_dev` après sauvegarde restaurée et comparée ; ADR 0039 validée en principe ; créneaux
  PostgreSQL stricts ; procédure du propriétaire pour la première lecture du compte A.

- PR n°25 (coordination), n°26 (jalon 3.2 partie 1 : contrats des sources figés, gestionnaire de sources), n°27
  (migration `0007` : budgets du courtier partagés, bail du connecteur), n°28 (jalon 1.5 : collecte, séparation des
  racines Parquet, garde d'espace disque) et n°29 (attentes du test de visibilité ancrées sur l'horloge de la base)
  fusionnées ; `main` = `4e10a44`, CI verte.
- `ui` ajouté aux contrôles obligatoires de `main-protegee` (cinq contrôles requis).
- `0007` appliquée à `traderia_dev` après sauvegarde restaurée et comparée ; numéro `0008` confirmé pour les budgets
  d'IA ; créneaux PostgreSQL accordés avec une heure d'expiration.

- PR n°22 (coordination), n°23 (jalon 2.3 : moteur de backtest, migration `0006`, barrière de validation) et n°24
  (jalon 4.1 : squelette de l'interface, job CI `ui`) fusionnées ; `main` = `d7c780a`, CI verte (cinq jobs).
- `0006` appliquée à `traderia_dev` après sauvegarde restaurée et comparée ; numéros 0004 et 0005 non utilisés ;
  migration des budgets du courtier renumérotée `0007`.

- PR n°19 (jalon 3.1 : contrats `models` figés, passerelle de modèles), n°20 (coordination) et n°21 (migration
  `0003`) fusionnées ; `main` = `c24b6ea`, CI verte.
- `0003` appliquée à `traderia_dev` en `OPERATIONAL` après contrôle de provenance et sauvegarde restaurée et comparée.
- Règle de numérotation des migrations : développement contre la tête de `main`, numéro fixé par l'ordre d'arrivée,
  une seule tête Alembic avant fusion.
- Constats MT5 du poste (build 6380, compte A en couverture sur `XMGlobal-MT5 9`) et serveurs MCP internes à
  désactiver (H-MT5-07) consignés dans `xm-facts.md` ; séparation des racines Parquet par type d'environnement et
  garde d'espace disque arrêtées pour le jalon 1.5.

- PR n°16 (jalon 2.2 : registre du laboratoire, `0002`, instant d'enregistrement posé par la base), n°17
  (coordination) et n°18 (jalon 1.4 partie B) fusionnées ; `main` = `f0f460a`, CI verte.
- `0002` appliquée à `traderia_dev` après sauvegarde vérifiée ; périodes exploitées par les études FTMO déclarées
  (équivalences et expositions `DECLARED`).
- ADR 0034 § 4 précisée (exécution simulée d'un backtest, données de marché simulées) ; ADR 0036 point 9 (intégrité
  dégradée : entrées bloquées, alerte).
- Migrations réservées : `0004` (chantier 1, schéma revu), `0005` (chantier 3, budgets d'IA).

- PR n°15 fusionnée (`db2154f`) ; contrôles intégrés sur `main` : 1057 réussis, 1 ignoré.
- ADR 0036 précisée (points 6 à 8) : vérification cryptographique de l'enveloppe par le chemin d'écriture et par
  chaque lecteur (la base ne vérifie que la structure) ; fenêtre du document distincte de la durée du statut ;
  une décision de statut n'est ni une qualification statistique ni une autorisation de réel.
- Validation du jalon 3.1 consignée ; conditions de lancement du chantier 4 ; ordre des migrations `0002` à `0004`
  et vérification de la chaîne Alembic avant application.

- PR n°12, n°13 (jalon 2.1, contrats du laboratoire figés) et n°14 (jalon 1.4 partie A, connecteur MT5 sans
  traductions) fusionnées ; contrôles intégrés sur `main` : 980 réussis, 1 ignoré.
- Contrats v2 (ADR 0034) : `TradeIntent`, `ExecutionReport`, `AccountSnapshot`, `DealRecord`, `TradeRecord`,
  `LedgerEntry` et `SymbolSpec` admettent `SIMULATED` en démo, sans changer de forme (schémas JSON identiques) ;
  règle unique `execution_origin_allowed` ; `EXTERNAL_HISTORICAL` toujours refusé ; certificats inchangés.
- Documents signés archivés vérifiables contre la version de leur signature, en lecture seule
  (`verify_archived_envelope`, liste fermée `KNOWN_SIGNED_VERSIONS`) ; aucun document réécrit ni re-signé.
- ADR 0036 : décision de statut d'une stratégie signée par le propriétaire (`StrategyStatusDecision`) : version
  exacte, empreinte de la spécification, fenêtre de 7 jours, anti-rejeu, démo seulement ; `SignedEnvelope` en v2.
- Tests : fabriques en `SIMULATED` ; garde qui limite `XM_DEMO` à une liste fermée de fichiers ; matrice
  mode × provenance.
- ADR 0035 amendée (§ 2.7) : protection des échantillons entre flux de prix, courtiers, symboles, unités de temps et
  transformations, par un journal global des expositions et des équivalences d'instruments déclarées.
- Source FTMO abandonnée par le propriétaire ; ordre d'application des migrations `0002` et `0003` ; arbitrages du
  chantier 3 (contrats, disponibilité temporelle, budgets d'IA, frontières du contrôle).

## [Non publié] — lancement des chantiers parallèles

- Jalon 1.2 clos : PR n°7 fusionnée le 2026-12-06 (`cf98422`) ; CI de `main` verte, 100 tests PostgreSQL exécutés
  par `integration-pg` (aucun ignoré).
- Paquet `traderia.collect` créé (vide) et intégré aux contrats `import-linter` : il n'importe ni `MetaTrader5`, ni
  le connecteur, ni le coffre-fort, ni le contrôle, ni l'IA ; l'IA, les sources et l'API ne l'importent pas
  (9 contrats).
- Prompts définitifs des chantiers 1 à 4 ; le chantier 1 couvre tout le reste du lot 1 (1.3 à 1.12, dont 1.6 qui
  n'était attribué à aucun chantier) ; jalons 2.1 à 2.8, 3.1 à 3.8 et 4.1 à 4.7 définis.
- `docs/chantiers/` : dossier de lancement, plan de coordination (attribution de tous les jalons, fichiers attribués,
  registre des migrations, interfaces critiques contrôle et IA, intégration, modèles Claude, ressources) et fichiers
  d'état par chantier.
- Procédure officielle d'installation de MetaTrader 5 et MetaEditor (`docs/runbook/install-poste-dev.md` §1).
- Étude du stockage externe des points de contrôle pour le VPS (`docs/reports/2026-12-06-etude-checkpoints-vps.md`).
- PR n°8 fusionnée ; poste de développement : réglages WSL2 validés appliqués (6 Go, 4 processeurs, 2 Go d'échange,
  récupération graduelle), données PostgreSQL vérifiées identiques, procédure de retour arrière consignée.
- ADR 0034 (provenance stricte et cloisonnement des données simulées) et ADR 0035 (gel des contrats du laboratoire)
  proposées ; registre des migrations : `0002` réservée au schéma du laboratoire (jalon 2.2), `0003` à la
  coordination (type d'environnement de la base).
- Chantier 4 : exigences UX et outils de conception consignés dans son prompt (§1 bis).
- Jalon 1.3 fusionné (PR n°11) : port courtier et port de marché, issue d'un envoi (`SendOutcome`), double de test
  `FakeBroker` (`SIMULATED`), provenance opérationnelle dans le noyau (`core/provenance.py`), `Timeframe` unique.
- ADR 0034 et 0035 acceptées avec les exigences complémentaires du propriétaire :
  - versions et compatibilité, documents signés jamais réécrits, préservation des preuves ;
  - suivi global des échantillons scellés ;
  - portée des preuves simulées.
- Test `test_tampered_command_is_refused` rendu déterministe : l'altération remplaçait le dernier caractère aléatoire
  du commentaire par « X », sans effet une fois sur 32 environ (signalé par le chantier 1 ; la vérification HMAC
  n'était pas en cause).
- Règles de gestion des migrations ; fin de la vérification des droits de l'historique FTMO (droits non établis) ;
  points de coordination des contrats du chantier 3.

## [Non publié] — jalon 1.2 du lot 1

- PostgreSQL 16 en Docker (`traderia-pg16`, `127.0.0.1:5434`, volume dédié, image épinglée par empreinte, 1 Go,
  2 processeurs), à côté de PostgreSQL 18, inchangé. Commandes `traderia db secrets-init/up/stop/status/migrate`.
- Schéma `0001` (Alembic) : 36 tables en ajout seul, protégées par déclencheurs même contre le propriétaire du
  schéma ; contraintes `mode = 'DEMO'` et `data_origin` jamais `XM_REAL` ; rôle propriétaire sans connexion et
  sept rôles de service en moindre privilège ; sécurité au niveau des lignes sur les files et les états de service.
- Flux chaînés sur PostgreSQL (`PgChainedStream`), enregistrements identiques octet pour octet à la version fichier ;
  registres anti-rejeu, budget global et audit portés ; import des chaînes du 1.1, reprenable, avec revérification
  des signatures ; fichier importé marqué, en lecture seule et refusé (une seule source de vérité).
- `ContractStore` : 26 contrats, idempotence par empreinte (conflit refusé), intégrité référentielle, journal des
  transactions chaîné par compte et mandat, caractéristiques et calendrier lus « à date ».
- Files `PgQueue` : livraison au moins une fois, baux avec jeton, reprise déterministe, lettres mortes, boîte
  d'envoi transactionnelle, `LISTEN/NOTIFY`. Ces garanties ne valent pas « au plus une fois » chez XM.
- Données de marché : Parquet (référence) et DuckDB (vues dérivées), `available_at` contre le biais d'anticipation,
  origines toujours nommées, compactage des jours clos.
- Sauvegarde (`pg_dump` avec manifeste et empreinte), restauration dans une nouvelle base seulement, vérification
  d'intégrité contre des points de contrôle externes signés (Ed25519) ; remise à zéro d'un budget de perte détectée.
  Commandes `traderia db backup/restore/verify/checkpoint/ckpt-keygen/import-chain`.
- ADR 0033 acceptée.
- CI : job `integration-pg` (PostgreSQL 16 épinglé, échec si la base manque).
- Runbook `docs/runbook/postgresql.md` ; prompts des chantiers parallèles `prompts/CHANTIER-1` à `CHANTIER-4` ;
  rapport `docs/reports/jalon-1.2.md`.

## [Non publié] — jalon 1.1 du lot 1

- Mandats de démo A, B et C harmonisés : conditions initiales communes, seule l'intelligence de décision diffère.
  Campagnes d'expérience `ExperimentCampaign` en comparaison contrôlée ou en recherche libre, jamais mélangées dans un
  rapport (ADR 0031, proposée ; brouillons `DRAFT_V0` portés à 17, 72 schémas).
- Horloge contrôlée (`CheckedClock`) ; journaux structlog JSON avec filtre de rédaction des secrets.
- Coffre-fort : Gestionnaire d'identification Windows (`keyring`) et repli DPAPI, répertoire réservé au compte ;
  trousseau HMAC des commandes avec rotation par `key_id`.
- `traderia.config` : YAML sûr, fenêtres d'évaluation refusées sous leur plancher, clés publiques Ed25519, documents
  signés vérifiés (signature, échéance, mode ; tout document réel refusé).
- Registres anti-rejeu des mandats et des budgets globaux, délai de 24 heures compté à la réception ; suivi du budget
  global de perte avec verrou persistant ; audit chaîné local ; journal chaîné en ajout seul sûr entre processus.
- CLI `traderia` : clés, documents signés, registre, coffre-fort, audit, contrôle de configuration.
- Expérience S2 partielle sur le poste (compte interactif) ; sonde `scripts/s2_vault_probe.py`.
- CI : `secrets-scan` passe à `gitleaks/gitleaks-action` v3.0.0 (Node 24) et `actions/checkout` v6.1.0, épinglés par
  empreinte de commit vérifiée. Nom du contrôle, analyse de l'historique, moteur 8.29.1 et configuration inchangés.
  Détection testée hors ligne sur de faux secrets (`docs/reports/2026-12-06-migration-gitleaks-v3.md`).
- ADR 0031 acceptée ; ADR 0032 : en démo, un mandat prend effet à réception (signature, conformité, validité,
  anti-rejeu) ; en réel, délai de 24 heures pour le premier mandat et toute hausse de risque ; un mandat ne change
  jamais de mode.
- Coffre : droits NTFS posés par l'API Windows native et relus (échec fermé) ; répertoire ouvert à d'autres comptes
  refusé.
- Journaux chaînés : point de contrôle externe `seq:empreinte` (`traderia audit verify --checkpoint`), seul moyen de
  détecter la restauration d'un état ancien ; garanties, limites et sources de vérité du jalon 1.2 (ADR 0033).
- `traderia keys check` (correspondance d'une clé restaurée) ; empreinte SHA-256 de la clé publique affichée.
  Procédure de la clé du propriétaire : `docs/runbook/cle-proprietaire.md`.
- Tests : capture automatique des échecs, avec sorties rédigées, en local et en artefact de CI ; reprises de
  `os.replace` et enregistrements concurrents testés.
- CI : job `quality` sur `actions/checkout` v7.0.1 et `astral-sh/setup-uv` v10.4.2 (Node 24, épinglés par SHA) ;
  `actions/upload-artifact` v7.0.2 pour les échecs.
- S2 complète outillée (`ops/s2/s2.ps1`, sondes `scripts/s2_full_probe.py` et `scripts/s2_lsa_rights.py`) ; rien
  n'est exécuté sans l'accord du propriétaire.

## 0.3.0 — contrats v1 figés, jalon 1.0 du lot 1 (2026-12-06)

Corrections de l'audit réalisé dans Claude Code Online (`docs/reports/2026-12-06-audit-claude-code-online.md`),
intégrées avant le gel, puis revue avant gel et finalisation. Gel des contrats v1 et acceptation des ADR 0022 à 0030
validés par le propriétaire le 2026-12-06, après une CI verte (Linux, Windows, Gitleaks) sur le dernier commit de la
PR n°3.

- **Figés** : les 55 modèles de `FROZEN_V1`. Toute modification exige désormais une ADR et une nouvelle version du
  contrat.
- **Non figés** : les 15 brouillons de `DRAFT_V0` (`models`, `sources`, `lab`, `portfolio`), figés plus tard (lots 2
  et 3, rapports consolidés).
- 0.3.0 est la version du projet ; le format des contrats reste en version 1 (`CONTRACT_VERSION`).
- `main` est protégée par un ensemble de règles : PR obligatoire, contrôles verts sur le dernier commit, branche à
  jour, ni force-push ni suppression, aucun contournement.
- Budgets des expériences A, B et C confirmés : 100 USD de capital virtuel et 100 USD de budget de perte chacune.

- C1 : `ManagementCommand` signée (resserrer le stop, clôture partielle ou totale, annulation d'un ordre en attente,
  fermetures d'urgence) ; le stop ne peut que se resserrer ; voie d'exception du gardien documentée.
- C2 : journal `DealRecord` et `TradeRecord` en ajout seul.
- C3 : registre `LedgerEntry` chaîné, `PositionValuation`, `CycleClosure`, `MandateLedgerState` étendu (solde,
  équité, réalisé, latent, flux, réserve, budget consommé, drawdown, verrou du budget global) ; ADR 0025.
- C4 : `SymbolSpec` avec modes d'exécution, de remplissage, d'expiration et de calcul, triple swap, séances.
- C5 : `AccountSnapshot` avec mode de marge, mode brut, CONTEST, autorisations de trading algorithmique et motifs de
  blocage.
- C6 : `SignedEnvelope`, `RearmDocument`, `RealUnlockDocument` (contrats et refus seulement).
- C7 : `QualificationCertificate` lié à l'artefact exact ; `StrategyRef.validation_status` devient `declared_status`
  et n'est jamais cru.
- C8 : `OrderCommand.pending_expires_at` et `key_id` ; échéance obligatoire des ordres en attente.
- Signatures (ADR 0023) : forme canonique exacte des décimaux (défaut de `Decimal.normalize` trouvé par Hypothesis),
  séparation de domaine, type et version signés, enveloppe vérifiée avant lecture, rotation par `key_id`.
- Limites de requêtes hiérarchiques (ADR 0024) : `RateLimitPolicy`, `TokenBucket`, `ReconnectPolicy` ;
  `config/compliance.yaml` réécrit ; catégorie `MODIFICATION` fusionnée dans `TRADE`.
- Double verrou du réel `REAL_TRADING_AVAILABLE = False` (ADR 0026) ; gardien rattaché au mandat signé
  (`GuardianRules`, `GuardianConfig`, ADR 0027) ; objectifs et limites de perte (`WAIT_NEXT_PERIOD`, `pause_hours`,
  `resume_after_loss_limit`, ADR 0028) ; environnement local (ADR 0029, `ops/dev/docker-compose.yml`).
- Mandat : `issued_at`, `supersedes_version`, `valid_until` obligatoire (366 jours au plus), règles du gardien ;
  champs de signature internes retirés (enveloppe) ; exemples de mandats datés et bornés.
- Coffre-fort : noms de secrets validés, `ScopedSecretStore` par préfixe, frontières d'import du coffre-fort
  (import-linter).
- `FROZEN_V1` : 52 modèles ; `DRAFT_V0` : 12 ; 64 schémas régénérés (fins de ligne LF, schémas orphelins supprimés).
- Outillage : `__all__` explicite, mypy strict sur `src`, `tests` et `scripts`, fabriques de test typées ; CI avec
  `uv sync --locked`, actions épinglées par empreinte, Gitleaks 8.29.1, contrôle de couverture des branches
  critiques ; ruff 0.17.6 aligné entre `uv.lock` et pré-commit ; `.gitleaks.toml`.
- Documentation : ADR 0022 à 0029, contrats, référence (§8), roadmap (dépendances des jalons), tests, runbook
  (`install-poste-dev.md`, `xm-facts.md`), `docs/PROGRESS.md`, `docs/NEXT_STEPS.md`, rapport du jalon.
- Revue avant gel (`docs/reports/2026-12-06-revue-avant-gel.md`) :
  - rôle de clé imposé par type de document ;
  - charge signée déjà canonique (malléabilité Unicode) ;
  - `chain_hash` ;
  - corrections du registre qui gardent leur famille (`corrected_kind`) et date effective jamais future ;
  - commentaire d'ordre dérivé de `command_id` ;
  - stop et objectif vérifiés au marché ;
  - certificat limité au dimensionnement qualifié ;
  - un seul compte par mandat réel ;
  - 32 tests ajoutés.
- Poste local :
  - GitHub CLI 2.106.1 et Gitleaks 8.29.1 installés (empreintes vérifiées) ;
  - PostgreSQL 16.15 de développement sur le port 5434, le port 5433 étant pris par un autre projet ;
  - expériences S1 à S3 réécrites selon les définitions du propriétaire (session 0 et compte de service après
    déconnexion RDP ; `keyring` et DPAPI sous compte de service ; plusieurs processus sur un terminal), non
    exécutées ; anciennes vérifications conservées en V1 à V3 ;
  - `.wslconfig` sauvegardé (`.wslconfig.brvm-2026-12-06`), proposition `ops/dev/wslconfig.proposed.ini` non
    appliquée, conséquences et restauration documentées.
- Finalisation du jalon 1.0 (ADR 0030) :
  - expériences de démo indépendantes A (déterministe, `xm-demo-a`), B (hybride, `xm-demo-b`, nouveau mandat
    d'exemple `hybrid-demo`) et C (agent, `xm-demo-c`), chacune avec son budget de perte d'exemple de 100 USD ;
  - budget global de perte du réel signé par le propriétaire (`GlobalLossBudget`, `GlobalLossBudgetState`,
    `MandateLossConsumption`, `real_loss_budget_refusals`, `global_loss_budget_change_is_tightening`) : créer
    plusieurs mandats réels ne contourne jamais la limite ;
  - vue consolidée en brouillon v0 (`CostEntry`, `TradingExperimentResult`, `PortfolioReport`) : coûts directs et
    partagés, chacun compté une fois ;
  - `FROZEN_V1` : 55 modèles ; `DRAFT_V0` : 15 ; 70 schémas ; 31 tests ajoutés ;
  - protection de `main` proposée (`ops/github/ruleset-main.json`, `docs/runbook/protection-branche-main.md`), non
    appliquée.

## 0.2.0 — cycles configurables et horizons multiples (2026-12-06)

- Six notions de temps indépendantes (ADR 0020) : cycle financier configurable (hebdomadaire, mensuel, personnalisé,
  continu ; fin à un objectif ou à une limite de perte), période de reporting, horizon de stratégie, détention,
  fenêtres d'évaluation (`config/control/evaluation_windows.yaml`, en jours de trading ou en trades), budget de perte.
- Objectifs de rendement non contraignants, `TargetEvent`, options proposées au propriétaire, capital de
  dimensionnement plafonné (ADR 0021).
- Contrats : `FinancialCycle`, `ProfitTargets`, `SizingRules`, `HoldingRules`, `ReportingSchedule`, `LossBudget`,
  `EvaluationWindows`, `TargetEvent` ; `Mandate`, `MandateLedgerState`, `ShadowMandateResult`, `StrategyRef`,
  `StrategySpec`, `SourceContribution` modifiés ; `CycleRules` supprimé ; schémas régénérés.
- Critères AC1-31 à AC1-34 (porte 1) ; l'ancien AC1-31 devient AC1-35.
- Comptabilité du projet en neuf postes (`docs/REFERENCE.md` §20.1), exigée dans les rapports du lot 5.
- Simulations multi-horizons `research/sim_v3` (1 semaine à 3 mois, bootstrap par blocs, politiques de bénéfices,
  économie sur un an) ; `research/sim_v2` inchangé.

## 0.1.0 — kit de lancement (2026-12-05)

- Contrats d'interface v1 (ordres, compte, marché, contrôle, gardien, audit) et brouillons v0 (modèles, sources,
  laboratoire), avec tests et schémas JSON.
- Identifiants UUIDv7, signatures HMAC et Ed25519, ports d'horloge et de coffre-fort.
- Structure des paquets et frontières de modules (import-linter).
- Document de référence, 19 ADR, règles, stratégie de tests, critères d'acceptation, roadmap, prompt du lot 1.
- Simulations du cadrage reproductibles (`research/sim_v2`).
