"""Quelles fermetures dues partent à ce passage, et dans quel ordre (ADR 0024, amendement 2, règle 11).

Le programme n'a que neuf envois par minute, un toutes les trois secondes. Quand plusieurs sorties sont dues ensemble :

- **Le danger d'abord.** Les positions sans stop, puis les fermetures déjà essayées deux fois, puis les premiers essais
  des positions que leur stop protège encore, puis les annulations d'ordres en attente, puis les deuxièmes essais. Une
  annulation ne passe donc jamais avant une position sans stop. Dans le doute, une position compte comme sans stop.
- **À égalité**, celle qui attend son tour depuis le plus longtemps (``runtime.exit_turns``) ; si aucune ne l'a encore
  eu, celle qui n'a pas de stop.
- **Quatre fermetures commencées par passage, au plus.** Chacune prend trois secondes : un passage plus long verrait
  trop tard une autre position perdre son stop.
- **Une seule fermeture déjà essayée deux fois par passage**, et seulement si aucune autre n'a commencé avant elle : une
  sortie refusée sans cesse ne prend qu'une place à la fois. Avec ou sans stop, chacune a son tour. Sinon, une position
  sans stop dont la fermeture échoue toujours avant la signature, donc sans délai, garderait cette place pour elle.

Aucun plafond ne bouge : seul change qui attend.
"""

from __future__ import annotations

from enum import IntEnum
from typing import Final

CLOSES_OF_A_PASS: Final = 4
OFTEN: Final = 2
"""Essais à partir desquels une fermeture ne passe plus qu'une par passage."""


class ExitRank(IntEnum):
    """L'ordre complet, du premier au dernier."""

    NO_STOP = 1
    NO_STOP_ONCE = 2
    TRIED_OFTEN = 3  # avec ou sans stop
    FIRST_TRY = 4
    CANCELLATION = 5
    SECOND_TRY = 6


def rank(tries: int, *, no_stop: bool) -> ExitRank:
    """La place d'une fermeture. ``tries`` : ses essais commencés. ``no_stop`` : la lecture de ce passage ne montre
    aucun stop sur sa position, ou ne montre pas sa position."""
    if not tries:
        return ExitRank.NO_STOP if no_stop else ExitRank.FIRST_TRY
    if tries < OFTEN:
        return ExitRank.NO_STOP_ONCE if no_stop else ExitRank.SECOND_TRY
    return ExitRank.TRIED_OFTEN


def has_a_turn(tries: int, *, started: int) -> bool:
    """Cette fermeture peut commencer à ce passage. ``started`` : combien d'autres ont déjà commencé."""
    return started < CLOSES_OF_A_PASS if tries < OFTEN else not started


__all__ = ["CLOSES_OF_A_PASS", "OFTEN", "ExitRank", "has_a_turn", "rank"]
