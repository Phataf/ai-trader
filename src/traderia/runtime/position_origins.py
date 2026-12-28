"""L'origine d'une position, pour les sorties (ADR 0048, amendement 2, partie A, points 3 et 7).

Une première fermeture est sans issue et sa position n'est plus lue. Une autre est ouverte, inconnue du carnet : est-ce
la même, rouverte sous d'autres numéros ? Si elle vient, preuve à l'appui, d'une **autre** entrée signée, elle ne doit
rien attendre. ``ExitRecovery`` ne le demande que dans ce doute ; le reste du temps, rien n'est lu ici.

Une lecture en échec ne prouve rien : le doute reste, un avertissement le dit, et le passage suivant relit.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Protocol

from sqlalchemy.exc import SQLAlchemyError

from traderia.control.position_identity import PositionNumbers, numbers_of
from traderia.control.position_origin import SeenPosition, SignedEntry, Sought
from traderia.core.ports import BrokerDeal, BrokerOrder, BrokerPosition
from traderia.mt5.position_origin import seen_positions
from traderia.observability.logging import get_logger
from traderia.storage.db.records import RecordIntegrityError

from .broker import _READ_ERRORS

_log = get_logger(__name__)

UNREAD: tuple[type[Exception], ...] = (*_READ_ERRORS, SQLAlchemyError, RecordIntegrityError)


class OriginBroker(Protocol):
    def positions(self) -> tuple[BrokerPosition, ...]: ...

    def history_orders(self, start: int, end: int) -> tuple[BrokerOrder, ...]: ...

    def history_deals(self, start: int, end: int) -> tuple[BrokerDeal, ...]: ...


class BrokerOrigins:
    """``entries`` : toutes les entrées signées d'un compte, avec les numéros d'ordre que le courtier a rendus."""

    def __init__(self, broker: OriginBroker, entries: Callable[[str], Sequence[SignedEntry]]) -> None:
        self._broker = broker
        self._entries = entries

    def others(
        self, account_ref: str, sought: Sequence[frozenset[int]], read: frozenset[PositionNumbers]
    ) -> tuple[frozenset[PositionNumbers], ...]:
        try:
            entries = tuple(self._entries(account_ref))
            positions = [position for position in self._broker.positions() if numbers_of(position) in read]
            seen = seen_positions(self._broker, positions, entries)
        except UNREAD as error:
            _log.warning("runtime.position_origin_unread", account_ref=account_ref, error_type=type(error).__name__)
            return tuple(frozenset() for _ in sought)
        return tuple(self._others(Sought(positions=(known,), entries=entries), seen) for known in sought)

    @staticmethod
    def _others(sought: Sought, seen: Sequence[SeenPosition]) -> frozenset[PositionNumbers]:
        return frozenset(one.numbers for one in seen if sought.absent_from([one]))


__all__ = ["UNREAD", "BrokerOrigins", "OriginBroker"]
