"""Ce que le propriétaire déclare d'un compte servi par le service XM, jugé avant toute lecture (ADR 0058, § 7,
étape 3).

- **L'heure du serveur se mesure toujours.** Sous l'heure UTC, celle d'une position serait fausse de plusieurs heures,
  sans aucune erreur (ADR 0055). Un serveur vraiment à l'heure UTC se déclare comme les autres : sa mesure donne un
  écart nul. Le compte d'une session simulée suit la même règle : le service se développe comme il servira.
- **Le numéro du programme** marque nos ordres. ``0`` est celui des ordres passés à la main : une position du
  propriétaire passerait alors pour la nôtre, et le programme la fermerait.

Le compte, l'heure et le numéro ne se déclarent qu'ici : le démarrage compare ensuite chaque pièce à cette déclaration.
Un refus nomme ce qui ne va pas, jamais la valeur.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from traderia.config.accounts import SimulatedAccountConfig

SMALLEST_MAGIC: Final = 1
LARGEST_MAGIC: Final = 2_147_483_647
"""Les bornes de la simulation (``config.simulation_service``) : un entier signé de 32 bits, positif."""


class DeclaredHour(StrEnum):
    """Les valeurs de ``mt5.timestamps.TimestampConvention``, que ce paquet n'a pas le droit d'importer."""

    UTC = "UTC"
    SERVER_LOCAL = "SERVER_LOCAL"


@dataclass(frozen=True, slots=True, kw_only=True)
class XmDeclaration:
    account: SimulatedAccountConfig
    hour: DeclaredHour | None  # ``None`` : personne ne l'a déclarée
    magic: int


class DeclarationRefusedError(ValueError):
    """Déclaration refusée, avec toutes ses raisons."""

    def __init__(self, refusals: tuple[str, ...]) -> None:
        self.refusals = refusals
        super().__init__("déclaration refusée : " + " ; ".join(refusals))


def declaration_refusals(declared: XmDeclaration) -> tuple[str, ...]:
    refusals = []
    if declared.hour is None:
        refusals.append("heure du serveur non déclarée")
    elif declared.hour is not DeclaredHour.SERVER_LOCAL:
        refusals.append("heure du serveur déclarée en UTC : elle se mesure, même si le serveur est à cette heure")
    if not SMALLEST_MAGIC <= declared.magic <= LARGEST_MAGIC:
        refusals.append("numéro du programme hors des bornes")
    return tuple(refusals)


def require_declaration(declared: XmDeclaration) -> None:
    if refusals := declaration_refusals(declared):
        raise DeclarationRefusedError(refusals)


__all__ = [
    "LARGEST_MAGIC",
    "SMALLEST_MAGIC",
    "DeclarationRefusedError",
    "DeclaredHour",
    "XmDeclaration",
    "declaration_refusals",
    "require_declaration",
]
