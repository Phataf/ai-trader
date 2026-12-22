"""Service de contrôle : lit, assemble et juge une intention d'entrée, jusqu'aux deux décisions (jalon 1.7).

Seul paquet à réunir ``traderia.control`` et ``traderia.cycles`` ; aucun autre ne l'importe. Il n'émet aucune commande,
n'envoie rien et n'ouvre aucune base. Il n'écrit qu'une chose, le registre virtuel, par son port (``RegisterPort``).

Le jugement ne connaît que les entrées (``TradeIntent``) et ne partage rien avec les sorties : ni verrou, ni file.
``exit_recovery`` tient le carnet des sorties ; ``loop`` fixe l'ordre d'un passage, sorties d'abord, sur un seul fil.
"""
