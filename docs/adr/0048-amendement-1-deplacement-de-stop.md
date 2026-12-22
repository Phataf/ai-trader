# ADR 0048, amendement 1 — Un déplacement de stop sans issue cesse de bloquer les entrées quand la position a disparu

Statut : **Approuvé le 2026-12-22**. Le choix B est décidé par le propriétaire le même jour ; ce texte en fixe les
règles. Code : tests d'abord, dans une PR à part, avec sa migration.

La décision, mot pour mot : « Pour l'ADR 0048, je retiens le choix B limité aux déplacements de stop, sous réserve des
deux lectures complètes, authentifiées, distinctes et confirmant l'absence réelle de la position. »

## Contexte

- L'ADR 0048 dit deux choses d'un déplacement de stop dont le courtier ne donne jamais l'issue. Le § 2 dit que les
  entrées ne dépendent alors que des faits lus. Les « Conséquences » (décision 0048-FIN) disent qu'une issue jamais
  fixée bloque les entrées sans fin.
- Le code applique la plus stricte : `tia.move_command` refuse toute entrée du compte (`JOURNAL_UNCERTAIN`, migration
  0018) tant qu'une autre commande est `SENDING` ou `UNKNOWN`. La passerelle fait de même.
- Si le stop est touché avant toute preuve, la position n'existe plus et aucune lecture ne prouvera jamais rien : un
  compte peut rester sans entrée pour toujours, en usage normal.

## Décision

### 1. La règle

Un déplacement de stop (`MOVE_STOP`) resté `UNKNOWN` cesse de bloquer les entrées du compte quand la position qu'il
visait est **absente de deux lectures valables du courtier**, à 10 secondes au moins. Une lecture est valable si elle
est :

| Condition | Ce qui le vérifie |
| --- | --- |
| **complète** | toutes les positions du compte, sans filtre ; aucun ticket rendu deux fois ; aucune erreur |
| **authentifiée** | attestée par le connecteur : même session vérifiée du début à la fin, et compte relu identique juste après |
| **reliée au serveur** | le terminal se dit relié (`connected`) juste avant et juste après |
| **sans contradiction** | une liste vide va avec une marge utilisée nulle, relue juste après ; une marge illisible est un doute |
| **postérieure** | commencée après l'instant où la commande est passée `UNKNOWN`, les deux instants venant de l'horloge du connecteur |

Les deux lectures sont **distinctes** (deux identifiants), sous le même bail du connecteur, et de la même session du
terminal. Les 10 secondes se comptent de la fin de la première au début de la seconde, sur l'horloge murale **et** sur
l'horloge monotone.

**Au moindre doute, tout recommence.** Lecture non valable, liaison vue coupée, reconnexion, changement de bail,
position revue : chacun efface la première lecture. Une seule exception : une lecture valable mais trop proche de la
première, qui reste alors la référence.

### 2. Ce qui ne change pas

- **La commande reste `UNKNOWN` au journal.** Aucune transition n'est écrite, aucune issue n'est inventée. La levée est
  un fait à part, avec ses deux lectures.
- **La levée ne libère que les entrées.** La commande reste au registre des issues inconnues : **aucun autre déplacement
  de stop ne part sur cette position** (ADR 0045, règles 6 et 7), même si elle reparaît, même après un redémarrage. La
  première demande, arrivée en retard, pourrait sinon élargir le stop posé par la seconde.
- **Position encore ouverte** : le blocage reste, sans limite de durée (0048-FIN).
- **Une fermeture, une réduction ou une annulation** sans issue bloque comme aujourd'hui, même si la position a disparu,
  et même si un déplacement de stop de la même position est levé. Les étendre serait une autre décision.
- **Une entrée sans issue** bloque comme aujourd'hui (`ENTRY_UNSETTLED`).
- **`SENDING`** n'est jamais levé : seul `UNKNOWN` l'est.
- **Les sorties** ne lisent ni le blocage ni sa levée.
- Aucun document signé ne produit ni ne remplace une levée. Le propriétaire n'a rien à faire.
- Le § 2 de l'ADR 0048, ligne « Déplacement de stop », se lit désormais avec cette règle : il n'autorise aucune entrée
  tant que la position est ouverte.

### 3. Où la levée est écrite

- **Une table en ajout seul**, `tia.stop_move_releases` : la commande (clé, donc une seule levée), le compte, la
  position, l'identifiant, le début et la fin de chaque lecture, la session du terminal, le bail et sa génération, la
  provenance. Ni numéro de compte, ni serveur.
- **Une seule voie d'écriture**, `tia.release_stop_move`, ouverte au connecteur seul (`tia_exec`), sous son bail et
  avec un battement frais. La base revérifie elle-même : commande `MOVE_STOP` de ce compte, position égale à celle du
  contenu signé, dernier état `UNKNOWN`, deux identifiants différents, 10 secondes au moins, première lecture commencée
  après le passage à `UNKNOWN`. Elle refuse une lecture datée de plus de 5 secondes après sa propre heure
  (`RELEASE_CLOCK_TOLERANCE_SECONDS`). La même levée réécrite ne fait rien ; un autre contenu est refusé.
- **`tia.move_command`** ne change que d'une condition : une commande `UNKNOWN` qui a sa levée ne rend plus le journal
  incertain. Tous ses autres refus, leur ordre et ses verrous restent identiques.
- Une levée non écrite (base injoignable, bail perdu) ne lève rien.

La base ne peut pas vérifier qu'une lecture a eu lieu : elle croit le connecteur, comme pour chaque changement d'état.

### 4. Si la position reparaît

Un ticket de position n'est pas censé resservir : ce cas dirait que les deux lectures étaient fausses.

- La passerelle **retient toutes les entrées du compte** et émet un journal critique. La ligne de levée reste en trace.
- La retenue ne finit qu'après **deux nouvelles lectures valables** sans la position, selon la règle du § 1. Une seule
  lecture qui ne la montre plus ne suffit pas.
- **Après chaque redémarrage**, un compte qui a au moins une levée garde ses entrées retenues jusqu'à deux lectures
  valables sans aucune des positions levées. Une réapparition vue avant l'arrêt n'est donc jamais oubliée.
- Aucun déplacement de stop ne part sur cette position (§ 2). Une fermeture part toujours.

## Conséquences

- Positif : un stop touché au mauvais moment ne condamne plus un compte.
- Négatif : une migration, et une règle de plus à relire dans la fonction la plus sensible du journal ; une dizaine de
  secondes sans entrée après le redémarrage d'un compte qui a une levée.
- **Limite : une coupure brève peut passer inaperçue.** Si le terminal perd puis retrouve le serveur entre deux passages
  du service, le numéro de session ne change pas et rien ne le signale. Une liste encore vide pourrait alors être lue
  deux fois. Hypothèse à vérifier en démo avant tout déplacement de stop réel, `H-XM-RELINK-POSITIONS` : après une
  reprise de la liaison sans nouvelle connexion du paquet, la liste des positions est complète dès que `connected` est
  vrai, ou au plus tard 10 secondes après.
- Le risque de cette limite est borné : le stop de la position est chez le courtier ; la demande en retard ne peut que
  le resserrer, puisqu'aucune autre n'est partie ; le Risk Engine compte toute position relue.
- Une session simulée qui finirait avec une telle commande garde une fin « non constatée » : son décompte des issues
  inconnues ne change pas. Le service simulé ne déplace aujourd'hui aucun stop.
- Aujourd'hui, `OutstandingBook.apply` retire du registre une commande dont la position a disparu : cela change. Tout
  test existant touché sera soumis au propriétaire avant le commit.

## Tests exigés, rouges d'abord

| Cas | Attendu |
| --- | --- |
| `UNKNOWN`, position absente de deux lectures valables | Levée écrite ; une entrée part ; la commande reste `UNKNOWN` |
| Une seule lecture ; deux fois la même ; écart de 9,9 s sur l'une ou l'autre horloge | Aucune levée |
| Écart de 10 s exactement, de la fin de l'une au début de l'autre, sur les deux horloges | Levée |
| Lecture en erreur, ticket en double, attestation refusée, reconnexion entre les deux | Aucune levée ; l'attente recommence |
| **Même numéro de session, liaison coupée puis revenue, liste vide** | Aucune levée ; l'attente recommence |
| `connected` faux avant ou après une lecture | Aucune levée ; l'attente recommence |
| Liste vide avec une marge utilisée, ou marge illisible | Aucune levée ; l'attente recommence |
| Bail repris entre les deux lectures | Aucune levée ; l'attente recommence |
| Première lecture commencée avant le passage à `UNKNOWN` | Aucune levée |
| Lecture datée de plus de 5 s après l'heure de la base | Refus de la base |
| Position présente à la seconde lecture | Aucune levée ; l'attente recommence |
| Fermeture, réduction, annulation ou entrée `UNKNOWN`, position absente | Refus de la base ; entrées bloquées |
| Déplacement levé, et une fermeture `UNKNOWN` de la même position | Entrées bloquées |
| `MOVE_STOP` encore `SENDING` | Refus ; entrées bloquées |
| Deux déplacements `UNKNOWN`, un seul levé | Entrées bloquées |
| **Nouveau déplacement de stop sur la position levée**, avant puis après un redémarrage | Il ne part pas |
| Levée réécrite ; réécrite avec d'autres lectures ; autre position ; autre compte ; bail perdu ou périmé | Sans effet ; puis refus |
| Écriture directe dans la table, ou fonction appelée par un autre rôle que `tia_exec` | Refus |
| Réponse perdue à l'écriture, puis redémarrage | Une seule levée ; la règle tient |
| Position qui reparaît après la levée | Entrées retenues ; journal critique |
| Position reparue, puis absente d'une seule lecture | Entrées toujours retenues |
| Redémarrage après la réapparition | Entrées retenues jusqu'à deux lectures valables |
| Sortie pendant chacun de ces cas | Elle part |
| Descente de la migration avec une levée écrite | Refusée |

## Alternatives écartées

- **Garder le blocage** (choix A) : un compte condamné en usage normal.
- **Ne jamais bloquer** (choix C) : une entrée pourrait partir alors que le stop réel d'une position ouverte est
  incertain.
- **Écrire `FAILED` ou `SENT`** pour clore la commande : ce serait inventer une issue que le courtier n'a pas donnée.
- **Exiger aussi la transaction de sortie dans l'historique** : preuve plus forte, mais plus que la décision du
  propriétaire, et l'historique arrive parfois en retard (H-XM-HISTORY-LAG). Elle reste possible plus tard.
- **S'appuyer sur `tia.durable_readings`** : la base relirait elle-même les positions. Aucun service ne publie encore
  ces lectures. À reprendre quand ce sera le cas.
