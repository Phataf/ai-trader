# Service XM : ce qu'il fait, ce qu'il écrit, quoi faire

**En développement, avec le courtier factice seulement.** Aucun programme ne démarre encore ce service, et rien ici
n'autorise un lancement, une connexion ni un ordre. Décision : ADR 0058. Code : `traderia.runtime.xm_service`,
`traderia.runtime.xm_assembly` et `traderia.control_service.xm_loop`.

## L'essentiel

- Un service sert un seul compte. Une boucle parle au courtier, et elle seule ; deux autres fils écrivent le signe de
  vie et lisent les alertes.
- **Chaque position garde son stop chez le courtier.** C'est lui qui protège quand le service ne peut rien.
- **Les fermetures passent d'abord.** Un prix absent, un mandat illisible ou une alerte muette ne les retiennent pas.
- **Au moindre doute, aucune entrée ne part.** Le service dit pourquoi, puis reprend seul quand le doute est levé.
- **Ne posez aucun ordre à la main sur un compte que ce service tient.** Il ne le connaît pas, et ferme les entrées.

## Fermer une position à la main

Partout dans cette page, « à la main » veut dire ceci :

1. Vérifier le compte affiché, et que la position est toujours ouverte.
2. Dans MetaTrader 5, clic droit sur **cette** position, puis « Fermer la position ».

- **Ne jamais passer un ordre inverse.** Sur un compte en couverture, vendre pour fermer un achat ouvre une seconde
  position.
- **Marché fermé : personne ne peut fermer**, vous non plus. Le stop reste chez le courtier ; attendre l'ouverture.
- Internet coupé sur ce poste : le faire depuis un autre appareil.
- Si le service avait déjà envoyé une fermeture, son issue peut rester inconnue. Les entrées de ce compte restent alors
  fermées : c'est voulu.

## Démarrer

Trois lignes disent la vie du service : `xm_service.starting` avant la première étape, `xm_service.started` avant le
premier passage, `xm_service.stopped` quand tout est rendu. `starting` sans rien derrière : le service est figé pendant
son démarrage. `started` ne dit pas encore que les fermetures sont surveillées : `exit_alert.watching` le dit, chaque
minute.

Un refus écrit `xm_service.start_refused`, avec l'étape. Tout ce qui était pris est rendu. **Des positions ouvertes ne
sont alors suivies par personne** : les regarder, et fermer à la main ce qui doit l'être. L'écran le redit à chaque
refus. Il ne vérifie jamais que le compte est vide ; quand la base connaît une position peut-être encore ouverte, il le
dit juste après la cause. Une seule chose passe avant : chercher un autre programme qui surveille peut-être ce compte.

La base doit fermer d'elle-même une transaction restée inactive. Les durées les plus longues permises sont écrites à un
seul endroit, `LONGEST_IDLE` dans `storage/db/simulation.py` : 5 secondes pour `tia_exec`, 60 pour `tia_control`. Les
60 secondes sont acceptées à une condition : aucune fermeture ne doit être coupée par elles, et la CI le mesure. Le
service les demande à chaque connexion, seulement si aucune limite n'est en place ou si elle est plus longue : **une
limite déjà plus courte n'est jamais allongée**. Il les relit ensuite.
Personne n'a de réglage à poser. Si l'une manque quand même, il refuse à l'étape `DATABASE` et nomme
`idle_in_transaction_session_timeout`.

| Étape refusée | Sens | Que faire |
| --- | --- | --- |
| `SCOPE` | ce compte, cette base ou ce courtier ne sont pas ceux permis | ne pas insister : relire la configuration |
| `READ_LOCK` | une autre lecture MetaTrader 5 est en cours sur ce poste, ou le service y tourne déjà, peut-être figé | chercher le service avant tout ; une lecture finit seule ; un service figé se ferme à la main (voir plus bas), puis attendre 30 secondes |
| `DECLARATION` | heure du serveur absente ou déclarée en UTC, ou numéro du programme hors des bornes (1 à 2 147 483 647) | corriger la déclaration |
| `DATABASE` | mauvaise base, mauvaise version, rôles ou limites de durée absents | vérifier PostgreSQL (`postgresql.md`) |
| `TERMINAL` | terminal fermé, lancé deux fois, ou tenu par un autre programme | chercher l'autre programme avant tout, puis ouvrir le bon terminal, un seul ; après l'avoir arrêté, attendre 30 secondes |
| `LEASE` | compte inconnu de la base, ou déjà servi par un autre programme | chercher l'autre service avant tout ; après l'avoir arrêté, attendre 30 secondes |
| `CONNECTION` | le terminal ne montre pas le compte attendu, ou ne répond pas | vérifier le compte affiché |
| `ASSEMBLY` | une pièce obligatoire manque, ou parle d'un autre compte, d'une autre heure ou d'un autre numéro | aucun geste : c'est un défaut du programme |

**Un service figé ne se remplace pas tout seul.** Il garde son terminal, et le suivant est refusé. D'ici là, aucune
fermeture ne part : le stop protège, puis le gardien quand il sera qualifié.

Avant de le fermer, vérifier qu'il est figé : le téléphone a dit que le service ne donne plus de nouvelles, ou son
journal n'a plus aucune ligne `exit_alert.watching` depuis trois minutes. Sinon, il travaille : le laisser, et ne pas
relancer.

Le geste : fermer la fenêtre où il tourne. Si elle résiste, dans le Gestionnaire des tâches, « Fin de l'arborescence
des processus » sur sa ligne Python. En dernier recours, redémarrer le poste. Attendre 30 secondes, puis relancer.

## Arrêter

L'arrêt se demande ; il n'interrompt rien. Les entrées se ferment, puis le service finit quand le compte est à plat, ou
quand chaque position laissée ouverte est nommée. Le signe de vie cesse, puis tout est rendu. `xm_service.stopped` dit
combien de positions restent.

Si `xm_service.stopped` manque après `xm_loop.ended`, quelque chose n'a pas été rendu : regarder l'erreur qui suit
avant de relancer.

## Lignes critiques

Tant qu'un état dure, sa ligne se répète toutes les cinq minutes, sauf mention. Les lignes `gateway.*` et
`command_journal.*` sont dans `journal-des-commandes.md`.

### Les fermetures

| Événement | Sens | Que faire |
| --- | --- | --- |
| `exit_alert.overdue` | une fermeture due attend depuis plus de 60 secondes ; la ligne dit la cause | `MARKET_CLOSED` : attendre l'ouverture. Sinon, regarder la position, et la fermer à la main si la cause dure |
| `xm_exits.not_decided` | plus aucune fermeture ne se décide depuis une minute ou plus ; le stop protège. Fin : `xm_exits.decided_again` | regarder les positions, puis la ligne qui donne la cause |
| `xm_exits.not_sent` | une fermeture n'a pas pu être préparée ou envoyée | rien si elle part au passage suivant ; sinon la fermer à la main |
| `xm_exits.end_not_written` | une position a disparu, mais sa fin ne s'écrit pas en base | vérifier PostgreSQL |
| `xm_sending.interrupted` | l'envoi s'est interrompu : l'issue est à relire, et rien ne se renvoie | regarder la position dans le terminal |
| `runtime.exit_command_unread` | la fermeture d'avant ne se relit pas en base : aucune autre ne part pour cette position | vérifier PostgreSQL |
| `management_command_previous_unreadable` | même fait, au moment de signer | la même chose |
| `management_command_record_damaged` | le texte d'une ancienne fermeture a changé en base, ou ne se lit plus. Aucune entrée ne part. Les autres positions se ferment ; celle qu'elle visait, et toute position qui est peut-être la sienne, attend tant que son issue est inconnue. Fin : `management_command_record_restored`, quand une relecture ne trouve plus aucune ligne abîmée. La base se relit à chaque démarrage, à chaque fermeture demandée, et chaque minute tant qu'une ligne est abîmée | regarder les positions, et fermer à la main celle qui attend si besoin ; ne rien corriger en base ; garder le journal et la dernière sauvegarde |
| `damaged_close.position_held` | une position ouverte que le programme ne peut plus fermer : une fermeture abîmée en base la vise peut-être, et son issue n'est pas prouvée. La ligne donne son ticket (`position_tickets`). Dite au démarrage aussi, puis toutes les cinq minutes. Le programme cherche l'issue chez le courtier avec ce que la base dit encore ; il n'envoie jamais une seconde fermeture sans elle. Fin : `damaged_close.position_free`, quand l'issue s'écrit ou quand la position n'est plus là ; les entrées, elles, restent fermées jusqu'à la réparation de la base | regarder le stop de la position ; la fermer à la main dans MetaTrader 5 si besoin ; ne rien corriger en base |
| `runtime.exit_signing_failed`, `management_command_signing_failed` | la fermeture n'a pas pu être signée : elle ne part pas, et reste due | la fermer à la main ; vérifier PostgreSQL ; garder le journal |
| `management_command_book_failed` | la fermeture part, mais le carnet ne l'a pas notée | vérifier PostgreSQL |
| `management_command_ticket_of_another_position` | la base connaît ce numéro pour une autre position | regarder les deux positions ; garder le journal |
| `runtime.exit_target_ambiguous` | plusieurs positions répondent aux mêmes numéros : aucune ne se ferme | regarder ces positions et les fermer à la main si besoin |
| `runtime.exit_advice_alert` | le carnet demande une attention pour cette fermeture ; la ligne dit pourquoi | regarder la position |
| `exit_duty_not_written` | la fermeture décidée ne s'écrit pas au carnet | vérifier PostgreSQL |
| `exit_duty_not_tracked`, `exit_duty_foreign_account` | une fermeture mal formée, ou pour un autre compte : elle ne s'inscrit pas | aucun geste : c'est un défaut du programme |
| `exit_journal_unreadable` | le carnet des fermetures ne se relit pas : aucune entrée | vérifier PostgreSQL ; ne rien corriger à la main |
| `exit_journal_line_ignored` | une ligne est arrivée trop tard au carnet des fermetures : elle ne change rien, et le carnet reste lisible. Elle se redit à chaque démarrage | vérifier qu'un seul programme tourne ; ne rien corriger en base |
| `xm_exits.none_can_leave` | depuis une minute ou plus après le démarrage, le carnet n'est pas encore relu : aucune fermeture ni annulation ne part, et celles d'avant l'arrêt ne sont pas connues. La ligne nomme les positions et les ordres vus. Fin : `xm_exits.can_leave_again` | vérifier PostgreSQL ; regarder chaque position dans le terminal, et la fermer à la main si besoin |
| `exit_position_unrecognised` | une position inconnue est peut-être celle d'une fermeture en route : la fermeture reste due | regarder cette position |
| `exit_positions_account_mismatch` | des positions d'un autre compte ont été lues, puis refusées | vérifier le compte affiché |

### Les stops

| Événement | Sens | Que faire |
| --- | --- | --- |
| `stop_exits.missing` | une position du programme est sans stop ; il la ferme dès qu'il en est sûr | la regarder |
| `stop_exits.closing` | il la ferme | vérifier qu'elle est fermée |
| `stop_exits.unexplained` | une position porte la marque du programme, sans stop, et aucune entrée ne l'explique : il n'y touche pas | poser un stop, ou la fermer |
| `stop_exits.foreign_missing` | une position étrangère au programme est sans stop : il n'y touche pas | poser un stop, ou la fermer |
| `stop_exits.wider` | un stop est plus large que le dernier confirmé | regarder la position |
| `stop_exits.unjudged` | une position est sans stop, et les entrées ne se relisent pas : rien ne se ferme par cette règle | poser un stop, ou la fermer |

### L'arrêt d'urgence

| Événement | Sens | Que faire |
| --- | --- | --- |
| `emergency_exits.closing` | l'arrêt demande la fermeture de ces positions | vérifier dans le terminal qu'elles sont fermées |
| `emergency_exits.stop_unread` | l'arrêt ne se lit pas en entier : le service ne sait pas s'il doit fermer | regarder les positions ; `arret-urgence.md` |
| `emergency_exits.close_by_ticket_unproven` | la fermeture par numéro n'est pas prouvée chez ce courtier : le service ne ferme rien, seul le gardien le peut | fermer les positions à la main si le gardien ne le fait pas |
| `emergency_exits.not_hedging` | le compte n'est pas en couverture : même effet | la même chose |
| `emergency_exits.stop_not_copied`, `runtime.exit_waits_for_the_stop` | l'arrêt n'est pas encore copié en base : la fermeture attend | vérifier PostgreSQL ; fermer à la main si elle attend encore |
| `kill_switch_copy_conflict` | la base porte un autre arrêt sous le même numéro | ne rien corriger à la main ; `arret-urgence.md` |

### La base, le terminal, le compte

| Événement | Sens | Que faire |
| --- | --- | --- |
| `base_outage.lasting` | la base ne répond plus : rien ne part, le stop protège | rétablir PostgreSQL |
| `base_outage.limit_reached` | elle ne répond plus depuis trop longtemps. `closing` dit si le gardien a reçu l'ordre de fermer | `closing` faux : **fermer les positions à la main**. `closing` vrai : vérifier que le gardien les a fermées, sinon le faire |
| `base_outage.stop_not_in_place` | l'arrêt « tout fermer » n'a pas pu être posé | fermer les positions à la main |
| `runtime.xm_base_unread` | la base ne se lit pas : le service ne démarre pas, et personne ne suit les positions ouvertes | les regarder ; vérifier PostgreSQL |
| `xm_connection.unproven` | terminal ou Internet coupé depuis deux minutes. Fin : `xm_connection.proven_again` | vérifier Internet, puis le terminal |
| `account_reads.account_changed`, `xm_connection.account_refused` | le terminal montre un autre compte : tout s'arrête, fermetures comprises | remettre le bon compte ; fermer à la main ce qui doit l'être ; puis démarrer un nouveau service |
| `connector_lease_call_refused_excluded` | un autre programme a pris ce compte : celui-ci n'écrit plus en base | chercher l'autre programme avant de relancer |
| `xm_loop.halted` | arrêt définitif, fermetures comprises : autre compte, bail pris, ou deux fils à la passerelle | fermer à la main ce qui doit l'être ; chercher la cause avant de relancer |

### Le service lui-même

| Événement | Sens | Que faire |
| --- | --- | --- |
| `xm_loop.entries_locked` | panne imprévue : aucune entrée avant un redémarrage ; les fermetures continuent | garder le journal, puis arrêter et relancer |
| `xm_pulse.failing` | le signe de vie ne s'écrit plus : le gardien compte un silence. Fin : `xm_pulse.signs_back` | vérifier le disque et le dossier du terminal |
| `xm_pulse.loop_frozen` | aucun passage fini depuis deux minutes : rien ne se ferme. Fin : `xm_pulse.loop_back` | si cela dure, fermer à la main ce qui doit l'être, puis relancer |
| `xm_pulse.broken` | panne imprévue du signe de vie. Fin : `xm_pulse.whole_again` | garder le journal, puis arrêter et relancer |
| `xm_alerts.still_closed` | entrées fermées depuis dix minutes : Telegram refuse les messages, ou rien ne prouve que les alertes marchent. Fin : `xm_alerts.proven` | vérifier Telegram et le programme d'alerte |
| `xm_alerts.reader_dead` | la lecture des alertes est morte : aucune entrée | arrêter et relancer |
| `xm_snapshots.late` | l'écran a deux minutes de retard ; la ligne dit pourquoi. Fin : `xm_snapshots.written_again` | regarder le terminal, pas l'écran |

### Ce qui ferme seulement les entrées

| Événement | Sens | Que faire |
| --- | --- | --- |
| `xm_reading.orders_unknown` | un ordre en attente que le programme ne connaît pas ; même l'arrêt d'urgence ne l'annule pas. Fin : `xm_reading.orders_read_again` | retirer dans MetaTrader 5 ceux dont `why` vaut `STOP_LIMIT` ou `OTHER`, tout de suite si l'arrêt d'urgence est posé. `CHANGING` et `CLOSE_BY` passent seuls |
| `xm_reading.orders_unread` | la liste des ordres en attente manque ou reste incomplète depuis 60 secondes. Même fin | si elle dure, regarder les ordres dans MetaTrader 5 |
| `xm_reading.entries_unread` | les entrées signées ne se relisent pas en base | vérifier PostgreSQL |
| `unproven_outcomes.entries_held`, `xm_settling.not_reconcilable` | l'issue d'un ordre reste inconnue ; rien ne se renvoie. Fin : `unproven_outcomes.over` | regarder l'ordre dans MetaTrader 5 ; ne rien corriger en base |
| `xm_settling.proofs_disagree` | la base et le courtier disent deux issues différentes | ne rien corriger à la main ; garder le journal |
| `outcome_report.number_missing`, `outcome_report.number_refused`, `outcome_report.malformed` | la réponse du courtier à une entrée est sans numéro, ou ne s'écrit pas en entier | regarder l'ordre dans MetaTrader 5 ; garder le journal |
| `outcome_report.not_written` | la base refuse l'issue d'une entrée et son numéro, ou ne répond pas : les entrées restent fermées, et chaque passage réessaie. Le numéro et l'état annoncés par le courtier sont dans la ligne. Fin : `outcome_report.written_at_last`, sauf après un redémarrage | si elle revient, vérifier PostgreSQL ; ne rien corriger à la main |
| `outcome_report.stop_missing` | l'ordre relu chez le courtier ne porte pas de stop | regarder la position ; les lignes des stops disent la suite |
| `order_command_issue_audit_failed` | la preuve d'une entrée ne s'écrit pas : l'entrée ne part pas | vérifier PostgreSQL |
| `missing_numbers.entries_held`, `missing_numbers.not_found` | un ordre exécuté dont le numéro reste introuvable. Fin : `missing_numbers.over` | regarder les positions dans MetaTrader 5 |
| `mandate_exits.foreign_position` | une position n'est pas au programme : il n'y touche pas | la fermer, ou accepter qu'aucune entrée ne parte |
| `mandate_exits.no_mandate`, `xm_mandate.unread` | aucun mandat lisible : les fermetures qu'il fixe ne se décident plus | vérifier le mandat signé, puis PostgreSQL |
| `position_ceiling.mandate_above` | le mandat signé (`mandate_id`, `mandate_positions`) permet plus de positions que le plafond du compte (`ceiling` : six au plus, ordres en attente compris). Aucune entrée ne part ; les fermetures partent comme d'habitude. Fin : `position_ceiling.mandate_within`, sur un mandat relu et sous le plafond ; elle s'écrit aussi une fois après chaque démarrage, sans rien signaler | signer un mandat qui respecte ce plafond ; aucun redémarrage n'est nécessaire |
| `mandate_exits.holding_unknown` | la durée d'une position ne se calcule pas, faute d'heure sûre du serveur | regarder la position ; la fermer à la main si sa durée est passée |
| `undated_price.still` | l'heure du prix n'est pas sûre depuis trop longtemps ; les fermetures partent quand même | regarder l'heure du poste et le symbole dans MetaTrader 5 |
| `xm_prices.lasting` | aucun prix lisible depuis dix minutes, marché ouvert, ou deux symboles en pause. Fin : `xm_prices.back` | regarder le symbole dans MetaTrader 5 |

## Une intention qui attend, puis se refuse

Une intention reste dans la file pendant que ses faits se lisent. Si cela dure trop, elle est refusée, sans danger pour
les positions. Ces lignes ne sont pas critiques.

| Événement | Sens | Que faire |
| --- | --- | --- |
| `xm_entry_wait.over` | elle a trop attendu. `reason` et `quota_busy` disent si le quota était occupé ; `in_a_row` compte celles qui se suivent | une seule : rien. Plusieurs de suite : trop de symboles ou d'intentions pour le quota ; garder le journal |
| `xm_facts.too_many_symbols` | trop de symboles à lire pour une même entrée (`most_symbols`, dans `config/ops/xm-entries.yaml`) | fermer des positions ou retirer des ordres en attente ; ne pas changer la limite sans mesure |
| `xm_next_intent.unread` | la file ou une issue ne se lit pas en base ; l'intention reste en place | si la ligne revient, vérifier PostgreSQL |

## Limites

- La liaison avec un vrai terminal n'est pas branchée : aucun envoi vers XM n'existe.
- La règle du pire prix refuse toute entrée « au marché » : sur XM, aucune entrée ne part.
- La seconde voie de l'arrêt d'urgence attend la preuve `H-XM-CLOSE-BY-TICKET` (`xm-facts.md`).
- Vingt secondes après la dernière preuve du bail, il se bat de nouveau avant qu'une fermeture relise la position, se
  signe ou parte : la ligne `xm_lease.beaten_again` dit que ce passage dure. Si ce battement manque, rien ne se signe
  avant le passage suivant, et `exit_alert.overdue` donne la cause `BASE_SLOW`.
- Une signature qui dure 30 secondes ou plus donne une fermeture déjà échue : elle ne part pas, et une autre se signe au
  passage suivant.
