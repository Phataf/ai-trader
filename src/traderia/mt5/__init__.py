"""Connecteur MetaTrader 5 (lot 1). SEUL paquet autorisé à importer MetaTrader5.

Un processus par terminal et par compte : session et reconnexion, vérification du compte et du mode, découverte des
symboles, collecte (ticks, barres, spreads, marge par lot, horloge), exécution des commandes signées,
réconciliation, pont vers le gardien MQL5. Contient aussi le faux terminal (FakeBroker) pour les tests.
"""
