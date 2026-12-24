"""Racine de composition du service (ADR 0044) : adaptateurs des ports, aucune décision, aucun secret.

- ``broker`` : faits du courtier (``BrokerFactsPort``) lus sur le port du connecteur (tâche 4.17a).

- ``simulated_service`` : service de contrôle d'une session **simulée**, assemblé sur ces adaptateurs.
- ``entry_point`` : commande ``traderia-runtime``, qui n'ouvre que DEV-SIM et un courtier factice.

Aucune connexion à un terminal : hors de la simulation, la racine reçoit des ports déjà ouverts.
"""
