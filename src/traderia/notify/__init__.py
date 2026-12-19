"""Notifications (lot 1).

Telegram et courriel : alertes dédupliquées, résumé quotidien, rapports périodiques (hebdomadaires, mensuels, de fin
de cycle) et objectifs atteints avec leurs options. Depuis Telegram, seules les commandes qui réduisent le risque sont
acceptées (pause, arrêt) ; aucune ne déplace de fonds.

État au jalon 1.9 : notifications Telegram **sortantes seulement**, en liste fermée (état d'un service, pause des
entrées, arrêt d'urgence ; AC1-19), dédupliquées et limitées en débit (``messages``, ``throttle``, ``telegram``). Aucune
commande entrante n'est lue : la pause ou l'arrêt par Telegram toucherait l'arrêt d'urgence et viendra par une décision
et une PR distinctes. Le courriel, le résumé quotidien et les rapports périodiques restent hors de ce jalon.

Alerte d'un compte hors couverture (option (a) du propriétaire, accord provisoire) : quatrième sorte de la liste
fermée (``NotificationKind.OFF_COVERAGE`` : début, rappel, fin d'épisode), critique tant que l'épisode dure, portée par
``off_coverage.OffCoverageRelay`` sur le port ``Notifier``. La session du compte est refusée par le contrôle avant toute
notification et ne dépend jamais de la livraison. Aucun envoi réel sans un accord distinct du propriétaire.

Tâche 4.11 (E1 à E5) : les transitions de commande (transmise, exécutée en tout ou en partie, non exécutée, issue
incertaine avec rappel et issue fixée, stop serveur vérifié ou non) arrivent par le port du noyau
``traderia.core.order_notices.OrderNotifier``, appelé par la passerelle d'exécution. ``order_messages`` les rend par des
gabarits fixes ; pour le premier ordre, ``LogOrderNotifier`` les écrit au journal seulement, Telegram demandant une
autorisation distincte du propriétaire.

Paramètres de conception (choisis par le projet, ce ne sont pas des faits XM ni des faits Telegram) :

- déduplication : un même message (même ``dedup_key``) n'est pas renvoyé pendant 900 s (``Deduplicator``) ;
- débit : au plus 10 notifications par fenêtre glissante de 60 s, chacune envoyée à chaque salon (``RateLimiter``) ;
- liste blanche : 1 à 10 salons.

Hypothèse nommée **H-NOTIFY-TELEGRAM-LIMIT** : l'API Bot de Telegram limite le débit d'envoi d'un robot (de l'ordre
d'un message par seconde et par salon, et d'une vingtaine par minute dans un groupe, selon sa documentation
publique) ; ces limites ne sont ni mesurées ni garanties ici. Nos 10 messages par 60 s visent à rester en dessous ; un
refus du service est classé ``HTTP_STATUS`` ou ``REJECTED`` et le message est retenté au suivant, jamais en boucle.
"""
