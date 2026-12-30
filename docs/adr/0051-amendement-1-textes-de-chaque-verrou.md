# ADR 0051, amendement 1 : les textes de chaque verrou connu

Statut : Proposé le 2026-12-27.

## Contexte

Le gardien ne lâche un verrou que si le battement le lui nomme, avec les deux textes du disque : `origin` et
`since_utc`, comparés lettre à lettre (ADR 0051, point 2). Le même point demande au journal de l'arrêt d'urgence de
garder ces textes « quand un verrou du fichier est adopté », c'est-à-dire repris d'un autre programme.

Il ne dit rien d'un verrou que le connecteur a posé lui-même. Or le gardien le prend aussi en mémoire, et exige aussi
qu'on le lui nomme. Lu strictement, le texte laisse donc ce verrou tenu pour toujours, même après un réarmement signé.

## Décision

Au point 2 de l'ADR 0051, « couple brut » vaut pour **tout verrou que le journal connaît**, adopté ou posé par le
connecteur lui-même :

> Le journal garde les deux textes d'un verrou, tels que lus sur le disque, dès que le connecteur l'y relit. Il ne les
> calcule jamais.

- Une ligne de plus au journal, `kill_switch_lock_read` : le compte, l'arrêt, les deux textes, l'heure. Ni numéro de
  compte, ni serveur.
- Cette ligne s'écrit **après** le verrou : elle ne retarde ni un arrêt, ni une levée signée. Si elle ne s'écrit pas,
  cela se dit à part, et la synchronisation suivante la reprend.
- Elle ne pose, ne relève et ne lève aucun verrou. Seul un document signé du propriétaire en lève un.
- Des textes qui ne sont pas sûrs (trop longs, illisibles, fichier changé pendant la lecture) ne se gardent pas : le
  verrou reste tenu.

## Conséquences

- Un ancien journal gagne les textes à la première synchronisation, si le verrou est encore sur le disque.
- **Un programme plus ancien refuse un journal qui porte cette ligne.** Il ferme alors les entrées, et l'arrêt reste
  possible. Revenir à une version plus ancienne demande donc une décision du propriétaire.
- Deux arrêts de même origine et de même instant portent les mêmes textes : aucun n'est nommé, et le gardien garde le
  sien.

Le reste de l'ADR 0051 est inchangé.
