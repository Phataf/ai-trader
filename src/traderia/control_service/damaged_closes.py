"""Une fermeture signée abîmée en base : ce que le journal en dit, et tant que cela dure.

Deux lignes, qui ne disent pas la même chose.

- ``management_command_record_damaged`` : une ligne de la base a changé. Les entrées restent fermées jusqu'à sa
  réparation, même si la fermeture est finie depuis longtemps. L'émetteur la dit, et en dit la fin
  (``control.exit_issuance``).
- ``damaged_close.position_held`` : une position **ouverte** ne peut plus être fermée par le programme, parce qu'une
  fermeture abîmée et sans issue la vise peut-être. Elle finit quand l'issue s'écrit, ou quand la position a disparu.

Chacune se redit toutes les cinq minutes. Sans cela, au bout d'une heure, le lecteur des alertes écrirait qu'elle « ne
se répète plus ». Une ligne répétée reste le même incident : aucun message de plus.

**Rien ne se lit ici, et rien ne se conclut du silence** : une lecture en échec n'est pas donnée, et l'alerte reste.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final
from uuid import UUID

from traderia.observability.logging import get_logger

from .repeated_alerts import RepeatedAlerts

_log = get_logger(__name__)

HELD: Final = "damaged_close.position_held"
FREE: Final = "damaged_close.position_free"


class DamagedCloses:
    """Un seul fil, un seul compte. ``damaged`` : ce que la dernière lecture de la base a trouvé d'abîmé."""

    def __init__(
        self, account_ref: str, *, damaged: Callable[[], frozenset[UUID]], monotonic: Callable[[], float]
    ) -> None:
        self._ref, self._damaged = account_ref, damaged
        self._alerts = RepeatedAlerts(monotonic)
        self._known: frozenset[UUID] = frozenset()
        self._held: frozenset[int] | None = None  # ``None`` : rien n'a encore été lu

    def positions_held(self, tickets: frozenset[int]) -> None:
        """Ce qu'une lecture complète vient de dire. La première écrit la fin s'il n'y en a aucune : l'alerte du
        programme précédent ne doit pas durer sans fin."""
        before, self._held = self._held, tickets
        if tickets:
            freed = sorted((before or frozenset[int]()) - tickets)
            if freed:
                _log.info(FREE, account_ref=self._ref, position_tickets=freed)
        elif before is None or before:
            self._alerts.over(HELD)
            _log.info(FREE, account_ref=self._ref, position_tickets=[])
        self._tell_held()

    def remind(self) -> None:
        """À la fin de chaque passage, base ou terminal perdu compris. La première ligne d'une fermeture abîmée est
        celle de l'émetteur."""
        damaged = self._damaged()
        for one in self._known - damaged:
            self._alerts.over(str(one))
        for one in sorted(damaged):
            if self._alerts.due(str(one)) and one in self._known:
                _log.critical("management_command_record_damaged", account_ref=self._ref, command_id=str(one))
        self._known = damaged
        self._tell_held()

    def _tell_held(self) -> None:
        if self._held and self._alerts.due(HELD, self._held):
            _log.critical(HELD, account_ref=self._ref, position_tickets=sorted(self._held))


__all__ = ["FREE", "HELD", "DamagedCloses"]
