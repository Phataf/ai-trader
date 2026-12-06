"""Collecte des données de marché XM (lot 1, jalon 1.5).

Caractéristiques des symboles, ticks, spreads, barres M1, marge par lot, horloge du serveur, calendrier (via le
gardien), contrôle qualité, rattrapage après coupure et rapport quotidien, avec la provenance ``XM_DEMO``.

Frontières (contrats import-linter) : la collecte lit le marché par les ports du noyau (``traderia.core.ports``),
implémentés par ``traderia.mt5`` et câblés par l'amorçage du service ; elle n'importe ni ``MetaTrader5``, ni
``traderia.mt5``, ni le coffre-fort, ni le contrôle, ni l'IA. Elle ne passe aucun ordre et respecte les débits du
Compliance Engine (``config/compliance.yaml``).
"""
