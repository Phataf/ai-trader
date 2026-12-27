# Levée d'un déplacement de stop sans issue

Règle : `docs/adr/0048-amendement-1-deplacement-de-stop.md`. Code : `src/traderia/mt5/stop_move_releases.py`. Aucun
service ne l'utilise encore : personne ne déplace de stop. Migration `0022`, sur les bases jetables de la CI seulement.

## Avant de brancher un service qui déplace des stops

1. **Au démarrage, dans cet ordre** : `rebuild` de la passerelle, `OutstandingBook.reopen`, puis `run`. Une commande
   restée `SENDING` ne devient `UNKNOWN` qu'au `rebuild` : avant lui, `run` ne la verrait qu'au passage suivant.
   Rouvrir au registre chaque commande `UNKNOWN` du compte, levée ou non, et chaque déplacement de stop que `rebuild`
   met de côté : il reste `SENDING`, et la base ne le donne ni en attente, ni levé.
   Donner au répartiteur `StopMoveReleases.stop_move_unknown`, **pas** celui du registre : il lit aussi la base, et
   retient un autre déplacement de stop même si une commande n'a pas été rouverte.
2. Donner `StopMoveReleases.released_commands` à `AccountGateway` (`released`), et appeler `run` à chaque passage, dans
   le fil du connecteur.
3. Transmettre toute autre lecture complète des positions à `seen`, et toute coupure vue à `doubt`.
4. **Compter les lectures en plus.** Tant qu'un compte attend une levée ou en a une, ses positions sont relues toutes
   les 10 secondes. Une lecture fait cinq appels : liaison, positions, compte, liaison, attestation. Cela fait environ
   30 requêtes `INFO` par minute et par compte, à ajouter aux autres lectures, sur 118 admises pour l'ordinaire. Tant
   qu'une attente est en cours, chaque passage demande aussi si la liaison tient : avec un passage par seconde, environ
   neuf requêtes de plus par période de 10 secondes. C'est bref d'habitude, mais cela dure si la base refuse d'écrire.
5. Vérifier d'abord, en démo, `H-XM-RELINK-POSITIONS` : après une reprise de la liaison sans nouvelle connexion, la
   liste des positions est complète dès que `connected` est vrai, ou 10 secondes après au plus tard.

## Journaux

| Événement | Niveau | Sens | À faire |
| --- | --- | --- | --- |
| `stop_move_release.position_back` | critique | une position levée reparaît : toutes les entrées du compte sont retenues | regarder la position dans le terminal ; cette cause ne retient aucune fermeture |
| `stop_move_release.not_in_book` | critique | la base dit une commande sans issue que le registre ignore : défaut du service | corriger le démarrage du service ; les déplacements de stop de cette position restent retenus |
| `stop_move_release.refused` | critique | la base refuse la levée ; `refusal` dit pourquoi | `READING_IN_THE_FUTURE` : comparer les horloges du poste et de la base |
| `stop_move_release.not_written` | critique | la base n'a pas confirmé l'écriture | rien : le passage suivant relit la base |
| `stop_move_release.reading_unproven` | avertissement | une lecture n'est pas valable ; l'attente recommence | rien, sauf si cela dure |
| `stop_move_release.link_lost` | avertissement | liaison coupée entre deux lectures ; l'attente recommence | rien, sauf si cela dure |
| `stop_move_release.base_unread` | avertissement | la base ne répond pas ; rien n'est levé | vérifier la base |
| `stop_move_release.position_unrecognised` | critique | une position lue est peut-être celle qu'on attend, sous un autre ticket : rien n'est levé | regarder la position dans le terminal |
| `stop_move_release.hold_ended` | information | deux lectures sans aucune position levée ni inconnue : les entrées ne sont plus retenues | rien |

Personne n'écrit ni ne corrige une levée à la main.
