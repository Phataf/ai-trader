"""Seul point d'import du paquet officiel ``MetaTrader5`` (règle absolue 4) et contrôle de son identité.

Le connecteur ne déclare une provenance XM que si le module qu'on lui a remis est bien le paquet officiel installé
(ADR 0034) : le module chargé sous le nom ``MetaTrader5``, dont le fichier appartient à la distribution ``MetaTrader5``
installée dans l'environnement. Un module simulé pour les tests, même enregistré sous ce nom, n'appartient pas à la
distribution : ses données restent ``SIMULATED``.
"""

from __future__ import annotations

import importlib.metadata
import sys
from pathlib import Path
from types import ModuleType
from typing import Final

from traderia.core.ports import BrokerConnectionError

OFFICIAL_MODULE_NAME: Final = "MetaTrader5"
OFFICIAL_DISTRIBUTION: Final = "MetaTrader5"


class OfficialModuleUnavailableError(BrokerConnectionError):
    """Le paquet officiel n'est pas installé (poste non Windows ou extra ``mt5`` absent)."""


def load_official_module() -> ModuleType:
    """Importe le paquet officiel. L'import n'ouvre aucune connexion : seul ``initialize`` le fait."""
    try:
        import MetaTrader5  # noqa: PLC0415 - import tardif : le paquet n'existe que sous Windows
    except ImportError as exc:
        raise OfficialModuleUnavailableError("paquet MetaTrader5 absent (Windows, extra mt5)") from exc
    module: ModuleType = MetaTrader5
    return module


def _distribution_files() -> frozenset[Path]:
    try:
        files = importlib.metadata.files(OFFICIAL_DISTRIBUTION)
    except importlib.metadata.PackageNotFoundError:
        return frozenset()
    return frozenset(Path(str(f.locate())).resolve() for f in files or ())


def is_official_module(module: object) -> bool:
    """Vrai seulement pour le paquet officiel installé : même objet que ``sys.modules['MetaTrader5']``, même nom, et
    fichier d'origine appartenant à la distribution ``MetaTrader5``."""
    if not isinstance(module, ModuleType) or module.__name__ != OFFICIAL_MODULE_NAME:
        return False
    if sys.modules.get(OFFICIAL_MODULE_NAME) is not module:
        return False
    origin = getattr(module, "__file__", None)
    if not origin:
        return False
    return Path(origin).resolve() in _distribution_files()
