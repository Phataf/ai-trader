# Texte proposé : codes de retour qui ne prouvent pas l'absence d'exécution

Statut : **proposition, non approuvée**, chantier 1, 2026-12-15. Changement d'une règle de contrôle (catégorie 2) :
décision du propriétaire avant tout code. Fondé sur le constat P1-2
(`2026-12-15-constat-p1-2-codes-de-refus.md`). Bloquant avant tout premier ordre, même en démo.

## Problème

`REFUSED_RETCODES` (`core/ports.py`) range un code parmi les « refus certains » quand le serveur a reçu la demande et n'a
rien exécuté. La passerelle classe alors la commande `REJECTED` : pas de réconciliation, et une nouvelle entrée devient
possible. Cinq codes de la liste ne prouvent pas qu'aucune exécution n'a eu lieu : une position peut exister ou avoir
changé sans que le registre le sache. Pour une entrée, c'est le risque de double ordre que l'hypothèse H-MT5-03 devait
exclure.

## Décision proposée

### 1. Cinq codes passent en issue inconnue

| Code | Pourquoi il ne prouve rien |
| --- | --- |
| `CANCEL` (10007) | Le projet n'annule jamais une demande en cours : un code inattendu ne prouve rien |
| `ORDER_CHANGED` (10023) | L'état de l'ordre a changé : souvent parce qu'il vient d'être exécuté |
| `POSITION_CLOSED` (10036) | La position a été fermée par son stop, son objectif, le gardien ou un envoi précédent dont la réponse s'est perdue |
| `CLOSE_ORDER_EXIST` (10039) | Une fermeture est déjà en cours, peut-être la nôtre |
| `LOCKED` (10028) | « Verrouillée pour traitement » : la demande peut être en cours d'exécution |

Ces cinq codes sortent de `REFUSED_RETCODES`. `classify_retcode` les rend `UNKNOWN`, comme `TIMEOUT`, `ERROR`,
`CONNECTION` et tout code non listé. La commande devient `UNKNOWN` ; la réconciliation existante s'applique : aucune
nouvelle entrée sur le compte tant qu'elle n'a pas conclu, jamais de renvoi automatique. Le code brut reste conservé
dans la commande et dans l'audit.

La liste reste fermée : un code n'y entre qu'avec un texte qui montre qu'il prouve l'absence d'exécution.

### 2. `REJECT_CANCEL` (10041) à surveiller

« Activation d'un ordre en attente refusée, ordre annulé » : un changement d'état, sans exécution. Il reste dans la liste
tant que les entrées limite et stop sont refusées (texte n° 1, 1-a). Le texte qui lèvera 1-a devra le reclasser ou
justifier son maintien.

### 3. Aucune sortie bloquée

Une issue inconnue ne bloque jamais une fermeture, une réduction, un stop resserré, une annulation, l'arrêt d'urgence ni le
gardien (règle déjà en place et testée). Pour une sortie qui reçoit l'un des cinq codes :

- la position est relue avant toute nouvelle demande de sortie ; une position introuvable est réconciliée comme fermée,
  avec ses transactions, jamais supposée ;
- aucune boucle : une sortie refusée n'est pas renvoyée à l'identique sans relecture ;
- le gardien MQL5 ne change pas : il ne croit que `DONE`, `DONE_PARTIAL` et `PLACED` et relit les positions à chaque tour.

### 4. Réponse illisible après `order_send`

Aujourd'hui, une réponse dont le code est absent ou non numérique lève une `ValueError` ou une `AttributeError` brute.
Elle devient une `Mt5OutcomeUnknownError` (exception typée, cause chaînée), journalisée, et **la session est marquée
perdue** : la prochaine demande devra reconstater la liaison. Issue inconnue, puis réconciliation, comme une réponse
vide.

### 5. Le faux terminal

Nouveau scénario du `FakeBroker` : **refus accompagné d'une exécution**. Le faux terminal exécute (ouverture, fermeture
par stop ou fermeture d'une position) puis rend l'un des cinq codes. Il permet de prouver hors ligne qu'aucun de ces
codes n'est pris pour un refus certain et que la réconciliation retrouve l'exécution. Le faux terminal ne prouve rien sur
XM : ce que le serveur renvoie vraiment se constate en recette.

### 6. Ce qui ne change pas

Les contrats, les autres codes, `EXECUTED_RETCODES`, les sources MQL5, les règles du Risk Engine et du Compliance
Engine. H-MT5-03 reste « à vérifier » dans `docs/runbook/xm-facts.md`, avec la liste mise à jour.

## Tests exigés avant fusion

| Cas | Attendu |
| --- | --- |
| Chacun des cinq codes, pour une entrée | `UNKNOWN`, entrées suivantes refusées jusqu'à la réconciliation |
| Chacun des cinq codes, pour une fermeture, une réduction, un stop resserré, une annulation | `UNKNOWN`, aucune sortie suivante bloquée par cette issue |
| Scénario « refus accompagné d'une exécution » : entrée exécutée puis `CANCEL` ou `LOCKED` | Réconciliation : position trouvée, aucune seconde entrée |
| Position fermée par son stop, puis fermeture refusée `POSITION_CLOSED` | Réconciliation : fermeture et transactions trouvées, registre exact |
| Fermeture envoyée, réponse perdue, nouvelle fermeture refusée `CLOSE_ORDER_EXIST` | Une seule fermeture au registre |
| Ordre en attente exécuté, annulation refusée `ORDER_CHANGED` | Position trouvée par la réconciliation |
| `REJECT_CANCEL` | Inchangé, refus ; un test rappelle le lien avec 1-a |
| Réponse sans code, code non numérique | `Mt5OutcomeUnknownError`, cause chaînée, session perdue, issue `UNKNOWN` |
| Partition complète des codes (`test_broker_port.py`) | Toujours vraie |
| « Rien transmis » levée seulement avant `order_send` (tests du constat P1-2) | Toujours vrais |
| Code brut dans la commande et dans l'audit | Conservé, sans texte libre du serveur |

## Coût

Plus de réconciliations, donc des entrées suspendues plus souvent après un refus ambigu. Aucune perte de sécurité ; aucune
sortie retardée par cette règle.
