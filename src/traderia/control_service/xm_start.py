"""Démarrer le service XM : des étapes dans l'ordre, et tout rendu au premier refus (ADR 0058, § 7).

- **Une étape prend, ou lève.** Dès qu'une lève, celles déjà prises sont rendues, de la dernière à la première. Rendre
  l'une en échec n'empêche pas de rendre les autres.
- **Le refus se dit une fois**, critique, avec le nom de l'étape et le type de l'erreur : ni valeur, ni texte. L'erreur
  remonte telle quelle à l'écran de démarrage, qui sait la dire. Si rendre échoue aussi, c'est cette
  erreur-là qui remonte, avec le refus pour origine.

L'ordre des étapes n'est pas écrit ici : l'assemblage le donne, dans l'ordre du § 7.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from traderia.observability.logging import get_logger

_log = get_logger(__name__)

type GiveBack = Callable[[], object]


class StartStep(StrEnum):
    READ_LOCK = "READ_LOCK"  # une autre lecture MT5 est en cours sur ce poste
    DECLARATION = "DECLARATION"  # compte attendu et heure du serveur déclarée
    DATABASE = "DATABASE"  # type, version, deux rôles, limites de durée
    SCOPE = "SCOPE"  # barrières 1 à 3
    TERMINAL = "TERMINAL"  # réservé, ouvert et seul : rien n'est encore pris en base
    LEASE = "LEASE"  # compte reconnu par la base, puis bail
    CONNECTION = "CONNECTION"  # le terminal montre le compte attendu
    ASSEMBLY = "ASSEMBLY"  # une pièce obligatoire manque, ou l'heure du compte est refusée


@dataclass(frozen=True, slots=True)
class Taking:
    """``take`` lève pour refuser, et ne laisse alors rien derrière elle."""

    step: StartStep
    take: Callable[[], object]
    give_back: GiveBack | None = None


def take_in_order(takings: Sequence[Taking], *, account_ref: str) -> tuple[GiveBack, ...]:
    """Ce qui est à rendre à l'arrêt, dans l'ordre où cela a été pris."""
    taken: list[GiveBack] = []
    refused: StartStep | None = None
    try:
        for one in takings:
            refused = one.step
            one.take()
            if one.give_back is not None:
                taken.append(one.give_back)
        refused = None
    finally:
        if refused is not None:
            error = sys.exc_info()[0]
            _log.critical(
                "xm_service.start_refused",
                account_ref=account_ref,
                reasons=[refused.value],
                error_type=None if error is None else error.__name__,
            )
            give_back(taken)
    return tuple(taken)


def give_back(taken: Sequence[GiveBack]) -> None:
    """De la dernière prise à la première. Un échec remonte seulement quand toutes ont été essayées."""
    if not taken:
        return
    try:
        taken[-1]()
    finally:
        give_back(taken[:-1])


__all__ = ["GiveBack", "StartStep", "Taking", "give_back", "take_in_order"]
