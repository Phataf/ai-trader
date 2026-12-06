"""Coffre-fort de secrets (lot 1). Nommé vault pour ne pas masquer le module standard secrets.

Implémentation Windows de SecretStore (DPAPI via keyring), propre à chaque compte de service. Écriture uniquement
par la CLI d'administration, saisie masquée au clavier. Importable seulement par mt5, control, models_gateway,
sources, notify et api.
"""

from .dpapi import DpapiUnavailableError
from .stores import (
    DpapiFileSecretStore,
    KeyringSecretStore,
    ReadOnlySecretStore,
    SecretNotFoundError,
    WritableSecretStore,
    open_secret_store,
)

__all__ = [
    "DpapiFileSecretStore",
    "DpapiUnavailableError",
    "KeyringSecretStore",
    "ReadOnlySecretStore",
    "SecretNotFoundError",
    "WritableSecretStore",
    "open_secret_store",
]
