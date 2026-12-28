# ADR 0045 — Exécution partielle établie par la réconciliation, et reliquat ouvert

Statut : **proposée**, 2026-12-17. Le propriétaire a adopté le principe le 2026-12-17 (« C9 : OUI, avec attente du
reliquat et compléments de sûreté »). La fusion de cette ADR par le propriétaire vaut adoption du texte. Aucun code
n'accompagne ce texte : la correction vient dans une PR distincte.

## Contexte

- **Machine à états** (`docs/contracts/README.md` ; `traderia.mt5.dispatch.TRANSITIONS`) :
  `UNKNOWN --(réconciliation)--> FILLED | SENT | FAILED`. `PARTIALLY_FILLED` ne s'atteint que depuis `SENDING`, sur
  une réponse du courtier, et il est définitif.
- **Ce que sait la réconciliation.** `reconcile` établit `PARTIALLY_FILLED` quand le volume exécuté
  (`filled_volume`, lu dans l'historique) est inférieur au volume demandé et que l'ordre est connu. Le résultat est
  `final` si l'ordre est clos chez le courtier (reliquat annulé ou expiré), et non `final` s'il reste ouvert.
- **Le défaut (constat C9 de la recette verticale).** Deux composants se contredisent :
  - `OutstandingBook.record` range `PARTIALLY_FILLED` parmi les états sûrs (`SETTLING_STATUSES`) sans regarder
    `final` : l'entrée sort du registre des issues inconnues ;
  - `Dispatcher.settle` laisse la commande `UNKNOWN`, faute de transition.

  Le registre ne bloque donc plus, alors que le journal dit encore « inconnu ». Si le reliquat est encore ouvert,
  plus rien ne le suit au titre de la commande. C'est un défaut de sûreté.
- **Réponse directe.** Un ordre au marché part toujours en FOK ou en IOC (`prepare._market_filling`), jamais en
  RETURN. Un partiel reçu en réponse directe (`SENDING → PARTIALLY_FILLED`) a donc toujours son reliquat annulé par
  le serveur. Cette ADR ne change pas ce chemin ; elle le rend explicite et le fait tester.
- **Le registre vit en mémoire.** `OutstandingBook` est en mémoire du connecteur. `CommandJournal` n'est qu'une
  interface (statut et changement d'état). La passerelle ne se branche sur aucun adaptateur réel avant le
  jalon 1.7.3 (journal durable).

## Décision

1. **Nouvelle transition `UNKNOWN → PARTIALLY_FILLED`, par la réconciliation seulement.**
   - Elle exige un candidat confirmé, sans conflit, et un résultat `final`.
   - Le volume tenu est `filled_volume`, lu dans l'historique, jamais le volume demandé.
   - `PARTIALLY_FILLED` reste définitif.
   - Aucun autre chemin ne l'atteint depuis `UNKNOWN`, ni décision humaine ni lecture d'un stop.
2. **Reliquat encore ouvert : rien n'est réglé, on attend.**
   - Un `PARTIALLY_FILLED` non `final` laisse la commande `UNKNOWN` au journal et l'entrée au registre.
   - Le registre continue de bloquer toute commande qui ajoute du risque. L'audit dit `order.reconciliation.open`.
   - On relit plus tard. Quand le reliquat est exécuté, annulé ou expiré, le résultat devient `final` et la règle 1
     s'applique. Si le reliquat est exécuté en totalité, la réconciliation donne `FILLED`.
   - Aucune annulation automatique du reliquat : la décision du propriétaire retient l'attente. Une annulation reste
     possible comme commande de gestion décidée et signée, qui réduit le risque.
   - **Exception, pour un compte XM** (décision du propriétaire du 2026-12-26) : pendant une pause des entrées qu'il a
     demandée, le programme annule ce reste. La partie exécutée est gardée (ADR 0058, § 8). Hors pause et hors arrêt,
     rien ne change.
3. **Jamais de renvoi.** Compléter le volume serait une nouvelle décision, sous un nouveau `command_id`, jugée par les
   deux moteurs. Ni la réconciliation, ni le registre, ni la passerelle n'envoient quoi que ce soit.
4. **Même règle pour une `ManagementCommand` qui exécute un volume** (fermeture totale ou partielle). Un stop déplacé
   et une annulation n'exécutent aucun volume : ils gardent leur traitement actuel (`Settlement`).
5. **Ordre en attente (`ReconcileStatus.PENDING`).** La commande a fait son œuvre : l'ordre est placé. Elle passe de
   `UNKNOWN` à `SENT`, et l'entrée sort du registre, comme aujourd'hui. L'ordre en attente reste suivi par les
   lectures du courtier : les ordres en attente du compte entrent dans l'exposition du Risk Engine, et la couverture
   d'arrêt (4.1) les lit. Son exécution éventuelle, totale ou partielle, est un fait du courtier lu par ces mêmes
   lectures, non un état de la commande.
6. **Sorties protectrices pendant l'attente.**
   - Une fermeture, une réduction ou une annulation ne lit jamais le registre : elle reste permise pendant
     l'attente d'un reliquat.
   - Un second déplacement de stop sur la même position attend la résolution du premier (`stop_move_unknown`), comme
     aujourd'hui.
7. **Cohérence entre journal, registre et exposition.** Une commande est `UNKNOWN` au journal si et seulement si
   elle a une entrée au registre. Une entrée `UNKNOWN` compte comme entrée sans issue (`unsettled`) dans l'exposition,
   ce qui refuse toute nouvelle entrée.
8. **Reprise après un redémarrage : le registre se reconstruit depuis le journal.**
   - Toute commande `UNKNOWN` au journal, y compris celles que `recover` fait passer de `SENDING` à `UNKNOWN`, rouvre
     une entrée au registre.
   - La requête de réconciliation se reconstruit depuis ce que le journal en garde : la requête (commentaire, numéro
     magique, symbole, volume, type d'ordre, stop, fenêtre) et l'instant de `SENDING`. Aucun code ne construit encore
     de requête depuis une commande signée : ce constructeur vient avec la passerelle et le journal durable du
     jalon 1.7.3.
   - Ce qui ne survit pas : le dernier résultat lu. Si le journal ne garde pas les tickets vus avant l'envoi, une
     correspondance sur les seuls attributs ne peut plus être `PROBABLE` : seuls le commentaire ou un ticket connu
     confirment. C'est plus prudent : une entrée qui attendait une décision humaine doit être relue avant toute
     décision.
   - Le registre n'est donc pas une seconde source de vérité : il se déduit du journal. Cela demande au journal une
     lecture de plus, la liste des commandes `UNKNOWN` avec leur requête et l'instant de leur `SENDING`, que le
     journal durable du jalon 1.7.3 fournira. Le registre gagne une réouverture auditée (`OutstandingBook.reopen`).
   - Cette ADR ne demande ni migration ni branchement réel. Les tests de reprise portent sur la reconstruction depuis
     un double du journal.

## Contrat

La table des transitions est un contrat figé documenté (`docs/contracts/README.md`) : elle ne change que par une ADR,
celle-ci. Reste à savoir si un modèle de `traderia.core.contracts` change de sens, ce qui imposerait une montée de
`CONTRACT_VERSION` et l'export des schémas, comme l'ADR 0034 l'a fait pour un changement de sens à forme inchangée.

**Modèles qui portent un statut de commande.** Un seul : `ExecutionReport` (`orders.py`, champ `status:
CommandStatus`, version 2 depuis l'ADR 0034). `OrderCommand` et `ManagementCommand` n'ont pas de statut : le statut
vit dans le journal des commandes, qui est un port (`CommandJournal`), pas un modèle. Le « journal des statuts » de
`documents.py` (`StrategyStatusChange`) porte les statuts de validation d'une stratégie (`ValidationStatus`), pas
ceux d'une commande : il n'est pas concerné.

**Pourquoi `ExecutionReport` ne change pas de sens.**
- Sa forme et sa validation ne changent pas : mêmes champs, et la même règle « une exécution précise prix et volume »
  pour `FILLED` et `PARTIALLY_FILLED`.
- Un rapport pouvait déjà porter un état établi par la réconciliation : `UNKNOWN → FILLED` existe sur `main`. Cette
  ADR ajoute `PARTIALLY_FILLED` au même chemin, sans changer ce que dit le rapport.
- Le sens de `PARTIALLY_FILLED` reste « exécution partielle, définitive, au volume et au prix exécutés, reliquat clos
  chez le courtier ». C'était déjà vrai sur le chemin direct, puisqu'un ordre au marché part en FOK ou en IOC. La
  règle 2 garantit qu'il le reste sur le chemin de la réconciliation, puisque seul un résultat `final` y mène.
- Aucun producteur d'`ExecutionReport` n'existe encore (constat C4) : aucun document produit n'est à relire.

**Conclusion proposée** : aucune montée de version, aucun schéma modifié. La machine à états de
`docs/contracts/README.md` change par cette ADR.

**Variante, si la coordination ou le propriétaire juge qu'il y a changement de sens.**
- `ExecutionReport` passe à `CONTRACT_VERSION = 3`, à forme inchangée, comme l'a fait l'ADR 0034.
- Les documents v1 et v2 restent lisibles et vérifiables tels quels. Un test le prouve sur un document signé.
- Export des schémas (`scripts/export_schemas.py`), et suite complète sur jeton.
- La coordination a retenu la conclusion sans montée de version (17/12) ; la variante reste écrite pour le
  propriétaire, dont la fusion adopte le texte.

## Tests exigés (écrits avant le code)

- a) Partiel par réponse directe (`SENDING → PARTIALLY_FILLED`, reliquat annulé par l'IOC), et partiel découvert par
  la réconciliation (`UNKNOWN → PARTIALLY_FILLED` seulement si `final`) ; `check_transition` accepte la nouvelle
  transition, et rien ne sort de `PARTIALLY_FILLED`.
- b) `PENDING` : le journal passe de `UNKNOWN` à `SENT`, l'entrée sort du registre, et l'ordre en attente reste lu
  dans l'exposition.
- c) Reliquat ouvert : la commande reste `UNKNOWN`, l'entrée reste au registre et bloque les entrées, jusqu'à la
  clôture du reliquat ; puis `PARTIALLY_FILLED` au volume lu. Cas explicite, cœur du défaut : un `PARTIALLY_FILLED`
  non `final` établi par la réconciliation ne ferme pas le registre (`record` rend `False`, audit
  `order.reconciliation.open`).
- d) Cohérence entre journal, registre et exposition, y compris après une reprise : le registre reconstruit depuis
  un double du journal égale celui d'avant l'arrêt, au dernier résultat près.
- e) Aucun renvoi : aucune requête d'envoi au courtier pendant ni après la réconciliation.
- f) Pendant l'attente, une fermeture, une réduction ou une annulation passent ; un second déplacement de stop sur la
  même position attend.
- Le même jeu pour une `ManagementCommand` de fermeture.
- La recette verticale : son assertion C9 passe de `UNKNOWN` à la règle ci-dessus. C'est un diff d'un test existant,
  soumis avant le commit.

## Conséquences

- Fichiers touchés par la correction : `mt5/dispatch.py`, `mt5/reconcile.py`, `docs/contracts/README.md`, et les
  tests.
- Le registre bloque plus longtemps quand un reliquat reste ouvert : c'est plus prudent, au prix d'entrées refusées
  pendant l'attente.
- C9 reste bloquante avant tout ordre XM, pas pour l'observation, l'interface ni la simulation.
- La reprise réelle dépend du journal durable (1.7.3) ; d'ici là, la passerelle reste non branchée.
- Le rapport d'exécution (`ExecutionReport`) de la partie exécutée n'a pas encore de producteur (constat C4).

## Alternatives écartées

- Régler `PARTIALLY_FILLED` comme `FILLED` : le volume tenu serait faux.
- Garder l'état actuel : le registre et le journal se contredisent, et le reliquat n'est pas suivi.
- Annuler le reliquat d'office : c'est un nouvel ordre décidé par le système ; le propriétaire a retenu l'attente.
- Renvoyer le reliquat : interdit (jamais de renvoi).
- Persister le registre à part du journal : deux sources de vérité, que rien ne réconcilie après un arrêt brutal.
