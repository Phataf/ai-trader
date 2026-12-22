"""Sorties d'une session **simulée** : celles du mandat, puis toutes, une fois l'arrêt demandé.

L'arrêt demandé inscrit au carnet chaque position ouverte par le programme, sous le motif ``HOLDING_RULE``. Rien n'est
émis ni envoyé ici : chaque fermeture suit ensuite le chemin de toutes les autres. La décision se refait à chaque
passage, car une entrée partie juste avant la demande peut s'exécuter juste après.

- Une position d'un autre programme n'est jamais fermée ; ``MandateExits`` la signale à chaque passage.
- Un mandat illisible ne retient pas ces fermetures : elles ne le lisent pas.
- ``ExitRecovery.exit_decided`` ne lève jamais ; le carnet est donc relu après elle, comme dans ``MandateExits``.
"""

from __future__ import annotations

from collections.abc import Iterable

from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.mandate_exits import MandateExits
from traderia.core.contracts.account import PositionState
from traderia.core.contracts.enums import ManagementReason
from traderia.observability.logging import get_logger

_log = get_logger(__name__)
_RULE = ManagementReason.HOLDING_RULE


class SessionExits:
    def __init__(self, recovery: ExitRecovery, mandate: MandateExits, *, account_ref: str, magic: int) -> None:
        self._recovery = recovery
        self._mandate = mandate
        self._ref = account_ref
        self._magic = magic
        self._closing = False

    def close_everything(self) -> None:
        """Définitif : une session dont l'arrêt est demandé ne reprend pas."""
        self._closing = True

    def decide(self, positions: Iterable[PositionState], *, server_offset_seconds: int | None) -> bool:
        """``positions`` : la lecture complète de ce passage. ``False`` : quelque chose n'a pas pu être décidé."""
        read = tuple(positions)
        done = self._mandate.decide(read, server_offset_seconds=server_offset_seconds)
        return self._close(read) and done if self._closing else done

    def _close(self, read: tuple[PositionState, ...]) -> bool:
        ours = [position.position_ticket for position in read if position.magic == self._magic]
        new = [ticket for ticket in ours if not self._noted(ticket)]
        for ticket in new:
            self._recovery.exit_decided(self._ref, ticket, _RULE)
        written = [ticket for ticket in new if self._noted(ticket)]
        if written:
            _log.warning("session_exits.closing", account_ref=self._ref, position_tickets=written)
        return len(written) == len(new)

    def _noted(self, ticket: int) -> bool:
        book = self._recovery.book
        if book is None or book.due_since(self._ref, ticket) is None:
            return False
        return _RULE in book.reasons(self._ref, ticket)


__all__ = ["SessionExits"]
