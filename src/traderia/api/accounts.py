"""Comptes de démo déclarés par le propriétaire, lus pour l'API sans leur numéro ni leur serveur (jalon 4.2).

``config/demo/accounts.yaml`` (local, ignoré par git) contient aussi le numéro du compte, le serveur, le chemin du
terminal et le nom de l'entrée du coffre-fort. Ce module n'en garde que trois champs (``account_ref``, ``approach``,
``account_type``) : les autres ne sont jamais copiés dans un objet de l'API. Le type de compte reste « déclaré par le
propriétaire » tant que la lecture du terminal (chantier 1) ne l'a pas confirmé.

L'API n'importe pas ``traderia.mt5`` (contrat ``import-linter``) : elle relit le fichier avec le chargeur YAML strict
du projet.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from traderia.api.schemas import Availability, DeclaredAccount
from traderia.config.loading import ConfigError, read_yaml

DEFAULT_ACCOUNTS_PATH: Final = Path("config/demo/accounts.yaml")
_KEPT: Final = ("account_ref", "approach", "account_type")


@dataclass(frozen=True, slots=True)
class DeclaredAccounts:
    availability: Availability
    accounts: tuple[DeclaredAccount, ...] = ()


def load_declared_accounts(path: Path = DEFAULT_ACCOUNTS_PATH) -> DeclaredAccounts:
    """Comptes déclarés ; fichier absent : ``NOT_DEPLOYED`` ; fichier illisible ou invalide : ``UNAVAILABLE``.

    Une entrée qui n'est pas de démo est ignorée (le mode réel est verrouillé ailleurs ; l'interface ne l'affiche
    pas). Aucun message d'erreur ne cite le contenu du fichier."""
    if not path.is_file():
        return DeclaredAccounts(Availability.NOT_DEPLOYED)
    try:
        entries = read_yaml(path).get("accounts")
        if not isinstance(entries, list):
            return DeclaredAccounts(Availability.UNAVAILABLE)
        accounts = tuple(
            DeclaredAccount.model_validate({key: entry.get(key) for key in _KEPT})
            for entry in entries
            if isinstance(entry, dict) and entry.get("mode") == "DEMO"
        )
    except (ConfigError, ValidationError):
        return DeclaredAccounts(Availability.UNAVAILABLE)
    return DeclaredAccounts(Availability.AVAILABLE, accounts)


__all__ = ["DEFAULT_ACCOUNTS_PATH", "DeclaredAccounts", "load_declared_accounts"]
