# Gardien MQL5 (lot 1, jalon 1.8)

Un Expert Advisor `Experts/TraderIA/Guardian.mq5` attaché à un graphique de chaque terminal. Il protège le compte même
si les services Python sont arrêtés (ADR 0011). Il peut fermer ou réduire, **jamais ouvrir**.

## Comportement

| Fonction | Détail |
| --- | --- |
| Battement de cœur | Lit `traderia_<login>_heartbeat.json` (dossier commun) chaque seconde ; au-delà de 60 s, événement `HEARTBEAT_STALE` ; action selon le paramètre `OnStaleHeartbeat` (`REPORT` par défaut, `CLOSE_ALL` possible) |
| Verrou | Si `traderia_<login>_lock.json` existe avec `CLOSE_ALL_AND_LOCK` : ferme toutes les positions, supprime les ordres en attente, puis referme toute nouvelle position tant que le verrou existe |
| Positions sans stop | Compte et signale ; la fermeture relève du connecteur, sauf verrou |
| Marge | Sous le seuil `MarginLevelLockPct`, écrit un verrou `CLOSE_ALL_AND_LOCK` d'origine `GUARDIAN` |
| État | Écrit `traderia_<login>_guardian.json` chaque seconde (contrat `GuardianStatus`) |
| Calendrier | Exporte chaque jour et à chaque changement `traderia_calendar_<AAAAMMJJ>.json` (fonctions `CalendarValueHistory` et associées) |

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

`tests/guardian_support.py` donne cette règle sous forme exécutable. Elle ne prouve rien du code MQL5, à éprouver dans
le testeur de stratégies puis en démo (AC1-25).

## Règles de fabrication

- Source en UTF-8, fins de ligne CRLF ; versionnée dans le dépôt ; le `.ex5` compilé n'est pas versionné.
- Écritures de fichiers atomiques : fichier temporaire, puis renommage.
- Aucun secret, aucune requête réseau depuis l'EA.
- Paramètres d'entrée documentés en tête de fichier ; version `ea_version` écrite dans l'état.

## Tests

- Testeur de stratégies : compilation, absence d'erreurs, comportement du verrou sur données historiques, dont verrou
  effacé avant et après reconnaissance, affaibli, illisible, levé après confirmation, battements absents ou anciens.
- Procédure manuelle en démo (AC1-25) : battement de cœur interrompu, verrou posé, position ouverte pendant le verrou,
  export du calendrier ; résultats consignés dans le rapport de porte 1.
