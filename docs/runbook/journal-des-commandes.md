# Journal durable des commandes (jalon 1.7.3)

Ce que le journal des commandes garde, qui l'écrit, ce qu'il refuse et ce que disent ses alertes. Code :
`traderia.storage.db.command_journal` (journal du connecteur et lecture des états),
`traderia.runtime.command_journal` (faits rendus au contrôle), `traderia.mt5.gateway` (ce que la passerelle laisse
partir selon ce journal), migration `0018_command_journal.py`, réglages `config/storage/command_journal.yaml`.

**État.** La migration 0018 n'est appliquée à **aucune** base persistante. Elle n'est exécutée que sur les bases
jetables de la CI (`tests/integration/test_pg_command_journal.py` et `test_pg_command_journal_reads.py`). Rien ne
branche encore ce journal sur la passerelle, ni ses lectures sur le service de contrôle.

## Ce que le journal garde

Chaque changement d'état d'une commande (`PENDING`, `SENDING`, `FILLED`, `UNKNOWN`…) s'écrit **avant** l'action qu'il
annonce. Une commande passe `SENDING` avant tout envoi : si cette écriture n'est pas confirmée, rien ne part.

- `tia.command_transitions` : une ligne par changement d'état, numérotée depuis 1 pour chaque commande, en ajout seul.
- `tia.command_journal_heads` : le dernier numéro de chaque commande. Sans lui, une suite dont la fin a disparu
  paraîtrait entière, et une commande partie pourrait se lire `PENDING`.
- `tia.command_states` : vue du dernier état de chaque commande. L'état est absent si la tête et les lignes se
  contredisent.

## Qui écrit, qui lit

- **Écriture** : uniquement par `tia.move_command`, ouverte à `tia_exec` seul, sous le bail du compte. Aucun rôle n'a de
  droit direct sur les tables.
- **Lecture** : les deux tables pour `tia_exec`, `tia_control` et `tia_ops` ; la vue pour `tia_exec` et `tia_control`
  seulement, car elle lit les commandes signées.
- La fonction vérifie que l'appelant connaît le détenteur courant du bail, pas qu'il l'est : la protection vient de ce
  que seul le connecteur détient `tia_exec`.

## Écriture retentée

Une liaison perdue ne dit pas si l'écriture a tenu. La même écriture est alors rappelée, avec le même identifiant, au
plus `move_attempts` fois en tout (3). La base n'écrit qu'une ligne.

**Une nouvelle tentative d'écriture n'envoie jamais rien au courtier.** Après la dernière tentative sans réponse,
l'appel lève et la commande ne part pas. Au redémarrage, une commande restée `SENDING` passe `UNKNOWN`, puis se
réconcilie ; elle n'est jamais renvoyée.

## Ce que la base refuse

| Motif | Sens |
| --- | --- |
| `UNKNOWN_COMMAND` | la commande n'est pas dans la base |
| `STATE_CHANGED` | l'état a changé depuis la lecture, ou la suite de la commande est abîmée |
| `TRANSITION_REUSED` | le même identifiant a déjà servi pour un autre contenu |
| `LEASE_NOT_HELD` | un autre processus tient le bail du compte, ou personne |
| `LEASE_STALE` | vers `SENDING` seulement : le battement du bail a 30 s ou plus |
| `JOURNAL_UNCERTAIN` | entrée seulement : une autre commande du compte est en cours d'envoi, d'issue inconnue ou abîmée, ou une autre entrée est échue sans fin écrite |
| `EXPIRED` | l'échéance est atteinte : rien ne part |
| `NOT_YET_EXPIRED` | l'échéance n'est pas atteinte : rien n'expire |
| `CLOCK_BEFORE_COMMAND` | entrée seulement : l'horloge du poste est antérieure à la création de la commande |

Un refus est certain : rien n'est écrit, rien ne se retente. **Une sortie n'est jamais retenue par `JOURNAL_UNCERTAIN`
ni par `CLOCK_BEFORE_COMMAND`.** Une horloge reculée se note sur la ligne (`clock_stepped_back`).

## Commandes échues

`expire_overdue` écrit `EXPIRED` sur chaque commande échue et jamais remise, les sorties d'abord. Une commande qui
résiste n'arrête pas les autres. Une entrée échue bloque les nouvelles entrées du compte tant que cette ligne n'est pas
écrite ; une fermeture n'est remplacée qu'après elle. Un service doit donc appeler ce passage régulièrement
(`expiry_sweep_period_seconds`). Aucun ne le fait encore.

## Ce que la passerelle laisse partir

`traderia.mt5.gateway.AccountGateway` se place entre le répartiteur et ce journal, pour un seul compte. Aucun service ne
la compose encore.

| Passerelle | Quand | Sorties | Entrées |
| --- | --- | --- | --- |
| fermée | au démarrage, et après une écriture en échec ou incertaine | rien ne part | rien ne part |
| sorties seules | une commande du compte est sans issue certaine ou abîmée | partent | annulées |
| ouverte aux entrées | toutes les commandes du compte ont une issue certaine | partent | partent si le carnet des sorties est ouvert et si le contrôle d'entrée n'a aucun doute |

- **Reconstruction** (`rebuild`), dans cet ordre : `SENDING` devient `UNKNOWN`, les commandes échues expirent, les
  positions sont relues. Un échec laisse tout fermé ; l'essai suivant reprend du début. Une commande reçue pendant ce
  temps reste `PENDING`, puis part ou expire. La liste des ordres en attente n'y est pas exigée : elle ne retient aucune
  sortie (ADR 0058, § 5, point 9), et chaque entrée la relit.
- **Commande mise de côté** : si la base refuse, de façon certaine, qu'une commande passe `UNKNOWN`, la reconstruction
  continue sans elle. Cette commande reste `SENDING`, ne repart jamais et retient les entrées. Les sorties partent, sauf
  une : si cette commande est une fermeture, aucune seconde ne part pour sa position avant la preuve de la première. La
  reconstruction suivante réessaie la commande. Un bail perdu ou une erreur incertaine laisse tout fermé.
- **Un seul fil** par compte : la passerelle retient celui de sa première reconstruction et refuse les autres sans rien
  écrire.
- **Refus certain avant l'envoi** : rien n'est écrit, rien n'est parti. Les sorties continuent ; les entrées attendent
  une relecture du journal (`open_entries`). Un refus du bail ou un identifiant déjà servi n'est pas un refus certain :
  une première tentative a pu tenir. Il ferme la passerelle.
- **Refus après l'envoi** : la base garde `SENDING`. La passerelle se ferme, même si le refus est certain. Une
  exception : l'issue d'une **entrée** s'écrit avec son numéro d'ordre. Si cette écriture échoue, la passerelle écrit
  aussitôt l'issue seule, `UNKNOWN`. Acceptée, seules les entrées attendent et les sorties partent ; refusée, tout se
  ferme.

**Tant que la reconstruction échoue, aucune sortie ne part de Python.** Le stop serveur et le gardien sont alors les
seules protections du compte. Le service devra recommencer avec un délai et une alerte ; il n'existe pas encore.

## Alertes

| Journal | Niveau | Que faire |
| --- | --- | --- |
| `command_journal.integrity_broken` | critique | suite abîmée : les entrées du compte sont refusées ; ne rien corriger à la main, prévenir |
| `command_journal.write_unconfirmed` | critique | la base ne répond plus : vérifier PostgreSQL ; la commande n'est pas partie |
| `command_journal.sending_written_not_sent` | critique | bail perdu pendant une écriture : la commande a pu rester `SENDING` sans partir ; la réconciliation conclut |
| `command_journal.exit_expiry_late` | critique | une sortie attendait depuis plus d'une période après son échéance |
| `command_journal.expiry_refused` | critique (sortie), avertissement (entrée) | la base refuse d'écrire l'échéance |
| `command_journal.clock_gap` | avertissement | écart entre l'horloge du poste et celle de la base ; ne refuse rien |
| `gateway.closed` | critique | écriture en échec ou incertaine : plus rien ne part du compte avant une reconstruction |
| `gateway.rebuild_failed` | critique | la reconstruction a échoué, tout reste fermé : vérifier PostgreSQL, puis le terminal |
| `gateway.unknown_not_written` | avertissement | après un envoi, l'issue seule n'a pas pu s'écrire non plus : `gateway.closed` suit |
| `gateway.command_set_aside` | critique | une commande reste `SENDING` : les entrées du compte sont retenues au moins jusqu'à la prochaine reconstruction ; ne rien corriger à la main, prévenir |
| `gateway.entries_held` | avertissement | les entrées attendent une issue certaine ; les sorties partent, sauf la suivante d'une position dont la fermeture est sans réponse |
| `gateway.entries_unreadable` | avertissement | relecture du journal impossible : les entrées restent retenues |
| `gateway.releases_unreadable` | avertissement | levées d'un déplacement de stop illisibles : aucune n'est crue, les entrées restent retenues ; les sorties partent |
| `gateway.book_unreadable` | avertissement | carnet des sorties illisible : l'entrée est refusée |
| `gateway.error_unjudged` | avertissement | erreur du journal impossible à classer : traitée comme incertaine |
| `runtime.entries_unsettled` | avertissement | commandes qui retiennent les entrées du compte, avec leur état et leur âge |
| `runtime.journal_read_failed` | avertissement | lecture impossible : aucune entrée n'est jugée |
| `runtime.exit_expiry_unwritten` | critique | plus rien ne balaie les commandes échues du compte |

## Délais et limites

- `lock_timeout` (2 s) et `statement_timeout` (5 s) bornent l'attente de l'appelant. Ils ne bornent pas la durée pendant
  laquelle une autre transaction détient un verrou.
- Le seuil d'écart d'horloge (2 s) et la période du balayage (10 s) sont provisoires.
- Chaque lecture d'un compte relit toute l'histoire de ses commandes et la vérifie. Le coût croît avec leur nombre et
  n'est pas mesuré.
- La descente de la migration est refusée dès qu'une ligne existe.
- **Une issue impossible à prouver bloque les entrées du compte sans fin.** La commande reste `UNKNOWN` au journal, et
  la base refuse alors toute entrée du compte (`JOURNAL_UNCERTAIN`). Deux cas :
  - un déplacement de stop ou une fermeture, totale ou partielle, dont la position a disparu avant que l'issue soit
    prouvée. Cela peut arriver en usage normal, par exemple si le stop est touché pendant l'envoi d'une fermeture, et
    pas seulement après une coupure ;
  - un ordre d'entrée dont le courtier ne montre aucune trace sûre : cette absence ne prouve pas qu'il n'est pas
    parti.

  Une décision du propriétaire lève le blocage du registre des issues inconnues, pas celui de la base. Les sorties ne
  sont pas retenues. Pour une entrée, c'est la règle de l'ADR 0048. Pour un déplacement de stop, c'est plus strict que
  le tableau de cette ADR (§ 2) ; assouplir ce premier cas demanderait une décision du propriétaire et une migration à
  part.
  Ne jamais écrire `FAILED` pour lever ce blocage : ce serait faux.
- Une sortie qui part au même instant qu'une entrée, pas encore validée, n'est pas vue par elle : les deux peuvent
  partir.
- **Horloge reculée** : si l'horloge du poste repasse sous l'échéance d'une entrée avant que `EXPIRED` soit écrit, cette
  entrée ne bloque plus les autres et peut partir elle-même. Seul le balayage ferme ce cas : aucun ordre ne se donne
  sans le service qui l'appelle.

## Avant toute base persistante

La migration 0018 ne s'applique à une base persistante qu'avec l'accord du propriétaire, et seulement si
`tia.order_commands` et `tia.management_commands` sont vides. Des commandes plus anciennes n'ont aucune ligne au journal :
elles se liraient toutes « jamais remises », même celles qui sont parties. S'il en existe, la migration ne s'applique
pas : une reprise de leur historique doit d'abord être écrite et approuvée.
