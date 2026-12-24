# ADR 0048, amendement 2 — Reconnaître une position, et lever une fermeture sans issue prouvée fermée

Statut : **Approuvé** le 2026-12-24, décision du propriétaire du même jour, les deux parties. Texte seul : ni code, ni
migration ; le code suit, essais rouges d'abord. La partie B a besoin de la partie A. Elle sert d'abord en simulation ;
sur XM, elle reste désactivée jusqu'à une preuve en démo.

- **Partie A, une correction de l'amendement 1, déjà accepté.** Le programme reconnaît une position à son numéro, le
  ticket. Or MetaTrader 5 peut changer ce numéro pendant que la position est ouverte. **Le plus grave : une seconde
  fermeture pourrait partir.** Exemple : 0,05 lot ouvert, le programme en ferme 0,02 et perd la réponse. Le numéro
  change. Il ne retrouve plus sa première demande et en envoie une seconde : il reste 0,01 lot, au lieu de 0,03.
- **Partie B, une levée nouvelle.** Une fermeture part, sa réponse se perd, et le stop ferme la position au même
  moment : le compte resterait sans entrée pour toujours. Le blocage se lève quand le courtier prouve que tout est
  fermé. **Si la position est encore ouverte, le programme n'envoie aucune autre fermeture** : seuls le stop et le
  propriétaire la ferment.

Aucun compte n'est touché aujourd'hui : aucun service XM n'existe. La partie A doit être codée avant le premier ordre en
démo XM. Sans la partie B, un compte peut seulement rester bloqué.

# Partie A — Reconnaître la même position

## Contexte

- MetaTrader 5 donne deux numéros à une position. Le **ticket** peut changer lors d'une opération du serveur ; la
  documentation cite la réouverture pour un swap. L'**identifiant** ne change pas pendant la vie de la position, et les
  transactions le portent.
- La documentation ne dit pas clairement si une position rouverte par le serveur garde son identifiant.
- Que XM fasse l'un ou l'autre n'est pas établi : hypothèse nouvelle, `H-XM-POSITION-TICKET`, à observer en démo.
- L'amendement 1 (§ 1) et le code prouvent l'absence par le ticket seul.

*Exemple.* Le compte tient 0,03 lot et une demande est sans issue. Le serveur rouvre la position sous un autre ticket.
Deux lectures ne montrent plus l'ancien : le programme la croit fermée, et les entrées reprennent. Elle est ouverte.

## Décision

1. **Une seule règle, une seule fonction.** Une position lue est celle que l'on cherche si son ticket **ou** son
   identifiant correspond.
2. **L'absence demande deux choses de plus**, dans chacune des deux lectures de l'amendement 1, § 1 :
   - aucune position du compte ne porte ce ticket ni cet identifiant ;
   - **toute position encore ouverte vient d'une autre entrée signée**, et le programme sait laquelle.

   Une position qu'il ne sait pas rattacher, ou qui vient de la même entrée, est peut-être celle qu'il cherche, rouverte
   sous d'autres numéros. Elle maintient le blocage, avec une alerte.
3. **Comment une position se rattache à une entrée.** Son identifiant donne son ordre d'ouverture. C'est cet ordre que
   l'on compare, jamais la position : son stop et son volume changent pendant sa vie.
   - L'ordre est celui d'une **autre** entrée si son numéro est celui que le courtier a rendu pour elle. Si cette
     réponse s'est perdue, il faut son commentaire, et le même symbole, le même sens, le même volume et le même stop.
   - Pour la **même** entrée, le moindre signe suffit : le numéro, ou le seul commentaire.
4. **Après une levée, une position reparaît** si elle porte l'un des deux numéros, si elle vient de la même entrée, ou
   si elle est inconnue.
5. **Une demande au courtier vise le ticket relu juste avant**, comme aujourd'hui.
6. **Une fermeture ou un déplacement de stop déjà signé se retrouve par les deux numéros.** Un ticket changé ne permet
   donc ni seconde fermeture, ni second déplacement de stop. Leur verrou devient commun aux deux numéros : sans cela,
   deux demandes sous deux tickets ne s'attendraient pas.
7. **Une sortie due suit la position**, même après un redémarrage, et ne finit pas parce que le ticket a changé.
8. L'identifiant s'écrit à côté de la commande signée et dans le journal des sorties. Le contrat de la commande ne
   change pas.

**Comment le propriétaire en sort.** Pour une position ouverte à la main : il la ferme lui-même dans MetaTrader 5. Hors
arrêt d'urgence « tout fermer », le programme ne la ferme jamais. Dès les deux lectures suivantes, elle ne compte plus
et le blocage finit, si le reste est prouvé. S'il veut la garder, les entrées du programme attendent sur ce compte. Si
la preuve n'arrive jamais, il reste la quarantaine (ADR 0057, si elle est adoptée).

**Ce qu'elle remplace** : dans l'amendement 1, « absente » et « la position reparaît » se lisent avec cette règle. Tout
le reste de l'amendement 1 demeure.

## Conséquences

- **Positif** : une position ouverte ne passe plus pour fermée, ni ici, ni pour les sorties.
- **Négatif** : une position ouverte à la main sur ce compte retient toute levée. Le programme la signale déjà comme une
  anomalie.
- **Négatif** : le point 8 demande une migration. Aucune base persistante sans un accord distinct.
- **Prérequis** : le numéro d'ordre du courtier doit être écrit avec l'issue de chaque entrée. Il ne l'est pas encore.
- **Limite** : si un ticket change, **toutes les entrées du compte sont refusées tant que cette position est ouverte**.
  Le registre compare les volumes des transactions, rangés par identifiant, aux positions, rangées par ticket. Il ne les
  retrouve pas et refuse de calculer le risque. C'est le bon côté. Le corriger demande de changer un contrat figé, donc
  un texte à part. Les fermetures ne lisent pas ce registre.
- La liste complète des endroits, justes ou non, est dans l'annexe, à la fin.

## Tests exigés, rouges d'abord

Le faux courtier devra savoir changer un ticket, avec ou sans l'identifiant : aujourd'hui, il rend les deux égaux.

| Cas | Attendu |
| --- | --- |
| Demande sans issue ; le ticket change, l'identifiant reste ; deux lectures | bloqué |
| Le même ; les deux numéros changent, le commentaire est perdu | bloqué ; alerte : position inconnue |
| **Le même ; les deux numéros changent, notre commentaire reste, réponse d'ouverture connue ou perdue** | bloqué |
| Position restante dont le stop a été resserré et le volume réduit ; elle vient d'une autre entrée | reconnue ; levée |
| Position ouverte à la main ; puis le propriétaire la ferme | bloqué, puis levée |
| Après une levée, une position inconnue apparaît ; ou une position de la même entrée | entrées retenues ; alerte critique |
| Position vraiment fermée ; une autre position du programme reste ouverte | levée |
| Sortie due ; le ticket change avant la fermeture ; ou pendant un redémarrage | elle reste due ; la fermeture vise le nouveau ticket |
| Première fermeture sans issue, entière ou partielle ; le ticket change | aucune seconde fermeture |
| Deux fermetures demandées en même temps, sous l'ancien et le nouveau ticket | une seule est signée |
| Déplacement de stop sans issue ; le ticket change | aucun autre déplacement de stop |
| Le ticket change deux fois | les mêmes résultats |
| Ticket jamais changé | aucun résultat existant ne change |

# Partie B — Une fermeture sans issue, position prouvée fermée

## Contexte

- Une fermeture sans issue (`UNKNOWN`) bloque les entrées du compte sans limite de durée. L'amendement 1 l'a gardé
  ainsi : « Les étendre serait une autre décision. »
- Quand le stop ferme la position en premier, le courtier refuse la fermeture. Si ce refus se perd, l'historique ne
  montre aucune trace d'elle. Or une absence de trace ne prouve rien : le blocage dure.
- La question utile n'est plus « ma fermeture a-t-elle été exécutée ? », mais « la position est-elle fermée en
  entier ? ». Le courtier peut répondre à celle-là.

*Exemple.* Le compte tient 0,03 lot. Le programme envoie la fermeture et perd la réponse. Le stop ferme les 0,03 lot.
L'historique montre 0,03 ouvert et 0,03 fermé par le stop : tout est fermé, les entrées peuvent reprendre.

## Décision

### 1. La règle

Une fermeture, entière ou partielle, restée `UNKNOWN` cesse de bloquer les entrées du compte quand **les deux preuves**
sont réunies :

| Preuve | Ce qu'elle exige |
| --- | --- |
| **La position est absente** | les deux lectures de l'amendement 1, § 1, **corrigées par la partie A**, commencées après le passage à `UNKNOWN` |
| **Tout son volume est fermé** | toutes les transactions de son **identifiant**, lues sans erreur après la seconde lecture. Le volume sorti égale **exactement** le volume entré. Ce volume est celui que l'ordre d'ouverture dit exécuté, et cet ordre est terminé |

- **L'historique se lit sans filtre**, surtout pas celui de notre numéro magique : une fermeture faite à la main n'a pas
  ce numéro.
- **Comptent comme sorties** : une fermeture, et une fermeture par une position opposée (`OUT_BY`), chacune pour la
  position qu'elle nomme. L'erratum 1 de l'ADR 0056 dit seulement « les fermetures » : la même définition y servira.
- **Toute autre transaction de cette position est un doute** : annulée par le courtier (`BUY_CANCELED`,
  `SELL_CANCELED`), retournement, sens inattendu, type inconnu. Le blocage reste.
- Peu importe qui a fermé : le stop, le programme, le gardien ou le propriétaire.
- « Le volume que l'ordre dit exécuté » dépend de `H-XM-ORDER-REMAINDER`. Dans les cas étudiés, une erreur sur ce point
  prolonge le blocage, sans le lever à tort.

**Au moindre doute, le blocage reste** : transaction absente ou en retard, volume qui ne tombe pas juste, erreur de
lecture, liaison coupée, position revue. Une lecture en échec ne vaut jamais « tout est fermé ».

### 2. Jamais de seconde fermeture

- La levée n'envoie rien et ne signe rien. Elle constate.
- Tant que la première fermeture est sans issue, le programme n'en prépare aucune autre pour cette position. C'est déjà
  la règle. **La position n'a alors que son stop chez le courtier**, et le gardien s'il est chargé. Le gardien et le
  propriétaire gardent leurs moyens de fermer.
- La première peut encore arriver en retard chez le courtier. Elle vise le numéro d'une position fermée : elle doit être
  refusée, sans ouvrir de position inverse. **Sur XM, c'est une hypothèse** (`H-XM-CLOSE-BY-TICKET`). Le code peut
  servir en simulation. **Sur XM, il reste désactivé** jusqu'à la preuve par un ordre de démo que le propriétaire a
  autorisé.

### 3. Qui agit

Sur XM, la première ligne ne vaut qu'après cette preuve. Avant elle, le blocage reste et le propriétaire décide.

| Situation | Le programme | Le propriétaire |
| --- | --- | --- |
| Les deux preuves sont là | il lève le blocage, seul, et l'écrit | rien |
| Une preuve manque | il relit à chaque passage et alerte ; les entrées restent bloquées | il peut regarder son terminal |
| La position est encore ouverte | il n'envoie pas de seconde fermeture ; il alerte | il peut la fermer dans MetaTrader 5 ; la preuve suit |
| La preuve n'arrive jamais | il reste bloqué | il décide : relancer, retirer ou mettre en quarantaine (ADR 0057, si elle est adoptée) |
| La position reparaît après la levée | il retient toutes les entrées du compte ; alerte critique | il la ferme dans MetaTrader 5 |

**Aucun document signé ne remplace la preuve du courtier.**

### 4. Si la position reparaît, ou après un redémarrage

- « Reparaît » se lit selon la partie A, point 4.
- La retenue des entrées ne finit qu'avec **les deux preuves du § 1, refaites en entier** : deux lectures et un
  historique, tous commencés après la réapparition ou le redémarrage. C'est plus strict que l'amendement 1, § 4.
- L'amendement 1 laisse toujours partir une fermeture. Ici, la première est sans issue : le programme n'en envoie pas de
  seconde (§ 2).

### 5. Ce qu'une levée permet à l'échelle du compte

**Cela complète une phrase déjà adoptée.** L'ADR 0056, § 4, n'admet qu'une exception pour rendre le droit commun
d'ouvrir : un déplacement de stop levé. Sans la phrase qui suit, le compte rouvrirait pour lui-même, mais ne pourrait
jamais rendre ce droit, et les autres comptes resteraient arrêtés.

> Une commande `UNKNOWN` qui a sa levée écrite en base ne compte plus comme sans issue, ni comme non terminée, pour
> rendre le droit commun d'ouvrir (ADR 0056) ou retirer le nom d'un compte (ADR 0055, si elle est adoptée). Toutes les
> autres preuves restent exigées.

### 6. Ce qui ne change pas

- **La fermeture reste `UNKNOWN` au journal.** Aucune issue n'est inventée. La levée est un fait à part.
- Si une lecture établit l'issue de la fermeture elle-même, c'est elle qui s'applique, comme aujourd'hui.
- Une entrée ou une annulation sans issue bloque comme aujourd'hui, même si une fermeture est levée.
- `SENDING` n'est jamais levé.
- Les sorties des autres positions ne lisent ni le blocage, ni la levée.

### 7. Où la levée est écrite

- Une ligne en ajout seul : la commande, le compte, l'identifiant et le ticket de la position, les deux lectures, les
  numéros des transactions, le volume ouvert et le volume fermé. Ni numéro de compte, ni serveur.
- Une seule voie d'écriture, ouverte au connecteur seul, sous son bail. La base revérifie : fermeture de ce compte, même
  position, dernier état `UNKNOWN`, deux lectures distinctes à 10 secondes au moins, volumes égaux et non nuls.
- La base ne relit pas le courtier : elle croit le connecteur, comme pour chaque changement d'état.
- Cela demande une migration, qui réécrit `tia.move_command` : elle prend son rang après celle de l'amendement 1. Aucune
  base persistante sans un accord distinct.

## Conséquences

- **Positif** : un stop touché au même moment qu'une fermeture ne condamne plus un compte, ni les autres.
- **Négatif** : une règle de plus dans la fonction la plus sensible du journal.
- **Limite** : le retard réel de l'historique chez XM n'est pas mesuré. Il retarde la levée ; il ne la rend pas fausse.
- **Limite** : la coupure brève décrite dans l'amendement 1 vaut ici aussi. Les transactions exigées en plus la rendent
  moins dangereuse : une liste vide à tort ne suffit plus.

## Tests exigés, rouges d'abord

| Cas | Attendu |
| --- | --- |
| Fermeture sans réponse, stop touché ; deux lectures sans la position ; 0,03 ouvert, 0,03 fermé | levée écrite ; une entrée part ; la fermeture reste `UNKNOWN` |
| Le même, transaction du stop pas encore visible, puis visible | bloqué, puis levé |
| **Fermeture perdue ; le serveur ferme et rouvre la position sous un autre ticket ; 0,03 ouvert, 0,03 fermé ; la réouverture tarde dans l'historique** | bloqué |
| **Fermeture du propriétaire à la main, sans notre numéro magique** | levée, par les mêmes preuves |
| **Transaction de sortie annulée ensuite par le courtier** | bloqué |
| Fermeture par une position opposée, volumes exacts | levée |
| 0,03 ouvert, 0,02 fermé, liste vide | bloqué |
| Plus de volume fermé qu'ouvert ; transaction de sortie du mauvais sens ; type inconnu | bloqué ; alerte |
| Transaction d'ouverture absente ; ordre d'ouverture dont un reste attend encore | bloqué |
| Erreur pendant la lecture de l'historique | bloqué |
| Historique complet, une seule lecture de l'absence ; ou deux à 9,9 s | bloqué |
| Fermeture partielle sans réponse, puis le stop ferme le reste | levée, si la somme est exacte |
| Fermeture partielle sans réponse, position encore ouverte | bloqué ; aucune seconde fermeture |
| Pendant tous ces cas : nombre de fermetures envoyées pour cette position | une seule |
| La fermeture en retard arrive après la levée | refusée par le faux courtier ; aucune position ouverte |
| La position reparaît après la levée ; puis deux lectures sans elle, historique non relu | entrées retenues ; alerte critique ; aucune fermeture envoyée |
| Le même, puis les deux preuves refaites ; même chose après un redémarrage | entrées libres |
| **Fermeture levée, compte prouvé à plat** | il rend le droit commun ; un autre compte ouvre |
| Une autre commande du compte est sans issue | entrées bloquées |
| Fermeture encore `SENDING` | refus de la base |
| Écriture par un autre rôle ; bail perdu ; autre position ; autre compte | refus de la base |
| Compte XM, preuve de `H-XM-CLOSE-BY-TICKET` absente | la levée est désactivée ; bloqué |
| Sortie d'une autre position pendant chacun de ces cas | elle part |

## Alternatives écartées

- **Garder le blocage sans fin** : un compte condamné par un cas ordinaire. La quarantaine l'écarterait pour toujours.
- **Se contenter des deux lectures**, comme pour un stop : une liste vide à tort laisserait croire la position fermée.
- **Écrire « exécutée » ou « échouée »** : ce serait inventer une issue que le courtier n'a pas donnée.
- **Envoyer une seconde fermeture pour voir** : si la position est encore ouverte, elle peut fermer deux fois.
- **Laisser le propriétaire lever le blocage par signature** : contraire à l'ADR 0048. Une signature n'est pas une
  preuve.

# Questions posées au propriétaire

Réponse du 2026-12-24 : oui aux deux.

**Question A. Acceptez-vous que le programme reconnaisse une position par ses deux numéros, et qu'il garde le blocage
devant une position ouverte qu'il ne sait pas rattacher à une autre entrée ?** Je recommande oui.
- Avec un oui, l'amendement 1 est corrigé avant que son code soit publié.
- Avec un non, une position dont le numéro change pourrait recevoir une seconde fermeture, ou passer pour fermée.

**Question B. Quand une fermeture reste sans réponse, acceptez-vous que les entrées reprennent dès que le courtier
prouve que toute la position est fermée, y compris pour rendre le droit commun aux autres comptes ?** Je recommande oui.
- Avec un oui, le programme lève seul ce blocage, en simulation d'abord. Sur XM, il attendra la preuve en démo.
- Avec un non, ce compte reste sans entrée jusqu'à une quarantaine, qui l'écarte pour toujours.

Source : propriétés d'une position, https://www.mql5.com/en/docs/constants/tradingconstants/positionproperties

# Annexe — Tout ce qui reconnaît une position dans le programme

Lu dans `main` (9b7d019b), le 2026-12-24, sans rien exécuter.

**Le défaut.** MetaTrader 5 donne deux numéros à une position. Le **ticket** peut changer pendant sa vie : la
documentation cite la réouverture lors d'un swap. L'**identifiant** ne change pas pendant la vie de la position. Le
programme ne regarde souvent que le ticket. Que XM change un ticket n'est pas établi (`H-XM-POSITION-TICKET`, hypothèse
nouvelle).

**Aujourd'hui, aucun compte n'est touché** : aucun service XM n'existe. Le faux courtier rend toujours les deux numéros
égaux (`mt5/fake_broker.py:1255`) : aucun essai actuel ne peut voir ce défaut.

## À corriger

| Endroit | Ce qui se passe si le ticket change | Gravité |
| --- | --- | --- |
| `control/absence.py:69, 84, 131` | deux lectures « prouvent » absente une position encore ouverte | grave : toute preuve d'absence s'y appuie |
| `control_service/exit_recovery.py:207` | la sortie due est notée terminée, position ouverte. Fin de semaine, durée de détention et arrêt demandé la redécident au passage suivant sous le nouveau ticket ; une décision prise une seule fois serait perdue | grave |
| `control/exits.py:123` | une seule lecture sans l'ancien ticket suffit à dire « terminé » pour ce passage | grave, même cause |
| `storage/db/records.py:573`, appelé par `control/exit_issuance.py:333` | les fermetures déjà signées se cherchent par ticket : une première fermeture sans issue n'est pas vue, une **seconde** peut partir | **la plus grave pour le compte** |
| `storage/db/records.py:567` | le verrou qui fait passer deux fermetures l'une après l'autre est pris par ticket : sous deux tickets, elles ne s'attendent plus | grave |
| `control/exit_book.py:222, 300` | le carnet des sorties a une ligne par ticket : la suite des essais repart de zéro | moyen |
| `control/exit_store_pg.py:129, 147` | le journal des sorties n'écrit que le ticket : après un redémarrage, une sortie due ne se rattache plus à sa position | grave |
| `mt5/settlement.py:60, 87` | déplacement de stop sans issue : la position paraît absente, puis « prouvée » absente | grave |
| `mt5/reconcile.py:419` et `mt5/dispatch.py:315` | un déplacement de stop sans issue ne retient plus le suivant ; l'ancien pourrait encore élargir le stop | grave |
| `mt5/dispatch.py:331` et `mt5/modifications.py:62` | le verrou entre deux déplacements de stop est pris par ticket | grave |
| `storage/db/command_journal.py:197` et `mt5/modifications.py:73` | le délai entre deux déplacements de stop repart de zéro | faible |
| `cycles/deals.py:225` | compare l'identifiant des transactions au ticket des positions : désaccord, donc **aucune entrée** tant que la position est ouverte | sûr, mais bloquant |
| `control_service/ledger.py:192` | même comparaison ; le contrôle précédent refuse avant elle | sûr aujourd'hui |
| `control/durable/gap_proof.py:326` | un ordre exécuté paraît sans position : la preuve est refusée | sûr ; aucun service ne l'emploie |
| `mt5/fake_broker.py:1255` | rend toujours les deux numéros égaux | à étendre, pour les essais |

`core/contracts/account.py:36` : l'état d'une position, contrat figé, n'a que le ticket. Corriger les trois lignes
« sûr » qui le lisent demandera un champ de plus, donc un texte et une montée de version à part. Elles échouent du bon
côté : elles peuvent attendre.

## Juste aujourd'hui

| Endroit | Pourquoi c'est juste |
| --- | --- |
| `mt5/prepare.py:188, 333, 345` | la demande au courtier vise le ticket relu juste avant ; ticket disparu : refus certain, la sortie reste due |
| `mt5/adapter.py:328` | transmet ce ticket ; c'est lui que le courtier attend |
| `control/exit_issuance.py:186, 284, 331` et `runtime/exit_sending.py:164, 169` | trouvent la position dans la lecture du moment pour la signer ; ticket disparu : rien n'est signé. La décision d'avant, elle, est à corriger (plus haut) |
| `mt5/scheduler.py:84` et `mt5/rate_limit.py:156` | comparent la demande à la position qui vient d'être relue ; un écart donne le régime le plus strict |
| `control_service/mandate_exits.py:63, 84` et `session_closing.py:45` | décident sur la lecture du passage, toutes positions comprises |
| `control_service/loop.py:126, 392` et `control/exits.py:84` | transportent le ticket sans rien prouver |
| `control/risk/assemble.py:282` | un ordre et sa position sont comptés deux fois au pire : plus prudent |
| `mt5/reconcile.py:177` | emploie déjà l'identifiant |
| `cycles/deals.py:189` et la vue de l'écran (migration 0019) | groupent les transactions par l'identifiant que le courtier leur donne |
| `mt5/adapter.py:741` | filtre les transactions par ce même identifiant ; l'appelant doit donc passer l'identifiant, jamais le ticket. Aucun service ne l'appelle ainsi aujourd'hui |
| `mt5/translate.py:189, 388` | copie les valeurs du courtier |
| `runtime/simulated_ports.py:179` | liste des tickets pour le journal de fin |
| `mt5/observation.py:490`, ordres en attente partout | tickets de transactions et d'ordres, pas de positions |
| `lab/` | numéros propres à la simulation, sans courtier |
| Gardien, `Guardian.mq5:653, 692` | relit chaque ticket juste avant d'agir. **Une limite** : le délai avant de fermer une position sans stop repart de zéro si le ticket change |

## Sources

- Propriétés d'une position : https://www.mql5.com/en/docs/constants/tradingconstants/positionproperties
- Propriétés d'une transaction : https://www.mql5.com/en/docs/constants/tradingconstants/dealproperties
