"""Racine de composition du service (ADR 0044) : adaptateurs des ports, aucune décision, aucun secret.

- ``broker`` : faits du courtier (``BrokerFactsPort``) lus sur le port du connecteur (tâche 4.17a).

Aucun point d'entrée, aucune connexion : la racine reçoit des ports déjà ouverts. Les autres adaptateurs arrivent dans
des PR séparées.
"""
