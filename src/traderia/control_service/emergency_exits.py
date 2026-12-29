"""Sous l'arrêt d'urgence « tout fermer » : chaque position à fermer par son numéro (ADR 0052 et ADR 0058, § 8).

Seconde voie du gardien, jamais à sa place. Le motif ``KILL_SWITCH`` s'inscrit au carnet pour **toutes** les positions
du compte, même celles d'un autre programme ou ouvertes à la main : « tout fermer, tout bloquer ». Partout ailleurs,
le programme n'y touche pas.

- **Fermeture par numéro prouvée** (``H-XM-CLOSE-BY-TICKET``). Sans cette preuve chez ce courtier, rien ne s'inscrit :
  le gardien ferme, et l'alerte le dit.
- **Compte en couverture seulement**, pour la même raison : une vente pourrait ouvrir une position inverse.
- **La copie d'abord.** Une fermeture ``KILL_SWITCH`` cite l'arrêt copié en base (``command_id``). Sans copie relue
  identique, aucune ne se signe ; elle reste due, donc comptée et alertée. Une position qui a aussi un autre motif au
  carnet part sous celui-là, sans attendre (``runtime.exit_sending``).
- **Sous cet arrêt seulement.** L'arrêt en vigueur se relit juste avant chaque fermeture, et la copie doit être la
  sienne. Levé, ou remplacé par un autre pas encore copié, il ne se cite plus : aucune fermeture ``KILL_SWITCH`` ne
  part. Elle reste due et alertée, et les entrées restent fermées jusqu'à ce que la position disparaisse. Un
  redémarrage n'y change rien.
- **Arrêt illisible** : ``False``. Une fermeture peut manquer, et le gardien doit pouvoir prendre le relais.

Les ordres en attente s'annulent sous le même arrêt (``EmergencyCancels``), sans attendre la preuve du premier point :
une annulation n'ouvre aucune position. Lesquels, et leur suite : ``resting_orders``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Final, Protocol
from uuid import UUID

from traderia.control.position_identity import PositionNumbers
from traderia.control_service.exit_notes import note
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.repeated_alerts import RepeatedAlerts
from traderia.core.contracts import KillSwitchCommand, KillSwitchState
from traderia.core.contracts.enums import KillSwitchLevel, ManagementReason
from traderia.observability.logging import get_logger

_log = get_logger(__name__)

_UNREAD: Final = "emergency_exits.stop_unread"
_UNPROVEN: Final = "emergency_exits.close_by_ticket_unproven"
_NETTING: Final = "emergency_exits.not_hedging"
_NOT_COPIED: Final = "emergency_exits.stop_not_copied"
_ALERTS: Final = (_UNREAD, _UNPROVEN, _NETTING, _NOT_COPIED)


class StopReader(Protocol):
    def state(self, account_ref: str) -> KillSwitchState | None:
        """``None`` : aucun arrêt connu, et la lecture est incomplète (``control.kill_switch.KillSwitch``)."""
        ...


class EmergencyExits:
    """``copied`` : l'arrêt « tout fermer » de ce compte dont la copie relue en base est identique, ou ``None`` ; il
    écrit la copie s'il le faut, et ne lève pas (``KillSwitchCopy``). ``close_by_ticket_proven`` :
    ``H-XM-CLOSE-BY-TICKET`` est prouvée pour ce courtier ; sans valeur par défaut, chaque composition doit le dire."""

    def __init__(
        self,
        recovery: ExitRecovery,
        *,
        account_ref: str,
        stops: StopReader,
        copied: Callable[[str], KillSwitchCommand | None],
        close_by_ticket_proven: bool,
        monotonic: Callable[[], float],
    ) -> None:
        self._recovery = recovery
        self._ref = account_ref
        self._stops = stops
        self._copied = copied
        self._proven = close_by_ticket_proven
        self._alerts = RepeatedAlerts(monotonic)
        self._copy: KillSwitchCommand | None = None  # le dernier arrêt lu en base

    def citable(self) -> UUID | None:
        """L'arrêt à citer à cet instant ; ``None`` : aucune fermeture ``KILL_SWITCH`` ne se signe."""
        return _cited(self._stops.state(self._ref), self._copy)

    def decide(self, read: Iterable[PositionNumbers], *, hedging: bool) -> bool:
        """``read`` : la lecture complète de ce passage. ``False`` : quelque chose n'a pas pu être décidé."""
        state = self._stops.state(self._ref)
        if state is None:
            self._tell(_UNREAD)
            return False
        if not _closing(state):
            self._copy = None
            self._tell(None)
            return True
        if not self._proven or not hedging:
            self._tell(_NETTING if self._proven else _UNPROVEN)
            return True
        self._copy = self._copied(self._ref) or self._copy
        tickets = sorted(numbers.ticket for numbers in read)
        noted = note(self._recovery, self._ref, tickets, ManagementReason.KILL_SWITCH)
        if noted.written:
            _log.critical("emergency_exits.closing", account_ref=self._ref, position_tickets=list(noted.written))
        self._tell(_NOT_COPIED if tickets and self.citable() is None else None)
        return not noted.missed

    def _tell(self, event: str | None) -> None:
        """Un seul défaut à la fois ; ``None`` : aucun."""
        ended = [one for one in _ALERTS if one != event and self._alerts.over(one)]
        if ended:
            _log.warning("emergency_exits.cleared", account_ref=self._ref, ended=ended)
        if event is not None and self._alerts.due(event):
            _log.critical(event, account_ref=self._ref)


class EmergencyCancels:
    """Les ordres d'ouverture en attente, sous le même arrêt : tous s'annulent, même ceux d'un autre programme. Restent
    exigés un compte en couverture (ADR 0052) et la copie de l'arrêt en base. ``hedging`` : ``ExitParts.hedging``."""

    def __init__(
        self,
        *,
        account_ref: str,
        stops: StopReader,
        copied: Callable[[str], KillSwitchCommand | None],
        hedging: Callable[[], bool],
    ) -> None:
        self._ref = account_ref
        self._stops = stops
        self._copied = copied
        self._hedging = hedging
        self._copy: KillSwitchCommand | None = None
        self._acting = False

    def acting(self) -> bool:
        """Une fois par passage. Arrêt illisible : la réponse d'avant, car ``citable`` refuse alors toute signature, et
        ``EmergencyExits`` le dit."""
        state = self._stops.state(self._ref)
        if state is not None:
            self._acting = _closing(state) and self._hedging()
            self._copy = (self._copied(self._ref) or self._copy) if self._acting else None
        return self._acting

    def citable(self) -> UUID | None:
        """L'arrêt à citer à cet instant ; ``None`` : aucune annulation ``KILL_SWITCH`` ne se signe."""
        return _cited(self._stops.state(self._ref), self._copy)


def _closing(state: KillSwitchState) -> bool:
    return state.level is KillSwitchLevel.CLOSE_ALL_AND_LOCK


def _cited(state: KillSwitchState | None, copy: KillSwitchCommand | None) -> UUID | None:
    if copy is None or state is None or not _closing(state) or state.since != copy.issued_at:
        return None  # ``since`` : l'instant de l'arrêt en vigueur, donc le même arrêt
    return copy.command_id


__all__ = ["EmergencyCancels", "EmergencyExits", "StopReader"]
