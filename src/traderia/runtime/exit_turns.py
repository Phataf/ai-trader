"""La réserve des lectures, tour à tour entre les sorties dues (ADR 0024, amendement 2).

- **À qui d'abord** : à la sortie qui n'a pas eu la réserve depuis le plus longtemps. Une sortie neuve ne l'a jamais
  eue : elle passe première, une fois. Une sortie qui échoue toujours ne prend donc pas la place des autres.
- **Une fois par passage et par sortie.** Un nouvel essai au même passage lit dans la part ordinaire, comme avant.
- **Combien par passage, et dans quel ordre** : ``control_service.exit_order``. Un essai compte dès sa première lecture.
  Après un redémarrage, seules comptent les fermetures déjà signées.
- **Rien ne s'ouvre sans la place de toute une fermeture** : son envoi, à l'instant où il viendra (``SendQuota.room``),
  et ses lectures (``exit_reads.room_for_a_close``). La sortie qui n'a pas pu commencer garde son tour.
- **Un nouvel essai laisse la place aux premiers.** Après un échec certain, une fermeture ne reprend une place d'envoi
  que s'il en reste une, dans la minute, pour chaque position dont aucune fermeture n'est encore signée
  (``exit_reads.leaves_room``). Signée puis refusée chez nous, elle compte comme tentée. Aucun plafond ne bouge : seul
  change qui attend.

Rien ne se garde sur disque : après un redémarrage, chaque sortie est neuve. Un seul fil, celui de la boucle.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from contextlib import AbstractContextManager, nullcontext

from traderia.control.exits import ExitDuty
from traderia.control.position_identity import PositionNumbers
from traderia.control_service.exit_order import has_a_turn
from traderia.control_service.loop import DueExit
from traderia.mt5.exit_reads import (
    READS_BEFORE_PREPARING,
    ExitReads,
    Places,
    leaves_room,
    room_for_a_close,
    seconds_before_preparing,
)


class ExitTurns:
    def __init__(self) -> None:
        self._had: dict[int | None, int] = {}  # essais par ticket ; celle qui attend depuis le plus longtemps d'abord
        self._now: set[int] = set()  # à ce passage

    def begin(self) -> None:
        """Au début de chaque passage."""
        self._now.clear()

    def order(self, closes: Iterable[DueExit]) -> tuple[DueExit, ...]:
        """Les jamais servies d'abord, dans l'ordre reçu, puis les autres, la plus ancienne en tête."""
        found = tuple(closes)
        rank = {ticket: place for place, ticket in enumerate(self._had)}
        fresh = (one for one in found if one.position_ticket not in rank)
        served = (one for one in found if one.position_ticket in rank)
        return *fresh, *sorted(served, key=lambda one: rank[one.position_ticket])

    def take(self, position_ticket: int) -> bool:
        """``False`` : déjà servie à ce passage."""
        if position_ticket in self._now:
            return False
        self._now.add(position_ticket)
        self._had[position_ticket] = self._had.pop(position_ticket, 0) + 1  # en queue
        return True

    def served(self, position_ticket: int | None) -> bool:
        """À ce passage."""
        return position_ticket in self._now

    @property
    def started(self) -> int:
        """Combien de fermetures ont commencé à ce passage."""
        return len(self._now)

    def tries(self, duty: ExitDuty) -> int:
        """Ses essais commencés, signés ou non ; après un redémarrage, ses fermetures signées."""
        return max(len(duty.commands), self._had.get(duty.position_ticket, 0))

    def keep(self, due: Collection[DueExit]) -> None:
        """Oublie les sorties finies : rouverte, l'une d'elles est neuve."""
        tickets = {one.position_ticket for one in due}
        self._had = {ticket: tries for ticket, tries in self._had.items() if ticket in tickets}


class DueReads:
    """Ce que ``SignedExitSender`` demande avant de lire pour une sortie due."""

    def __init__(
        self,
        reserve: ExitReads,
        *,
        places: Places,
        send: Callable[[float], bool],
        turns: ExitTurns,
        seen: Callable[[], frozenset[PositionNumbers] | None],
        untried: Callable[[], int],
    ) -> None:
        """``send`` : ``SendQuota.room``, une place d'envoi sera libre après tant de secondes. ``seen`` : les positions
        de la lecture générale de ce passage, qui est prouvée ; ``None`` si elle manque. ``untried`` : combien n'ont
        encore eu aucune fermeture signée."""
        self._reserve = reserve
        self._places = places
        self._send = send
        self._turns = turns
        self._untried = untried
        self.seen = seen

    def room(self, duty: ExitDuty) -> bool:
        """C'est son tour, et une fermeture commencée irait au bout : sa place d'envoi, et toutes ses lectures. Un
        nouvel essai laisse en plus les places des premiers. Déjà commencée à ce passage, elle a gardé son tour."""
        turns = self._turns
        if not turns.served(duty.position_ticket) and not has_a_turn(turns.tries(duty), started=turns.started):
            return False
        first = seconds_before_preparing(self._places, READS_BEFORE_PREPARING)
        if not (self._send(first) and room_for_a_close(self._places)):
            return False
        return not duty.commands or leaves_room(self._places, self._untried())

    def opened(self, duty: ExitDuty) -> AbstractContextManager[None]:
        return self._reserve.due(duty) if self._turns.take(duty.position_ticket) else nullcontext()


__all__ = ["DueReads", "ExitTurns"]
