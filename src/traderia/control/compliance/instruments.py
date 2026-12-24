"""Instrument canonique d'un symbole MT5, selon la déclaration de son compte.

Un même instrument porte parfois deux noms, et deux noms proches désignent parfois deux instruments. Les règles qui
comparent des positions lisent donc l'instrument déclaré. Un symbole non déclaré est inconnu (``None``) : jamais
rapproché d'un nom voisin, jamais tenu pour « aucun lien ».
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Protocol


class Instruments(Protocol):
    def of(self, account_ref: str, symbol: str) -> str | None:
        """Instrument du symbole sur ce compte ; ``None`` : inconnu."""
        ...


@dataclass(frozen=True, slots=True)
class DeclaredInstruments:
    """Compte, puis symbole MT5 exact, puis instrument. Un compte absent n'a aucun instrument connu."""

    by_account: Mapping[str, Mapping[str, str]]

    def of(self, account_ref: str, symbol: str) -> str | None:
        return self.by_account.get(account_ref, {}).get(symbol)


class _ExactNames:
    def of(self, account_ref: str, symbol: str) -> str | None:
        del account_ref
        return symbol


EXACT_NAMES: Final[Instruments] = _ExactNames()
"""Comparaison par nom MT5 exact, pour une règle appelée seule. Le jugement des entrées ne l'accepte pas : il exige une
``DeclaredInstruments``."""


def linked(instruments: Instruments, held: tuple[str, str], asked: tuple[str, str]) -> bool | None:
    """Les deux couples (compte, symbole) désignent-ils le même instrument ? ``None`` : l'un des deux est inconnu."""
    one, other = instruments.of(*held), instruments.of(*asked)
    return None if one is None or other is None else one == other


__all__ = ["EXACT_NAMES", "DeclaredInstruments", "Instruments", "linked"]
