# Constat P1-2 : codes de refus certain (H-MT5-03) et « rien transmis »

Chantier 1, 2026-12-15, lecture du code et tests seulement. **Aucune liste n'est modifiée** : un changement de
`REFUSED_RETCODES` demande un texte approuvé. Lu sur `main` (2fd5edc), sur le contenu de #55 (2d84c5a) et sur
`lot1/prix-limite` (ed92d9c).

## 1. `REFUSED_RETCODES` face à H-MT5-03

Règle de la liste : « le serveur a reçu la demande et n'a rien exécuté ». Le danger n'est pas seulement que la demande
ait été exécutée, mais qu'un refus certain **masque une exécution** : la passerelle classe la commande `REJECTED`, ne
réconcilie pas, et une nouvelle entrée devient possible, alors qu'une position existe ou a changé.

| Code | Sens MT5 | Verdict | Pourquoi |
| --- | --- | --- | --- |
| `CANCEL` (10007) | « Demande annulée par le trader » | **Douteux, à sortir** | Le projet n'annule jamais une demande en cours : ce code ne devrait pas arriver. Un code qu'on n'attend pas ne prouve rien ; il doit être réconcilié |
| `ORDER_CHANGED` (10023) | « L'état de l'ordre a changé » | **Douteux, à sortir** | Typique d'une annulation ou d'une modification d'un ordre qui vient d'être déclenché : la demande est refusée **parce que** l'ordre a été exécuté entre-temps |
| `POSITION_CLOSED` (10036) | « Position déjà fermée » (ou inexistante) | **Douteux, à sortir** | Une fermeture ou un déplacement de stop refusé parce que la position a été fermée par son stop, son objectif, le gardien, ou par un envoi précédent dont la réponse s'est perdue. Rien n'est exécuté par cette demande, mais une exécution a eu lieu, et le registre ne la voit qu'à la réconciliation |
| `CLOSE_ORDER_EXIST` (10039) | « Un ordre de fermeture existe déjà » | **Douteux, à sortir** | Une fermeture est en cours ou vient d'avoir lieu, peut-être la nôtre, envoyée avant une réponse perdue |
| `LOCKED` (10028) | « Demande verrouillée pour traitement » | **Douteux, à sortir** | Le libellé ne dit pas « refusée » : la demande peut être en cours de traitement |
| `REJECT_CANCEL` (10041) | « Activation d'un ordre en attente refusée, ordre annulé » | À surveiller | L'ordre disparaît : un changement d'état. Sans effet tant que les entrées limite et stop restent refusées (texte n° 1, 1-a) |
| Les 28 autres | Prix, volume, stops, marché, argent, droits, limites | Refus certains | Refus de la demande elle-même, avant toute exécution |

**Conséquence concrète aujourd'hui** :

- une entrée au marché qui reçoit `CANCEL` ou `LOCKED` devient `REJECTED` : aucune réconciliation, et la suivante peut
  partir. Si l'entrée a été exécutée, il y a deux positions. C'est le cas que H-MT5-03 voulait exclure ;
- une fermeture qui reçoit `POSITION_CLOSED` ou `CLOSE_ORDER_EXIST` devient `REJECTED` : la sortie n'est pas bloquée (le
  gardien relit les positions à chaque tour), mais la fermeture réelle n'entre au registre qu'à la réconciliation
  suivante. Aucun automatisme ne la déclenche sur ce refus.

**Proposition, pour un texte** : sortir ces cinq codes de `REFUSED_RETCODES`. Ils donneraient `UNKNOWN`, donc
réconciliation avant toute nouvelle entrée, sans jamais bloquer une sortie (règle déjà en place : une issue inconnue ne
bloque pas la fermeture de la même position). Le coût : plus de réconciliations, aucune perte de sécurité. Le test
`test_broker_port.py` (partition complète des codes) reste valable tel quel.

**Le faux terminal ne peut pas le montrer.** `ForceRetcode` rend un code sans rien exécuter, et le `FakeBroker` rend
`POSITION_CLOSED` pour une position inconnue : il ne simule jamais un refus accompagné d'une exécution. Un scénario
« fermé par son stop, puis fermeture refusée » serait à ajouter avec le texte. Seule la recette en démo dira ce que XM
renvoie vraiment.

Le gardien MQL5 n'est pas concerné : il ne tient pour réussis que `DONE`, `DONE_PARTIAL` et `PLACED`, et relit les
positions à chaque tour. Ses sources ne changent pas.

## 2. `BrokerDisconnectedError` n'est levée qu'avant `order_send`

Vérifié partout où elle naît, sur les trois références :

| Lieu | Moment | Verdict |
| --- | --- | --- |
| `Mt5Broker._require_verified` | Session fermée, avant toute demande | Avant |
| `Mt5Broker._ensure_link_before_send` | `terminal_info` muet ou sans liaison, juste avant l'envoi | Avant |
| Appel rendu par `prepare_send` / `reserve_send` | Session perdue ou renouvelée depuis la préparation ; contrôlé avant `_order_send` | Avant |
| `Mt5Broker._order_send` | Toute exception **pendant** `order_send` devient `Mt5OutcomeUnknownError`, y compris une `BrokerDisconnectedError` venue du paquet | Jamais levée |
| `BudgetJournalError`, `SharedBudgetUnavailableError` | Quota ou journal refusé : l'appel n'a pas lieu | Avant |
| `SchedulerClosedError`, `EntriesBlockedError` | Travail jamais lancé (fermeture, blocage des entrées avant lancement) | Avant |
| `ReconciliationRequiredError` | Réconciliation due avant une entrée, au début du travail | Avant |
| `FakeBroker.send` | Scénario `DisconnectBeforeSend`, avant toute exécution | Avant |

La passerelle (`dispatch._call`) traduit `BrokerDisconnectedError` en `REJECTED` et toute autre exception en `UNKNOWN` :
la garantie tient donc à ces seuls points.

**Remarque (P2)** : une réponse illisible **après** `order_send` (code absent ou non numérique) lève une `ValueError` ou une
`AttributeError` brute, et non une `Mt5OutcomeUnknownError`. La passerelle en fait bien `UNKNOWN`, mais la session n'est
pas marquée perdue et l'exception n'est pas typée (règle « exceptions typées »). Correction possible avec le texte.

## 3. Tests ajoutés (branche locale `lot1/constat-codes-retour`, sur `main`)

`tests/fault/test_mt5_not_transmitted.py`, cinq cas, tous verts sur `main` :

1. une `BrokerDisconnectedError` levée **dans** `order_send` donne une issue inconnue, jamais « rien transmis » ;
2. et 3. une réponse illisible après `order_send` ne devient jamais « rien transmis » ;
4. la famille « issue inconnue » n'hérite pas de « rien transmis » ;
5. la liste des erreurs qui promettent « rien transmis » est fermée (lecture du source) : en ajouter une demande de
   montrer où elle naît.

Deux mutations vérifiées : laisser passer la `BrokerDisconnectedError` du paquet fait échouer le test 1 ; ajouter une
sous-classe fait échouer le test 5. Aucun test sur les cinq codes douteux : il figerait soit l'état actuel, soit un
changement non approuvé.
