"""Les fermetures abîmées en base, dans la boucle d'un compte XM : ce qui s'en lit, et quand.

- **Au démarrage**, avant toute entrée : la base est relue, sans attendre qu'une fermeture soit demandée. Tant que cette
  lecture n'a pas réussi, les entrées restent fermées (``doubts``).
- **Ensuite, chaque minute, mais seulement s'il y a une raison** : une ligne est abîmée, donc sa réparation est à voir ;
  ou une commande sans issue ne se relit plus, donc sa ligne vient peut-être de s'abîmer.
- **À chaque passage**, après la relecture des issues inconnues : quelles positions ouvertes sont retenues par une
  fermeture abîmée et sans issue. La règle est celle de l'émetteur, qui refuse alors toute fermeture
  (``ExitIssuer.held_by_damage``).

**Un échec ici ne regarde que lui.** Ni l'étape des issues, ni l'examen des sorties n'en dépendent : le gardien ferme
tout le compte quand les sorties ne sont plus examinées. L'alerte en cours reste, et la lecture se refait. Une base ou
un terminal perdus interrompent le passage, comme partout.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Final, Protocol
from uuid import UUID

from traderia.control.proof_schedule import ProofSchedule
from traderia.core.ports import BrokerPosition
from traderia.mt5.xm_settling import NOT_READ, OutcomesRead
from traderia.storage.db.records import DamagedClose

from .xm_failures import XmFailures
from .xm_steps import Outcomes

_AT_THE_START: Final = "au démarrage"
_AGAIN: Final = "une ligne est abîmée, ou peut-être"


class Issuer(Protocol):
    """``control.exit_issuance.ExitIssuer``."""

    @property
    def damaged(self) -> frozenset[UUID]: ...

    def look(self, damaged: Iterable[DamagedClose]) -> None: ...

    def held_by_damage(self, positions: Iterable[BrokerPosition]) -> frozenset[int]: ...


class DamageWatch:
    """La relecture des issues, puis ce qu'elle change pour les positions. ``read`` : ``ContractStore.damaged_closes``,
    pour ce compte. ``positions`` : celles de ce passage, ou ``None`` si elles n'ont pas été lues. ``tell`` :
    ``DamagedCloses.positions_held``."""

    def __init__(
        self,
        outcomes: Outcomes,
        *,
        read: Callable[[], Iterable[DamagedClose]],
        issuer: Issuer,
        positions: Callable[[], tuple[BrokerPosition, ...] | None],
        tell: Callable[[frozenset[int]], None],
        failures: XmFailures,
        monotonic: Callable[[], float],
    ) -> None:
        self._outcomes = outcomes
        self._read, self._issuer, self._positions = read, issuer, positions
        self._tell, self._failures = tell, failures
        self._schedule = ProofSchedule(monotonic)
        self._looked = False

    def run(self) -> OutcomesRead:
        found = self._outcomes.run()
        why = self._why(found)
        if why is not None and self._schedule.due(why):
            read = self._failures.done("damaged_closes", self._look)
            self._looked = self._looked or read
            (self._schedule.read if read else self._schedule.failed)(why)
        if self._looked:
            self._failures.done("held_by_damage", self._judge)
        return found

    def _why(self, found: OutcomesRead) -> str | None:
        """La raison de relire la base, ou ``None``."""
        if not self._looked:
            return _AT_THE_START
        return _AGAIN if self._issuer.damaged or NOT_READ in found.unproven else None

    def doubts(self) -> tuple[str, ...]:
        """Avant toute entrée. La ligne abîmée elle-même est un doute à part (``ExitIssuer.damaged``)."""
        return () if self._looked else ("fermetures abîmées pas encore cherchées en base",)

    def _look(self) -> bool:
        self._issuer.look(self._read())
        return True

    def _judge(self) -> bool:
        positions = self._positions()
        if positions is not None:
            self._tell(self._issuer.held_by_damage(positions))
        return True


__all__ = ["DamageWatch"]
