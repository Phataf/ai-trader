# Journal des sorties (jalon 1.7.3, lots S4 et S5)

Ce que le journal des sorties garde, qui l'écrit, ce que sa relecture refuse et ce que ses délais garantissent. Code :
`traderia.control.exit_book` (carnet et port `ExitDutyStore`), `traderia.control.exit_store_pg` (magasin
PostgreSQL), `traderia.control_service.exit_recovery` (reconstruction au démarrage), migration
`0017_exit_journal.py`.

**État.** La migration 0017 porte un numéro provisoire : la tête de `main` plus un au moment de la PR. Elle n'est
appliquée à **aucune** base persistante. Elle n'est exécutée que sur les bases jetables de la CI (tests
`tests/integration/test_pg_exit_journal.py`). Rien ne branche ce journal sur la passerelle réelle avant l'accord sur
la passerelle.

## Ce que le journal garde

Une sortie décidée sur une position s'écrit au journal **avant** de changer le carnet ; un changement qui ne s'écrit
pas n'a pas lieu. Quatre événements, en ajout seul :

| Événement | Sens |
| --- | --- |
| `ExitOpened` | une sortie est due sur la position, pour une raison de gestion |
| `ReasonAdded` | une autre raison s'ajoute à la sortie ouverte |
| `CommandIssued` | une commande de sortie signée a été émise |
| `ExitDone` | la position a disparu, prouvé par deux lectures distinctes à 10 s au moins |

Chaque événement porte le compte (`account_ref`, l'étiquette configurée, jamais un numéro de compte) et un
identifiant `event_id` (`uuid7`), fixé à sa création, avant toute écriture.

## Tables (migration 0017)

- `tia.exit_journal_head` : une seule ligne, le dernier numéro donné. Elle ne s'efface pas ; seule la fonction
  d'écriture la modifie.
- `tia.exit_journal` : un événement par numéro (`seq`, à partir de 1), avec `event_id` unique, le compte en colonne,
  la nature de l'événement et son corps JSON, qui porte aussi le compte. En ajout seul pour tous : `UPDATE`,
  `DELETE` et `TRUNCATE` sont refusés par déclencheur.

## Qui écrit, qui lit

- **Écriture** : uniquement par `tia.exit_journal_append(uuid, text, text, jsonb)`, fonction `SECURITY DEFINER`
  possédée par `tia_owner`, avec `search_path` figé. `EXECUTE` est retiré à `PUBLIC` et accordé à **`tia_control`
  seul** (`roles.EXIT_JOURNAL_FUNCTION_GRANTS`). Aucun rôle n'a de droit direct d'insertion, de modification ni
  d'effacement sur les tables.
- **Lecture** : `SELECT` sur les deux tables pour `tia_control` et `tia_exec` (`roles.EXIT_JOURNAL_READERS`).
- La fonction prend le verrou de la ligne de tête, puis donne le numéro suivant et insère, dans la même transaction.
  Les numéros se suivent donc sans trou ni doublon, dans l'ordre où les ajouts deviennent lisibles ; une transaction
  annulée rend la tête.

## Écriture idempotente

- Réécrire un événement de même `event_id` et de même contenu rend son numéro, sans rien ajouter.
- Le même `event_id` avec un autre contenu est refusé.
- Une écriture qui lève a pu aboutir (connexion perdue pendant la validation). La reconstruction garde l'événement et
  le réécrit **tel quel** au prochain passage du compte : aucun second événement n'est créé.
- Tant qu'une ouverture n'est pas confirmée, `exits_due` ne répond pas pour ce compte, et aucune entrée n'est jugée ;
  tant qu'une fin ne l'est pas, la sortie reste due.

## Ce que la relecture refuse

La relecture est une seule transaction en lecture répétable, en lecture seule. Elle lit la tête et les lignes, et
lève `ExitStoreError` si :

- la queue est tronquée (le dernier numéro lu n'est pas la tête) ;
- un numéro manque ou apparaît deux fois ;
- le compte d'une ligne diffère du compte de son événement, ou l'événement ne nomme aucun compte ;
- un événement est illisible. S'il est d'un compte certain, le carnet de ce compte est refusé, et celui d'un autre
  compte s'en passe.

Le carnet vérifie aussi que les numéros relus se suivent depuis 1. Un journal refusé laisse la reconstruction en
`REBUILDING`, avec un journal critique, `exit_journal_unreadable` : aucune réponse pour les entrées, qui restent
refusées. **Aucune fermeture ne part non plus de Python** : les boucles lisent les sorties dues au carnet, et ne signent
rien sans lui. Protègent alors le stop serveur, le propriétaire, et le gardien s'il est qualifié.

## Une ligne arrivée trop tard

Un programme figé, puis remplacé, peut écrire encore une ligne à son réveil. La base l'accepte. À la relecture, deux
lignes ne changent donc rien au carnet :

- une ligne sur une sortie **déjà finie**, quelle que soit sa nature ;
- une fin dont la lecture n'est **pas plus récente que la réouverture** de la sortie : elle reste due, et deux lectures
  neuves la finiront.

Chacune se dit à chaque démarrage par une ligne critique, `exit_journal_line_ignored`, avec le compte, la position, le
numéro de la ligne, sa nature et la raison. Rien n'est à corriger en base. **Vérifier qu'un seul programme tourne** :
une telle ligne veut dire que deux programmes ont été vivants en même temps.

Une ligne sur une sortie **jamais ouverte** reste un refus : un carnet incohérent ne se devine pas. Le carnet ne juge
que les lignes des comptes attendus, mais les numéros se vérifient tous comptes ensemble.

## Verrou par compte

Les lectures des positions, les décisions de sortie et `exits_due` d'un même compte se font sous le verrou de ce
compte : une passe d'entrée ne lit jamais le carnet pendant qu'une fin de sortie du compte s'écrit, et deux lectures
du même compte n'écrivent qu'une fin. Un compte n'attend jamais un autre.

Une photographie des positions porte son compte. Une photographie d'un autre compte que celui annoncé est refusée :
journal critique, rien ne change, et elle ne compte pas pour une preuve d'absence. Une sortie décidée pour un compte
que la reconstruction ne tient pas n'est pas écrite (journal critique) ; absente du carnet, elle ne part pas non plus.

## Délais : ils bornent une attente

- `lock_timeout` borne l'attente d'**acquisition** d'un verrou.
- `statement_timeout` borne la durée d'**une** instruction.
- Ils ne bornent pas la durée pendant laquelle une autre transaction détient le verrou de tête : entre deux
  instructions, pendant sa validation, ou si son processus est suspendu, le verrou reste pris. Rien ne borne cette
  durée.
- Ce qu'ils garantissent : une écriture **en attente** d'un verrou pris ailleurs échoue en temps borné, avec
  `ExitStoreError`. La sortie reste alors due et les entrées refusées. Rien de plus.
- Le verrou par compte en mémoire ordonne le travail d'un compte ; il ne borne aucune durée non plus : si le fil qui
  le tient est suspendu, ce compte attend.

Valeurs par défaut du magasin : `lock_timeout` 2 s, `statement_timeout` 5 s.

## Risque résiduel

Un processus suspendu pendant qu'il tient le verrou de tête bloque les écritures du journal. Elles échouent en temps
borné, les sorties restent dues et les entrées refusées. C'est sûr, mais bloquant, et cela demande une intervention.
