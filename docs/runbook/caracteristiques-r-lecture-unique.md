# Lecture unique des caractéristiques d'exécution du compte de démo R

Outil : `ops/windows/r-observation-launch.ps1`, qui lance `traderia.mt5.r_symbol_launch`. **Aucun lancement sans la
confirmation écrite du propriétaire, le jour même.** Une lecture qui a appelé MetaTrader est consommée, même en échec.

## Avant

1. Le propriétaire a constaté à l'écran le nom exact du symbole sur R, et ce nom est déclaré pour `xm-demo-r` dans
   `config/demo/symbols.yaml`.
2. `xm-demo-r` est rempli par le propriétaire dans `config/demo/accounts.yaml`.
3. Le terminal de R est ouvert, seul, connecté à son compte de démo. Le symbole est visible dans la liste.
4. Trading algorithmique coupé, option « désactiver le trading par l'API Python » cochée.
5. Aucune boucle, aucune autre lecture, aucun autre programme Python du projet.

## Ce que le rapport donne

`characteristics` porte les valeurs telles que MetaTrader les rend ; `meaning` nomme les cinq codes ;
`answers` répond en clair.

| Champ | Ce qu'il décide |
| --- | --- |
| `trade_exemode` | `MARKET`, `INSTANT`, `REQUEST` ou `EXCHANGE` : la façon dont XM exécute un ordre |
| `volume_min`, `volume_max`, `volume_step` | les tailles acceptées, en lots |
| `trade_stops_level` | distance minimale d'un stop, en points. Zéro ne prouve pas qu'il n'y en a aucune |
| `trade_freeze_level` | distance, en points, sous laquelle un ordre ne se modifie plus. Zéro ne prouve pas qu'il n'y en a aucune |
| `filling_mode` | remplissages permis. Sans `FOK` ni `IOC`, la préparation refuse tout ordre |
| `trade_mode` | sens permis. Seuls `LONG_ONLY`, `SHORT_ONLY` et `FULL` permettent une entrée |
| `order_mode` | types d'ordres permis. Sans `SL`, un stop ne peut pas partir avec l'ordre |
| `expiration_mode` | fins d'ordre permises. Sans `SPECIFIED`, un ordre en attente ne peut pas finir à une heure précise |
| `complete` | faux si une valeur n'a pas pu être lue ; elle vaut alors `null` |
| `mt5_called` | vrai : la lecture est consommée |

Les quatre réponses de `answers` valent `oui`, `non` ou `inconnu` :

| Réponse | Question |
| --- | --- |
| `limit_buy`, `limit_sell` | un ordre limite d'achat, de vente, est-il permis sur ce symbole ? |
| `stop_with_the_order` | un stop peut-il partir avec l'ordre ? |
| `end_at_an_exact_time` | l'ordre en attente peut-il finir à une heure précise, tenue par le serveur ? |

Un réglage à zéro donne `inconnu` : c'est aussi ce que rend un champ pas encore rempli. Seul le sens (`trade_mode`) à
zéro vaut `non` : il veut dire « désactivé ». Quatre `oui` ne prouvent pas qu'XM accepterait l'ordre.

« inconnue » suivi d'un nombre : un code que nos tables ne connaissent pas. Il ne se devine pas : aucune entrée avant
d'en connaître le sens.

Ni prix, ni montant, ni numéro de compte, ni serveur, ni aucun autre champ de la fiche.

## Refus

| Motif | Que faire |
| --- | --- |
| `SYMBOL_NOT_DECLARED` | faire d'abord le constat à l'écran, puis déclarer le nom |
| `SYMBOL_UNKNOWN`, `SYMBOL_OTHER_NAME` | le nom déclaré n'est pas celui du terminal : refaire le constat |
| `SYMBOL_NOT_VISIBLE` | le propriétaire affiche lui-même le symbole ; le programme ne l'ajoute jamais |
| `TERMINAL_NOT_ALONE` | un autre terminal tourne : le fermer |
| `ACCOUNT_…` | le compte ouvert n'est pas celui attendu : fermer R et vérifier |
| `READ_LOCK_HELD` | une autre lecture est en cours |

Tout nouvel essai demande un nouvel accord écrit.
