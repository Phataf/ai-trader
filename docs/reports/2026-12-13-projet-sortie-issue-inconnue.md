# Projet : une fermeture à l'issue inconnue, position toujours ouverte

Statut : **proposition**, chantier 1, 2026-12-13, pour décision du propriétaire. Aucun code, aucune règle changée.

## Problème

La réponse du courtier à une fermeture se perd. La commande devient `UNKNOWN`. Les relectures montrent la position
toujours ouverte et aucune trace de l'ordre. La règle actuelle demande alors de réconcilier, avec une alerte, sans limite
de temps : seul un humain débloque la sortie. Cela contredit votre décision « aucune sortie bloquée ». Le gardien ne ferme
de lui-même que sous un verrou `CLOSE_ALL_AND_LOCK` ou selon ses propres protections.

## Proposition

Le contrôle pourrait signer une **nouvelle** fermeture, sous un nouvel identifiant, si toutes ces conditions sont réunies :

1. la commande inconnue est une fermeture **totale** (`CLOSE`) et son échéance est passée ;
2. trois lectures réussies, espacées de 10 s au moins, montrent la même position, du même côté et au même volume ;
3. à chaque fois, aucun ordre correspondant, ni en attente ni dans l'historique ;
4. la nouvelle commande vise **le ticket de la position**, au volume relu.

L'ancienne commande reste `UNKNOWN` : rien ne prouve qu'elle n'est pas partie. Une alerte est envoyée. Les entrées
restent bloquées. Les valeurs (trois lectures, 10 s) sont à confirmer.

## Risque d'ouvrir une position inverse

Le danger est que les deux demandes arrivent au courtier.

| Cas, compte en couverture (hedging) | Réponse attendue de MT5 |
| --- | --- |
| La position est déjà fermée par l'autre demande | Refus `POSITION_CLOSED` (10036) |
| Les deux demandes sont traitées en même temps | Refus `CLOSE_ORDER_EXIST` (10039) |
| Il reste moins que le volume demandé | Refus `INVALID_CLOSE_VOLUME` (10038) |
| La demande **ne porte pas** le ticket | **Position inverse ouverte** |

Une demande qui porte le ticket ne peut donc pas, d'après ces codes, ouvrir de position. Le contrat exige déjà ce ticket ;
la passerelle devra refuser toute fermeture construite sans lui. Sur un compte en compensation (netting), la protection
serait moindre, mais ces comptes sont refusés.

**Non prouvé sur XM.** Le faux courtier reproduit deux de ces refus parce que nous l'avons écrit ainsi. Il faudrait le
vérifier en démo, avec votre accord distinct : fermer deux fois le même ticket et constater le second refus. D'ici là, la
règle actuelle reste en place.

## Textes à changer

- `docs/contracts/README.md`, après « `UNKNOWN` n'est jamais renvoyé automatiquement. », ajouter : « Exception : une
  fermeture totale restée sans trace peut être suivie d'une nouvelle commande de fermeture du même ticket, aux conditions
  de l'ADR … ; l'ancienne reste `UNKNOWN`. »
- ADR 0005 : un amendement serait utile dans tous les cas. Il dit encore qu'un ordre introuvable à l'échéance devient
  `FAILED`. Le code est plus strict : il le laisse `UNKNOWN`, car l'absence de trace ne prouve rien.
- Aucun contrat de données, aucun schéma et aucune base à modifier pour la règle elle-même.

## Décisions demandées

1. Acceptez-vous cette exception, une fois le second refus constaté en démo ?
2. Sinon, confirmez-vous qu'une telle sortie attend un humain ?
