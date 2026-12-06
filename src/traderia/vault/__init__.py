"""Coffre-fort de secrets (lot 1). Nommé vault pour ne pas masquer le module standard secrets.

Implémentation Windows de SecretStore (DPAPI via keyring), propre à chaque compte de service. Écriture uniquement
par la CLI d'administration, saisie masquée au clavier. Importable seulement par mt5, control, models_gateway,
sources, notify et api.
"""
