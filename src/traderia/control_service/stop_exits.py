"""Fermer une position du programme restée sans stop, et dire les autres (ADR 0058, § 8).

``control.unprotected`` dit lesquelles ; ce module les inscrit au carnet, sous le motif ``MISSING_STOP``. Il n'émet et
n'envoie rien. La règle du doute garde la priorité : si une fermeture de cette position est peut-être déjà partie,
l'émetteur refuse d'en signer une seconde. ``entry_unsettled`` : celles qui se ferment alors que l'issue de leur entrée
reste inconnue. Rien ne se renvoie, et les entrées restent fermées.

Chaque défaut se dit aussitôt, puis toutes les cinq minutes. ``stop_exits.cleared`` en dit la fin.

**Depuis quand.** ``stop_exits.missing`` porte aussi le nombre d'entrées sans issue qui ont pu ouvrir ces positions, et
l'heure où la plus ancienne a été signée. Elle vient de la base : un service qui redémarre sans cesse ne présente donc
pas chaque fois un incident neuf. Aucune fermeture n'en dépend.

**Entrées illisibles** (``unjudged``) : aucune position n'est dite expliquée, donc aucune ne se ferme par cette règle.
La lecture compte quand même pour l'une des deux : à la première où les entrées se relisent, la fermeture est due.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from typing import Final

from traderia.control.position_identity import PositionNumbers
from traderia.control.unprotected import StopFault, StopReading, StopWatch
from traderia.control_service.exit_notes import note
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.repeated_alerts import RepeatedAlerts
from traderia.core.contracts.enums import ManagementReason
from traderia.observability.logging import get_logger

_log = get_logger(__name__)
_UNJUDGED: Final = "stop_exits.unjudged"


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
        self._alerts.over(_UNJUDGED)
        self._faulty = bool(found.faults)
        self._tell(found.faults, reading)
        closing = (one.ticket for one in (*found.due, *found.overdue))
        noted = note(self._recovery, self._ref, closing, ManagementReason.MISSING_STOP)
        if noted.written:
            unsettled = sorted({one.ticket for one in found.overdue} & set(noted.written))
            _log.critical(
                "stop_exits.closing",
                account_ref=self._ref,
                position_tickets=list(noted.written),
                entry_unsettled=unsettled,
            )
        return not noted.missed

    def unjudged(self, reading: StopReading) -> bool:
        """``reading`` sans aucune entrée connue. ``False`` : une position du programme est sans stop, et rien ne dit si
        elle est à fermer."""
        found = self._watch.look(reading)
        self._faulty = True
        bare = sorted(one.ticket for one, fault in found.faults.items() if fault is StopFault.UNEXPLAINED)
        if not bare:
            self._alerts.over(_UNJUDGED)
        elif self._alerts.due(_UNJUDGED, bare):
            _log.critical(_UNJUDGED, account_ref=self._ref, position_tickets=bare)
        return not bare

    def _tell(self, faults: Mapping[PositionNumbers, StopFault], reading: StopReading) -> None:
        for fault in StopFault:
            event = f"stop_exits.{fault.value.lower()}"
            tickets = sorted(one.ticket for one, found in faults.items() if found is fault)
            if not tickets:
                self._alerts.over(event)
            elif self._alerts.due(event, tickets):
                since = _unsettled_since(reading, tickets) if fault is StopFault.MISSING else {}
                _log.critical(event, account_ref=self._ref, position_tickets=tickets, **since)
        still = {one.identifier for one in faults}
        cleared = sorted(one.ticket for one in self._told if one.identifier not in still)
        if cleared:
            _log.warning("stop_exits.cleared", account_ref=self._ref, position_tickets=cleared)
        self._told = frozenset(faults)


def _unsettled_since(reading: StopReading, tickets: Collection[int]) -> dict[str, int | str | None]:
    """Une heure illisible parmi elles : ``None``, jamais celle d'une autre."""
    bare = [one for one in reading.positions if one.ticket in tickets]
    found = [
        entry.signed_at
        for entry in reading.entries.records
        if entry.unsettled
        and any(
            one.identifier in entry.numbers if entry.numbers else (one.symbol, one.side) == (entry.symbol, entry.side)
            for one in bare
        )
    ]
    known = [at for at in found if at is not None]
    oldest = min(known).isoformat() if known and len(known) == len(found) else None
    return {"entries_unsettled": len(found), "oldest_signed_at": oldest}


__all__ = ["StopExits"]
