# Gardien MQL5 (lot 1, jalon 1.8)

Un Expert Advisor `Experts/TraderIA/Guardian.mq5`, à attacher à un graphique de chaque terminal. Il protégera le compte
même si les services Python sont arrêtés (ADR 0011, 0027). Il peut fermer ou réduire, **jamais ouvrir**.

> **État : compilée le 2026-12-13 (MetaEditor 5.0.0.6410, 0 erreur, 0 avertissement), jamais chargée ni exécutée.** Une
> compilation ne prouve que la syntaxe. Aucune position n'a été fermée par ce code.
> Tant que la procédure de démo (AC1-25) n'est pas passée, l'arrêt d'urgence ne fait que poser un verrou : rien ne
> ferme les positions à la place du propriétaire.

| Fichier | Rôle |
| --- | --- |
| `Include/TraderIA/Protocol.mqh` | JSON strict, instants UTC, SHA-256, fichiers du dossier commun |
| `Include/TraderIA/LockRule.mqh` | Règle du verrou, sans fichier ni horloge ni ordre |
| `Experts/TraderIA/Guardian.mq5` | L'Expert Advisor |
| `Scripts/TraderIA/GuardianSelfTest.mq5` | Auto-test du protocole et de la règle du verrou dans MetaTrader ; aucun ordre, aucun fichier |

## Comportement

Passage toutes les secondes. Les règles viennent du mandat signé, par `traderia_<login>_config.json` (`GuardianRules`,
ADR 0027), jamais des paramètres du terminal.

| Fonction | Détail |
| --- | --- |
| Compte | Compte de démonstration seulement : refuse sinon, et s'arrête si le compte change. Au démarrage du terminal, tant que le compte n'est pas lu ou que la connexion manque, il reste chargé et attend, sans rien écrire ni envoyer ; une lecture échouée vaut « inconnu », jamais « démo » (H-GUARD-06) |
| Changement de graphique | Un changement de symbole, d'unité de temps ou de paramètres relance `OnInit` sans effacer la mémoire de l'EA : les règles et leur empreinte sont relues, le verrou tenu, le dernier battement et le quota de requêtes sont gardés |
| Configuration | Invalide, illisible ou absente : garde la dernière valide ; sans aucune, il ne fait qu'alerter et obéir au verrou, et publie `config_sha256` nul (entrées refusées par le connecteur) |
| Battement de cœur | Lit `traderia_<login>_heartbeat.json` ; au-delà de `heartbeat_stale_seconds`, événement `HEARTBEAT_STALE`, puis selon `on_heartbeat_stale` : alerte seule, ou verrou `CLOSE_ALL_AND_LOCK`. L'âge retenu est le plus grand de l'âge écrit et du temps écoulé depuis le dernier nouveau battement |
| Verrou | `CLOSE_ALL_AND_LOCK` : ferme toutes les positions, même étrangères au système, puis supprime les ordres en attente, et recommence tant que le verrou est tenu |
| Verrou illisible | Publie au moins `PAUSE_ENTRIES` ; ne ferme rien sur un fichier qu'il ne comprend pas |
| Positions sans stop | Compte et signale toutes ; ferme celles des numéros magiques gérés après `close_unprotected_after_seconds`. Un stop illisible compte aussi comme absent dans `positions_without_stop`, mais le délai repart : une position dont le stop reste illisible n'est **jamais** fermée par cette règle. Qui lit l'état doit alerter dès que ce compteur n'est pas nul |
| Marge | Sous `margin_level_emergency_pct`, s'il est fixé et qu'une position est ouverte : verrou `CLOSE_ALL_AND_LOCK` d'origine `GUARDIAN` |
| Requêtes | Part du gardien dans le compte (décision E4 du propriétaire, débits D4, amendement de l'ADR 0024) : 0,15 par seconde, sans rafale, 9 par minute, quota vide au démarrage ; après un refus, pause croissante par position, jusqu'à 60 s |
| Numéro magique | Le paramètre `GuardianMagic`, obligatoire et distinct des numéros gérés, marque ses fermetures : le connecteur les classe `GUARDIAN` |
| État | Écrit `traderia_<login>_guardian.json` chaque seconde (contrat `GuardianStatus`) |
| Calendrier | **Pas encore écrit** : la règle de couverture et le format de l'export ne sont pas décidés |

À savoir sur ce quota :

- **Une fermeture totale prend du temps** : 0,15 par seconde, soit une requête toutes les 6,7 s environ, 9 par minute
  au plus ; le quota étant vide au démarrage, la première attend elle aussi. Dix positions demandent donc plus d'une
  minute (environ 70 s), sans compter les refus. Les stops serveur restent en place pendant ce temps.
- Partition des requêtes de trading du compte, **9 + 9** (décision E4) : 9 par minute pour le gardien, 9 pour le
  connecteur. Chacun tient sa part avec son propre compteur, sans voir l'autre ; la somme reste sous la part du compte
  (`per_account` de `config/compliance.yaml`). La configuration de cette partition (`sender_shares` de `config/compliance.yaml`,
  version 2) est au commit `b8d4d33`, pas encore sur `main` : d'ici là, le test de la source vérifie la part du
  connecteur contre une constante nommée.
- Le compteur ne survit pas à un redémarrage du terminal : les requêtes de la minute précédente sont alors oubliées.

## Règle du verrou : le gardien ne le baisse jamais seul

Le gardien et le connecteur écrivent le même fichier sans verrou commun. Côté Python, aucun verrou n'est écrasé ni
oublié (`traderia.mt5.guardian_bridge`, `traderia.control.kill_switch`). Côté gardien :

1. Il garde en mémoire le verrou le plus fort qu'il a lu ou posé, et l'applique même si le fichier disparaît, faiblit
   ou devient illisible. Il ne pose lui-même que `CLOSE_ALL_AND_LOCK`.
2. Un verrou est **reconnu** quand, depuis que le gardien le tient, un battement de cœur écrit après cette prise a
   publié un `kill_level` au moins égal. C'est la preuve que le connecteur le connaît. Tenir un autre verrou (nouvel
   événement, autre contenu) demande une nouvelle reconnaissance.
3. Si le fichier est absent ou plus faible que la mémoire :
   - verrou **non reconnu** : le gardien le réécrit au passage suivant, sans attendre. Des battements qui disent `NONE`
     sont alors exacts mais ne prouvent pas une levée : le connecteur n'a pas vu ce verrou ;
   - verrou **reconnu** : il ne suit la baisse qu'après **deux battements distincts**, écrits **après** qu'il l'a
     constatée, dont `kill_level` ne dépasse pas le niveau du fichier. C'est le cas normal d'un réarmement signé ; le
     gardien ne vérifie pas lui-même la signature Ed25519, le connecteur l'a fait. Sans cette confirmation au bout de
     **15 s** (hypothèse `H-GUARD-03`), il réécrit son verrou.
4. Toute réécriture est **à l'identique** (`since_utc`, `origin` et `reason` inchangés) : le connecteur reconnaît un
   verrou déjà levé, le publie au battement suivant, puis le lève de nouveau. Un nouvel événement (marge, par exemple)
   porte toujours un nouveau `since_utc`.
5. Un fichier illisible, d'un autre compte ou au niveau `NONE` ne fait jamais baisser la mémoire.
6. Tant que sa mémoire tient un verrou, il le publie dans `GuardianStatus.lock_state` ; le connecteur refuse donc les
   entrées jusqu'à ce que le gardien ait suivi le réarmement.

Limites :

- La mémoire du gardien ne survit pas à un redémarrage du terminal ; il repart alors du fichier, que le connecteur
  repose tant qu'un arrêt est actif. Un verrou du gardien effacé **et** jamais vu du connecteur avant ce redémarrage
  serait perdu.
- Le battement publie un niveau, pas l'identité du verrou. Si un verrou du gardien est effacé avant d'être vu pendant
  qu'un **autre** arrêt de même niveau est actif, il est pris pour reconnu ; sa levée suit alors celle de l'autre arrêt.
  Le corriger demanderait un champ de plus au contrat `Heartbeat`, donc une ADR.

`tests/guardian_support.py` donne cette règle sous forme exécutable ; `LockRule.mqh` la transcrit. Les instants y sont
comparés à la seconde, arrondis vers le bas : un battement de la même seconde que la prise du verrou ne le reconnaît pas.
Cela ne prouve rien du comportement dans MetaTrader, à éprouver dans le testeur de stratégies puis en démo (AC1-25).

## Règles de fabrication

- Source en ASCII, fins de ligne CRLF ; versionnée dans le dépôt ; le `.ex5` compilé n'est pas versionné.
- Écritures de fichiers atomiques : fichier temporaire, puis renommage.
- Aucun secret, aucune requête réseau depuis l'EA.
- Paramètres d'entrée documentés en tête de fichier ; version `ea_version` écrite dans l'état.

## Tests

- `tests/unit/test_mql5_guardian_source.py` relit la source : ni réseau, ni DLL, ni ouverture, ni déplacement de stop,
  noms de champs conformes aux contrats. Il ne compile rien.
- Compilation dans MetaEditor, puis script `GuardianSelfTest` : **à faire, avec l'accord du propriétaire** (le terminal de
  ce poste est le sien).
- Testeur de stratégies : compilation, absence d'erreurs, comportement du verrou sur données historiques, dont verrou
  effacé avant et après reconnaissance, affaibli, illisible, levé après confirmation, battements absents ou anciens.
- Procédure manuelle en démo (AC1-25) : battement de cœur interrompu, verrou posé, position ouverte pendant le verrou,
  export du calendrier ; résultats consignés dans le rapport de porte 1.
