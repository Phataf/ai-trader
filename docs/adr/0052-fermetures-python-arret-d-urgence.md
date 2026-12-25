# ADR 0052 — Fermetures signées par Python sous l'arrêt d'urgence, en seconde voie du gardien (v1.2)

Statut : Approuvée le 2026-12-21, texte-proprietaire-1135.txt. Projet
rédigé par le chantier 1 pour le propriétaire. Numéro 0052, attribué par Principal. Texte seul.
Complète l'ADR 0027 sans la modifier : la voie d'exception du gardien reste entière.

Depuis la v1 (3ddbc42c), selon la relecture du chantier 6 (92fa6685) :
- l'annulation d'un ordre en attente est gardée, et un test de simulation est ajouté ;
- la limite de la seconde voie est remplacée par trois lignes, droit par droit ;
- les conséquences disent combien de demandes de fermeture reçoit chaque position.

Depuis la v1.1 : la ligne 2 de la limite est au conditionnel, puisqu'elle repose sur l'hypothèse H-PY-EA-PERM.

## Contexte

- Aujourd'hui, `CLOSE_ALL_AND_LOCK` agit seulement par le verrou, que le gardien applique seul.
  - `control/kill_switch.py` le dit : « Ce module ne ferme aucune position et n'envoie aucun ordre ».
  - C'est la voie d'exception de l'ADR 0027, qui fonctionne sans Python et sans base.
- Le contrat réserve déjà un motif `KILL_SWITCH` aux commandes de gestion signées, avec `kill_switch_command_id`.
  Seules deux actions y sont permises : fermer une position (`CLOSE`) ou annuler un ordre en attente
  (`CANCEL_PENDING`). Aucun code ne les émet.
- Si le gardien ne ferme pas (absent, arrêté, silencieux, mal configuré), seuls les stops serveur protègent les
  positions ouvertes. Le verrou reste posé, mais rien ne ferme.
- **Ce que couvre cette seconde voie, droit par droit.** Le gardien réunit quatre droits sous un seul
  `TRADE_DISABLED` (`TradingAllowed()` dans `Guardian.mq5`). Leur effet sur Python diffère :
  1. le trading algorithmique coupé dans le **terminal** (`TERMINAL_TRADE_ALLOWED`) bloque aussi Python
     (H-FAKE-03, code 10027, à vérifier). Aucune des deux voies ne ferme alors ;
  2. un droit retiré au **seul gardien** (`MQL_TRADE_ALLOWED`, propriété du programme) ne bloquerait pas Python :
     la seconde voie le couvrirait. C'est une hypothèse nommée, **H-PY-EA-PERM**, à vérifier en démo ;
  3. l'effet des droits du **compte** (`ACCOUNT_TRADE_ALLOWED`, `ACCOUNT_TRADE_EXPERT`) sur Python est inconnu.
- La seconde voie couvre aussi un gardien absent, arrêté, silencieux ou mal configuré.
- En base, `kill_switch_command_id` est une clé étrangère vers `tia.kill_switch_commands`. Vérifié par lecture sur
  `main` (d471c98) : aucun code de `src` n'écrit cette table. Le journal de l'arrêt est un fichier local, dont la
  copie en base n'existe pas encore.
- H-XM-CLOSE-BY-TICKET (`docs/runbook/xm-facts.md`) est encore « à vérifier ». Sur un compte en couverture, elle dit
  qu'une fermeture par ticket d'une position déjà fermée est refusée sans effet, et n'ouvre jamais de position
  inverse.

## Décision proposée

Sous `CLOSE_ALL_AND_LOCK`, le service de contrôle émet aussi des commandes de gestion signées, de motif
`KILL_SWITCH`. C'est une **seconde voie**, jamais à la place du gardien. Quatre conditions s'appliquent :

1. **Par ticket, de position ou d'ordre relu, en couverture seulement** (H-ACC-01).
   - `CLOSE` vise un ticket de position relu, pour son volume relu entier.
   - `CANCEL_PENDING` vise un ticket d'ordre en attente relu. Annuler un ordre en attente réduit le risque : il ne
     deviendra pas une position.
   - Si l'ordre est exécuté entre la lecture et l'annulation, l'annulation est refusée. La position née de cet ordre
     est vue au passage suivant, puis fermée par ticket. Un test de simulation le prouve.
   - Jamais de fermeture par symbole, jamais de compensation, jamais `MOVE_STOP` ni `PARTIAL_CLOSE`.
   - Un compte qui n'est pas en couverture ne reçoit aucune de ces commandes.
2. **H-XM-CLOSE-BY-TICKET éprouvée en démo** avant toute forme XM de cette voie, à l'étape transactionnelle et avec
   l'accord du propriétaire.
   - En simulation, un test de course avec le simulateur de gardien : le gardien ferme d'abord, et la fermeture de
     Python sur le ticket parti est refusée sans effet, sans position inverse.
   - Le cas inverse est aussi testé : Python ferme d'abord, et le gardien ne trouve plus rien.
   - Précision acceptée par le propriétaire après ce texte : une annulation (`CANCEL_PENDING`) n'attend pas cette
     preuve, car elle n'ouvre aucune position (ADR 0058, § 8).
3. **La copie de l'arrêt en base est écrite avant la première commande `KILL_SWITCH`**, dans
   `tia.kill_switch_commands`, puisque la clé étrangère l'exige.
   - Son écrivain est une PR préalable distincte.
   - Une copie absente ou illisible n'émet aucune commande `KILL_SWITCH`. Le gardien et les stops restent les
     protections, et un journal critique est émis.
4. **Aucune de ces commandes ne lève ni n'assouplit un verrou.**
   - Elles passent sous le verrou comme des sorties.
   - Le réarmement reste le document signé du propriétaire (`RearmDocument`).
   - L'ordre d'`engage` est inchangé : le verrou est écrit avant le journal.

Le reste suit les sorties protectrices du signataire des sorties :
- même clé de commandes (ADR 0023) ;
- même écriture au journal avant tout envoi ;
- même audit `management_command.issued`, par identifiants seulement ;
- relances par `next_step`, une issue inconnue réconciliée d'abord.

Le plan de phase les traite comme des fermetures : jamais refusées au plafond, toujours comptées quand elles sont
envoyées.

## Conséquences

- Positif :
  - une fermeture reste possible quand le gardien ne ferme pas et que Python et le terminal fonctionnent, y compris
    quand seul le droit propre du gardien manque (H-PY-EA-PERM) ;
  - les deux voies sont journalisées et réconciliées.
- Négatif :
  - sous l'arrêt, avec les deux voies actives, **chaque position reçoit en général deux demandes de fermeture**, dont
    une refusée sans effet. Elles puisent dans la réserve des sorties (ADR 0040), et elles comptent dans les
    plafonds du plan de phase si elles partent ;
  - une course à traiter entre les deux voies, d'où la condition 2 ;
  - une PR préalable pour la copie en base.
- Inchangé :
  - le gardien reste la seule voie sans Python ni base ;
  - un terminal où le trading algorithmique est coupé n'est fermé par aucune des deux voies (ligne 1 ci-dessus) ;
  - l'ADR du gardien (protocole 2) publie ces droits séparément : l'alerte pourra dire lequel manque. Sous le verrou,
    Python émet ses fermetures dans tous les cas ; un refus se constate, puis se relance par `next_step`.

## Alternatives écartées

- **Le gardien seul**, c'est-à-dire l'état actuel. Un gardien absent ou silencieux ne laisse que les stops serveur.
- **Python à la place du gardien.** Python ou la base peuvent être indisponibles, et c'est précisément le cas que
  couvre le gardien (ADR 0027).

## Ce que ce texte n'autorise pas

- Aucune exécution, aucun ordre XM, aucun `order_check`, aucune connexion nouvelle.
- Aucun chargement ni aucune compilation du gardien.
- Aucune migration appliquée à une base persistante.
- Aucun code de cette voie avant l'accord écrit du propriétaire. Le code vient ensuite, tests d'abord, après la PR
  préalable de la copie en base.

## Question au propriétaire

Sous l'arrêt d'urgence qui ferme tout, Python émet-il aussi des fermetures signées par ticket, en seconde voie du
gardien, aux quatre conditions ci-dessus ? OUI / NON.

Fin — c1-projet-adr-fermeture-python-arret-urgence-v1.2
