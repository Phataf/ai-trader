"""Règles de lancement de l'API de lecture (``traderia api serve``, jalon 4.2), sans dépendance au coffre-fort.

- **Adresse** : ``127.0.0.1`` par défaut ; toute adresse qui n'est pas de boucle locale (``0.0.0.0``, ``::``, une
  adresse du réseau) est refusée, sauf option explicite ``--allow-non-loopback``. Pas d'authentification avant le
  jalon 4.7 : l'API ne doit donc pas être joignable hors du poste.
- **Rôle** : toujours ``tia_ui`` (lecture seule). Aucune option ne permet d'en choisir un autre.
- **Provenance** : une base ``OPERATIONAL`` se lit avec la provenance ``XM_DEMO`` (par défaut), une base
  ``SIMULATION`` avec ``SIMULATED`` (option ``--simulation``). ``XM_REAL`` n'est accessible par aucune option (mode
  réel verrouillé, ADR 0006) ; ``check_startup`` refuse tout couple incompatible.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Final

from traderia.core.contracts.enums import DataOrigin

API_ROLE: Final = "tia_ui"
DEFAULT_HOST: Final = "127.0.0.1"
DEFAULT_PORT: Final = 8765


class ApiServeRefusedError(ValueError):
    """Lancement refusé avant toute connexion."""


def is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class ServePlan:
    host: str
    port: int
    origin: DataOrigin
    role: str = API_ROLE

    @property
    def allowed_hosts(self) -> frozenset[str]:
        return frozenset({"127.0.0.1", "localhost", "::1", self.host.strip("[]").lower()})


def plan_serve(*, host: str, port: int, allow_non_loopback: bool, simulation: bool) -> ServePlan:
    """Paramètres validés du lancement ; ``ApiServeRefusedError`` sinon."""
    if not 1024 <= port <= 65535:
        raise ApiServeRefusedError("port hors de la plage 1024-65535")
    if not is_loopback(host) and not allow_non_loopback:
        raise ApiServeRefusedError(
            f"adresse {host!r} hors de la boucle locale : l'API n'a pas d'authentification avant le jalon 4.7 "
            "(option explicite --allow-non-loopback requise)"
        )
    return ServePlan(host=host, port=port, origin=DataOrigin.SIMULATED if simulation else DataOrigin.XM_DEMO)


__all__ = ["API_ROLE", "DEFAULT_HOST", "DEFAULT_PORT", "ApiServeRefusedError", "ServePlan", "is_loopback", "plan_serve"]
