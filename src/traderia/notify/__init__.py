"""Notifications (lot 1).

Telegram et courriel : alertes dédupliquées, résumé quotidien, rapports périodiques (hebdomadaires, mensuels, de fin
de cycle) et objectifs atteints avec leurs options. Depuis Telegram, seules les commandes qui réduisent le risque sont
acceptées (pause, arrêt) ; aucune ne déplace de fonds.

État au jalon 1.9 : notifications Telegram **sortantes seulement**, en liste fermée (état d'un service, pause des
entrées, arrêt d'urgence ; AC1-19), dédupliquées et limitées en débit (``messages``, ``throttle``, ``telegram``). Aucune
commande entrante n'est lue : la pause ou l'arrêt par Telegram toucherait l'arrêt d'urgence et viendra par une décision
et une PR distinctes. Le courriel, le résumé quotidien et les rapports périodiques restent hors de ce jalon.
"""
