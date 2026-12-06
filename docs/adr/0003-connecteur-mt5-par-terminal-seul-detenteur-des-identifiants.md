# ADR 0003 — Connecteur MT5 par terminal, seul détenteur des identifiants

Statut : acceptée, 2026-12-05.

## Contexte

Le paquet MetaTrader5 se connecte à un terminal par processus, sans mode lecture seule : tout processus connecté peut passer un ordre. Il n'est pas prévu pour des appels concurrents.

## Décision

- Un processus `traderia-connector@<account_ref>` par terminal et par compte, sous `svc-tia-exec`, qui seul appelle `MetaTrader5`.
- Il assure session, vérification du compte et du mode, découverte, collecte, calcul de marge par lot, exécution, réconciliation et pont vers le gardien, avec un seul fil d'appel au terminal et un ordonnanceur à priorités : commandes, puis réconciliation, puis collecte.
- Identifiants lus dans le coffre-fort au démarrage, passés à `initialize`, jamais journalisés ; le terminal ne mémorise pas le mot de passe.
- Le mode de remplissage d'un ordre est choisi parmi ceux que le symbole accepte ; un mode non supporté bloque l'envoi.
- Un faux terminal (`FakeBroker`) implémente le même port pour les tests, avec codes de retour, déconnexions, exécutions partielles et latences.

## Conséquences

Aucun autre processus ne peut trader. La collecte partage le terminal avec l'exécution, sous priorité inférieure.

## Alternatives écartées

Processus séparés de collecte et d'exécution sur le même terminal (comportement concurrent non garanti) ; pont MQL5 pour l'exécution (moins testable).
