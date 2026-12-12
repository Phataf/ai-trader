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
2. Si le fichier est absent ou plus faible que sa mémoire, il ne suit cette baisse qu'après **deux battements de cœur
   distincts**, écrits **après** qu'il l'a constatée, dont `kill_level` ne dépasse pas le niveau du fichier. C'est le
   cas normal d'un réarmement signé ; le gardien ne vérifie pas lui-même la signature Ed25519, le connecteur l'a fait.
3. Sans cette confirmation au bout de **15 s** (hypothèse `H-GUARD-03`), il réécrit son verrou **à l'identique**
   (`since_utc`, `origin` et `reason` inchangés) : le connecteur reconnaît alors un verrou déjà levé au lieu d'y voir un
   nouvel arrêt. Un nouvel événement (marge, par exemple) porte toujours un nouveau `since_utc`.
4. Tant que sa mémoire tient un verrou, il le publie dans `GuardianStatus.lock_state` ; le connecteur refuse donc les
   entrées jusqu'à ce que le gardien ait suivi le réarmement.

Limite : la mémoire du gardien ne survit pas à un redémarrage du terminal ; il repart alors du fichier, que le
connecteur repose tant qu'un arrêt est actif. `tests/guardian_support.py` donne cette règle sous forme exécutable. Elle
ne prouve rien du code MQL5, à éprouver dans le testeur de stratégies puis en démo (AC1-25).

## Règles de fabrication

- Source en UTF-8, fins de ligne CRLF ; versionnée dans le dépôt ; le `.ex5` compilé n'est pas versionné.
- Écritures de fichiers atomiques : fichier temporaire, puis renommage.
- Aucun secret, aucune requête réseau depuis l'EA.
- Paramètres d'entrée documentés en tête de fichier ; version `ea_version` écrite dans l'état.

## Tests

- Testeur de stratégies : compilation, absence d'erreurs, comportement du verrou sur données historiques, dont verrou
  effacé, affaibli, illisible, levé après confirmation, battement antérieur à la baisse ignoré.
- Procédure manuelle en démo (AC1-25) : battement de cœur interrompu, verrou posé, position ouverte pendant le verrou,
  export du calendrier ; résultats consignés dans le rapport de porte 1.
