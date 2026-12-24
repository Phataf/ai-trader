"""Fermer une position du programme restée sans stop, et dire les autres (ADR 0058, § 8).

``control.unprotected`` dit lesquelles ; ce module les inscrit au carnet, sous le motif ``MISSING_STOP``. Il n'émet et
n'envoie rien. La règle du doute garde la priorité : si une fermeture de cette position est peut-être déjà partie,
l'émetteur refuse d'en signer une seconde.

Chaque défaut se dit aussitôt, puis toutes les cinq minutes. ``stop_exits.cleared`` en dit la fin.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from traderia.control.position_identity import PositionNumbers
from traderia.control.unprotected import StopFault, StopReading, StopWatch
from traderia.control_service.exit_notes import note
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.repeated_alerts import RepeatedAlerts
from traderia.core.contracts.enums import ManagementReason
from traderia.observability.logging import get_logger

_log = get_logger(__name__)


class StopExits:
    def __init__(self, recovery: ExitRecovery, *, account_ref: str, magic: int, monotonic: Callable[[], float]) -> None:
        self._recovery = recovery
        self._ref = account_ref
        self._watch = StopWatch(magic=magic)
        self._alerts = RepeatedAlerts(monotonic)
        self._told: frozenset[PositionNumbers] = frozenset()
        self._faulty = True  # rien n'a encore été lu

    @property
    def faulty(self) -> bool:
        """Une position au moins n'a pas le stop confirmé, ou rien n'a été lu : aucune entrée."""
        return self._faulty

    def decide(self, reading: StopReading) -> bool:
        """``False`` : une fermeture due n'a pas pu s'inscrire."""
        found = self._watch.look(reading)
        self._faulty = bool(found.faults)
        self._tell(found.faults)
        noted = note(self._recovery, self._ref, (one.ticket for one in found.due), ManagementReason.MISSING_STOP)
        if noted.written:
            _log.critical("stop_exits.closing", account_ref=self._ref, position_tickets=list(noted.written))
        return not noted.missed

    def _tell(self, faults: Mapping[PositionNumbers, StopFault]) -> None:
        for fault in StopFault:
            event = f"stop_exits.{fault.value.lower()}"
            tickets = sorted(one.ticket for one, found in faults.items() if found is fault)
            if not tickets:
                self._alerts.over(event)
            elif self._alerts.due(event, tickets):
                _log.critical(event, account_ref=self._ref, position_tickets=tickets)
        still = {one.identifier for one in faults}
        cleared = sorted(one.ticket for one in self._told if one.identifier not in still)
        if cleared:
            _log.warning("stop_exits.cleared", account_ref=self._ref, position_tickets=cleared)
        self._told = frozenset(faults)


__all__ = ["StopExits"]
