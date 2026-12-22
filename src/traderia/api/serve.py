"""Règles de lancement de l'API de lecture (``traderia api serve``, jalon 4.2), sans dépendance au coffre-fort.

- **Adresse** : ``127.0.0.1`` par défaut ; seule une adresse IP littérale de boucle locale est acceptée
  (``127.0.0.0/8`` ou ``::1``). Tout le reste est refusé **sans exception** : ``0.0.0.0``, ``::``, une adresse du
  réseau, une adresse IPv6 qui encapsule une IPv4, et tout nom d'hôte, ``localhost`` compris (sa résolution ne dépend
  pas de nous). Pas d'authentification avant le jalon 4.7 : l'API ne doit pas être joignable hors du poste, et aucune
  option ne l'ouvre (décision de la coordination du 2026-12-08 ; une option reviendra avec l'authentification, sous
  revue).
- **Rôle** : toujours ``tia_ui`` (lecture seule). Aucune option ne permet d'en choisir un autre.
- **Provenance** : une base ``OPERATIONAL`` se lit avec la provenance ``XM_DEMO`` (par défaut), une base
  ``SIMULATION`` avec ``SIMULATED`` (option ``--simulation``). ``XM_REAL`` n'est accessible par aucune option (mode
  réel verrouillé, ADR 0006) ; ``check_startup`` refuse tout couple incompatible.
- **Port** : ``8766`` est refusé. Il est réservé à l'API de simulation (``traderia api serve-sim``), que l'interface
  nomme d'après son port : les données du propriétaire ne doivent pas s'y lire.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from typing import Final

from traderia.core.contracts.enums import DataOrigin

API_ROLE: Final = "tia_ui"
DEFAULT_HOST: Final = "127.0.0.1"
DEFAULT_PORT: Final = 8765
SIMULATION_API_PORT: Final = 8766  # ``traderia api serve-sim`` seulement


class ApiServeRefusedError(ValueError):
    """Lancement refusé avant toute connexion."""


def is_loopback(host: str) -> bool:
    """Adresse IP littérale de boucle locale ; un nom d'hôte n'en est jamais une."""
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return False
    return address.is_loopback


@dataclass(frozen=True, slots=True)
class ServePlan:
    host: str
    port: int
    origin: DataOrigin
    role: str = API_ROLE

    @property
    def allowed_hosts(self) -> frozenset[str]:
        return frozenset({"127.0.0.1", "localhost", "::1", self.host.strip("[]").lower()})


def plan_serve(*, host: str, port: int, simulation: bool) -> ServePlan:
    """Paramètres validés du lancement ; ``ApiServeRefusedError`` sinon."""
    if not 1024 <= port <= 65535:
        raise ApiServeRefusedError("port hors de la plage 1024-65535")
    if port == SIMULATION_API_PORT:
        raise ApiServeRefusedError(
            f"port {port} réservé à l'API de simulation : lancer « traderia api serve-sim », ou choisir un autre port"
        )
    if not is_loopback(host):
        raise ApiServeRefusedError(
            f"adresse {host!r} refusée : boucle locale seulement (127.0.0.1 ou ::1), l'API n'a pas "
            "d'authentification avant le jalon 4.7"
        )
    return ServePlan(host=host, port=port, origin=DataOrigin.SIMULATED if simulation else DataOrigin.XM_DEMO)


# Secret du rôle ``tia_ui`` : généré aléatoirement (``traderia db role-secret`` : 32 octets, 43 caractères). Un secret
# plus court ou peu varié trahit une saisie à la main ; il est refusé. La non-divulgation, elle, ne dépend pas de ce
# seuil : la valeur ne passe dans aucun message, aucune réponse, aucune erreur (le filtre des journaux en plus).
MIN_SECRET_CHARS: Final = 32
MIN_SECRET_DISTINCT_CHARS: Final = 16


def check_secret_strength(value: str) -> None:
    """Refuse un secret trop court ou trop peu varié pour avoir été généré ; le message ne cite jamais la valeur."""
    if len(value) < MIN_SECRET_CHARS or len(set(value)) < MIN_SECRET_DISTINCT_CHARS:
        raise ApiServeRefusedError(
            f"secret de {API_ROLE} trop faible (au moins {MIN_SECRET_CHARS} caractères variés) : "
            "générez-le avec « traderia db role-secret tia_ui », jamais à la main"
        )


__all__ = [
    "API_ROLE",
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "MIN_SECRET_CHARS",
    "MIN_SECRET_DISTINCT_CHARS",
    "ApiServeRefusedError",
    "ServePlan",
    "check_secret_strength",
    "is_loopback",
    "plan_serve",
]
