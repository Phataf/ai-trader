# Boucle du service de contrôle simulé

Pour la **simulation** seulement : base de type `SIMULATION` et courtier factice. Code :
`traderia.control_service.loop`. `traderia-runtime` la lance, pour une session (`service-simule.md`).

## Un passage

1. Cotations.
2. Reconstruction de la passerelle, si elle est fermée.
3. Balayage des commandes échues, à sa période.
4. Lecture des positions.
5. Sorties dues, puis celles que le mandat vient d'exiger.
6. Issues inconnues, puis réouverture aux entrées.
7. Vérification d'intégrité, à sa période.
8. Registre du compte.
9. Intentions.
10. Photographie du compte, pour l'écran.
11. Battement.

Les sorties passent toujours avant ce qui ne sert qu'aux entrées. Les réglages sont dans
`config/ops/simulation-loop.yaml` et la période de l'intégrité dans `config/ops/simulation-control.yaml`.

## Ce que disent les journaux

| Événement | Sens | Que faire |
| --- | --- | --- |
| `loop.step_failed` | une étape a échoué ; le passage a continué et se dit dégradé. `INTENTS` : la file des intentions n'a pas pu être lue ou une intention n'a pas pu être menée au bout ; une file vide n'est pas un échec | lire l'événement précédent, qui dit pourquoi |
| `loop.exits_held` | des sorties dues n'ont pas pu partir ; elles restent dues et seront retentées | voir `why` |
| `loop.exits_still_due` | des sorties ont été traitées à ce passage mais restent dues : essai suivant attendu, issue inconnue, envoi refusé ou annulé, ou fermeture faite dont l'absence n'est pas encore prouvée | rien pendant quelques passages après une fermeture ; si elle dure, lire `runtime.exit_advice_alert` et l'état de la dernière commande |
| `loop.exit_defect` | un défaut pendant les sorties, mis de côté le temps que les autres partent ; `loop.account_stopped` suit | voir la ligne suivante |
| `loop.account_stopped` | défaut : le compte est arrêté, sans battement | arrêter le service, garder le journal, prévenir la coordination |

`why` vaut `GATEWAY_CLOSED` (journal des commandes à reconstruire), `NO_CURRENT_PRICE` (marché fermé, source en échec ou
prix trop vieux) ou `POSITIONS_UNREAD`. `longest_wait_seconds` compte depuis l'instant où la sortie est devenue due.

**Un passage est dégradé tant qu'une sortie reste due**, même si aucune étape n'a échoué. Après une fermeture exécutée,
l'écran reste donc dégradé une dizaine de secondes : il faut deux lectures des positions, à 10 s au moins, pour prouver
que la position n'existe plus. Aucune entrée ne part pendant ce temps (règle « sortie due »).

## Fermetures exigées par le mandat

Code : `traderia.control_service.mandate_exits`. Aucune règle nouvelle : le mandat et `control/risk/rules.py` décident.

| Règle du mandat | À fermer |
| --- | --- |
| `weekend_positions_allowed: false` | toutes les positions, dès vendredi 18:00 UTC et tout le week-end |
| la même, heure limite ou décalage du serveur inconnu | toutes, dès vendredi 00:00 UTC |
| `max_holding_days: N` | la position, N jours calendaires après son ouverture |
| `max_holding_days: 0` | la position, dès son ouverture : lecture littérale |
| `max_holding_days` absent | rien : la règle de la stratégie n'est appliquée par personne |

| Événement | Sens | Que faire |
| --- | --- | --- |
| `mandate_exits.decided` | des sorties viennent d'être inscrites, avec leur motif | rien |
| `mandate_exits.no_mandate` | aucun mandat, plusieurs, ou registre illisible : rien n'est décidé | lire `signed_mandate.unread` ou `register_mandate_ambiguous` ; sinon, faire signer un mandat |
| `mandate_exits.foreign_position` | une position d'un autre programme : jamais fermée par ce service | dire au propriétaire laquelle, par son ticket |
| `mandate_exits.holding_unknown` | l'heure d'ouverture est refusée, et le mandat fixe une durée maximale : elle ne se compte pas | surveiller ces positions ; voir « Quand l'heure du serveur est refusée » |

- Le mandat lu est le dernier signé, **même expiré**. C'est admis pour la simulation seulement : la décision du
  propriétaire sur un mandat expiré ne couvre que la comptabilité. Pour XM, la question reste ouverte.
- L'heure de 18:00 UTC est une hypothèse (`H-XM-SESSION-FRI-CUTOFF`).
- Une position sans stop, un budget de perte épuisé ou un ordre en attente échu ne sont pas traités ici.

## Sortie due : signée, puis envoyée

Code : `traderia.runtime.exit_sending`. Pour chaque sortie due que la boucle laisse partir : une lecture des positions
et des ordres, l'avis du suivi des sorties (`next_step`), puis, sur l'avis « nouvelle commande » seulement, une
fermeture signée par l'émetteur des sorties et envoyée par le répartiteur. Aucun seuil ni refus n'est écrit ici.

| Événement | Sens | Que faire |
| --- | --- | --- |
| `runtime.exit_target_unread` | les positions n'ont pas pu être lues, ou le terminal, la session ou la base du quota manque : rien n'est signé | rien ; la sortie reste due au passage suivant |
| `runtime.exit_orders_unread` | la liste des ordres en attente manque, ou montre un ordre inconnu ; la fermeture part quand même, si le terminal répond encore | retirer à la main dans MetaTrader 5 un ordre que le programme ne connaît pas |
| `runtime.exit_price_unread` | le prix n'a pas pu être lu, ou il est impossible (nul, négatif, croisé) : rien n'est signé | rien ; la sortie reste due au passage suivant |
| `runtime.exit_command_unread` | l'état de la commande précédente n'a pas pu être lu : rien n'est signé | vérifier la base ; la sortie reste due, ne jamais fermer en renvoyant à la main |
| `runtime.exit_advice_alert` | le suivi demande une alerte, par exemple une issue inconnue à réconcilier | lire la commande au journal ; ne jamais renvoyer à la main |
| `runtime.exit_not_signed` | l'émetteur a refusé, avec son `code` | lire `management_command.refused` ; la sortie reste due |
| `runtime.exit_signing_failed` | signature, contrat ou base en échec : rien n'est envoyé | vérifier la clé et la base ; la sortie reste due |

- **Une issue inconnue n'est jamais signée deux fois.** Une fermeture sans réponse reste `UNKNOWN` jusqu'à sa
  réconciliation, même si la position est toujours là.
- Le motif est celui que porte le carnet : `HOLDING_RULE` pour une fermeture du mandat.

## Ouverture du registre d'un compte neuf

Code : `traderia.control_service.register_opening`. Elle se fait au démarrage, avant le premier passage, et n'écrit
qu'une fois : le capital d'ouverture, pris dans le mandat signé, et le premier état. Au démarrage suivant, elle retrouve
le registre et ne change rien, même si le mandat a expiré. Un refus empêche le démarrage : `register_opening.refused`
porte un code.

| `code` | Sens | Que faire |
| --- | --- | --- |
| `MANDATE_MISSING` | aucun mandat signé ne cite ce compte, ou plusieurs | vérifier le compte déclaré ; sinon, faire signer un mandat |
| `MANDATE_EXPIRED` | compte neuf, mandat déjà expiré | faire signer un mandat pour cette session |
| `OTHER_MANDATE` | ce compte a déjà un registre sous un autre mandat | nouvelle session, avec un nouveau compte simulé et son mandat |
| `CAPITAL_DIFFERS` | registre ouvert avec un autre capital que celui du mandat | nouvelle session ; ne pas modifier le registre |
| `ACCOUNT_NOT_NEW` | le compte a déjà vécu et n'a pas de registre | nouvelle session, avec un nouveau compte simulé ; ne jamais réparer le registre à la main |
| `REGISTER_DAMAGED` | le registre ne commence pas par son ouverture | garder la base et le journal, prévenir la coordination |
| `READ_FAILED` | une lecture manque, ou celle du compte est trop vieille ou étrangère | lire l'événement précédent, corriger, relancer |
| `CYCLE_REFUSED` | le premier cycle du mandat n'a pas commencé, est fini, ou a une clause que rien n'applique | lire `cause` ; attendre le début du cycle, ou faire signer un autre mandat |
| `CONFLICT` | un autre écrivain est passé deux fois devant | vérifier qu'un seul service tourne, puis relancer |
| `WRITE_FAILED` | écrit ou non, on ne le sait pas | relancer : l'ouverture relit avant d'écrire |

Deux démarrages au même instant sur le même compte, sous deux mandats différents, ne sont pas exclus par la base :
une session, un compte.

## Quand l'heure du serveur est refusée

Une heure refusée bloque les entrées, pas les fermetures. Aucune heure n'est devinée.

- **Arrêt demandé** : tout se ferme, avec le ticket, le volume et le prix. Aucune heure n'est lue.
- **Fermeture due** : elle part si le prix est prouvé vivant. Son repère brut doit avoir changé, pour ce symbole, depuis
  moins que `sending.quote_max_age_seconds`. La première lecture après un démarrage ne prouve rien. Rien n'est signé
  avant cette preuve.
- **Annulation** : elle ne lit ni prix, ni caractéristiques du symbole.
- **Entrée** et **déplacement de stop** : refusés (`PRICE_UNDATED`). Le stop déjà posé reste chez le courtier.
- **Durée maximale** : elle n'est pas comptée tant que l'heure d'ouverture est refusée. Le compte se dit dégradé.
- **Vendredi, écart inconnu** : la règle du mandat ferme tout dès 00:00 UTC, comme dans le tableau plus haut. Une seule
  lecture manquée de l'écart suffit, et une sortie inscrite ne s'efface pas. En simulation, l'écart est toujours connu.
  Le propriétaire doit trancher cette règle avant tout service sur un compte XM.
- **Ordre en attente** : refusé si son échéance tombe après un changement d'heure aux États-Unis ou en Europe
  (`EXPIRY_CROSSES_CLOCK_CHANGE`), ou si la base des fuseaux manque sur le poste (`EXPIRY_CLOCK_UNKNOWN`).

| Événement | Sens | Que faire |
| --- | --- | --- |
| `held_positions.opening_hour_refused` | l'heure d'ouverture de ces positions vient d'être refusée ; `opening_hour_back` nomme celles dont l'heure est de nouveau lue ; une position fermée entre-temps n'y figure pas | rien, sauf si cela dure |
| `simulated_steps.server_offset_unread` | l'écart du serveur n'a pas pu être lu : il compte comme inconnu | rien, sauf si cela dure |
| `undated_price.waiting` | une fermeture attend la preuve que son prix vit | rien pendant quelques passages |
| `undated_price.still` | critique : ce prix n'a pas changé depuis `waited_seconds` ; redit chaque minute | vérifier la liaison et si le marché est ouvert ; la sortie reste due et part au premier changement |
| `undated_price.alive` | l'attente est finie | rien |

Un futur service XM doit brancher deux pièces : `PriceReader.ready` sur `SignedExitSender` (`price_ready`), et
`HeldPositions` sur l'étape du mandat. Sans la première, la préparation refuse quand même un prix non prouvé, mais après
avoir signé.

Pas encore fait : compter la durée depuis notre propre ordre, attendre avant la fermeture du vendredi, suivre le budget
de perte pendant le doute, et le dire à l'écran.

## Limites

- **Sans prix à jour, une fermeture due ne part pas.** Le courtier factice l'exécuterait au dernier prix connu, donc à
  un prix inventé. Chez un vrai courtier, le serveur a son propre prix et une sortie part toujours : la boucle refuse
  donc toute base d'un autre type que `SIMULATION`.
- L'âge du prix se relit avant chaque fermeture et chaque intention. Un passage plus long que `quote_max_age_seconds`
  retient donc les suivantes jusqu'au passage d'après, et se dit dégradé.
- **Sans prix entre vendredi 18:00 et la fermeture du marché, la position passe le week-end**, avec son seul stop.
  L'alerte la nomme à chaque passage, et elle part au premier prix. Un service arrêté vendredi soir ne ferme rien.
- **Après l'arrêt sur un défaut, plus aucune sortie ne part.** L'alerte les nomme par ticket. Seuls les stops déjà
  posés chez le courtier protègent encore les positions. Si le défaut vient d'une sortie, les autres partent d'abord, le
  mandat est lu, et celles qu'il exige sont inscrites au carnet et envoyées avant l'arrêt.
- Une vérification d'intégrité lente retarde jusqu'au passage suivant une sortie décidée pendant qu'elle tourne. Sa
  durée est au compte rendu du passage.
- Un compte arrêté sur un défaut n'écrit plus de battement, et deux vues le montrent différemment. L'écran garde le
  dernier état écrit et le marque « Périmée » au-delà de 120 s ; il ne déduit jamais un arrêt de l'âge.
  `traderia ops status` dit le service dégradé à partir de 30 s, puis arrêté à partir de 60 s
  (`config/ops/heartbeat.yaml`).
