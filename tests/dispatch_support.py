"""Outillage des tests de l'envoi des commandes (jalon 1.7.1) : journal des états, courtier et arrêt d'urgence factices
qui partagent la même suite d'événements, avec un arrêt brutal possible à chaque étape. Tout est ``SIMULATED``."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from tests.factories import NOW, command, management
from traderia.core.contracts import KillSwitchState, ManagementCommand, OrderCommand
from traderia.core.contracts.enums import CommandStatus, KillSwitchLevel, ManagementAction, OrderType
from traderia.core.ports import (
    BrokerDisconnectedError,
    BrokerOutcomeUnknownError,
    BrokerTradeResult,
    FixedClock,
    TradeRetcode,
)

Command = OrderCommand | ManagementCommand
StopReading = KillSwitchLevel | None | type[Exception]  # None : état inconnu ; exception : lecture impossible


class CrashError(BaseException):
    """Arrêt brutal du processus : rien ne doit pouvoir l'attraper."""


class ConflictError(Exception):
    """L'état enregistré n'est pas celui que l'appelant croyait."""


class Answer(StrEnum):
    """Ce que fait le courtier, puis ce que la passerelle en apprend."""

    DONE = "exécuté, réponse reçue"
    PARTIAL = "exécuté en partie, réponse reçue"
    REFUSED = "refusé, réponse reçue"
    DISCONNECTED = "liaison absente avant tout appel"
    LOST_EXECUTED = "exécuté, réponse perdue"
    LOST_NOTHING = "rien d'exécuté, réponse perdue"
    TIMEOUT_EXECUTED = "exécuté, code TIMEOUT"
    BUG_EXECUTED = "exécuté, exception imprévue"


EXECUTED = frozenset({Answer.DONE, Answer.PARTIAL, Answer.LOST_EXECUTED, Answer.TIMEOUT_EXECUTED, Answer.BUG_EXECUTED})


def entry() -> OrderCommand:
    return command()


def pending_entry() -> OrderCommand:
    return command(order_type=OrderType.LIMIT, price=Decimal("4540.00"), pending_expires_at=NOW.replace(hour=20))


def closing() -> ManagementCommand:
    return management(action=ManagementAction.CLOSE, new_stop_loss=None)


def partial_closing() -> ManagementCommand:
    return management(action=ManagementAction.PARTIAL_CLOSE, new_stop_loss=None, close_volume_lots=Decimal("0.01"))


def moving_stop() -> ManagementCommand:
    return management()


def cancelling() -> ManagementCommand:
    return management(
        action=ManagementAction.CANCEL_PENDING,
        position_ticket=None,
        order_ticket=777,
        position_side=None,
        position_volume_lots=None,
        current_stop_loss=None,
        new_stop_loss=None,
    )


ENTRIES: tuple[Callable[[], Command], ...] = (entry, pending_entry)
REDUCTIONS: tuple[Callable[[], Command], ...] = (closing, partial_closing, moving_stop, cancelling)


def volume_of(sent: Command) -> Decimal | None:
    """Volume que la commande doit exécuter tout de suite ; ``None`` si elle n'exécute rien elle-même."""
    if isinstance(sent, OrderCommand):
        return sent.volume_lots if sent.order_type is OrderType.MARKET else None
    if sent.action is ManagementAction.CLOSE:
        return sent.position_volume_lots
    return sent.close_volume_lots


class World:
    """Ce qui survit à un arrêt du processus (journal, courtier) et ce que l'envoi lit (arrêt d'urgence, horloge)."""

    def __init__(
        self,
        command: Command,
        answer: Answer = Answer.DONE,
        stops: Sequence[StopReading] = (KillSwitchLevel.NONE,),
        advances: Sequence[int] = (),
        status: CommandStatus | None = CommandStatus.PENDING,
    ) -> None:
        self.command = command
        self.answer = answer
        self.clock = FixedClock(NOW)
        self.states: dict[UUID, CommandStatus] = {} if status is None else {command.command_id: status}
        self.moves: list[tuple[CommandStatus, CommandStatus]] = []
        self.events: list[str] = []  # dans l'ordre : lectures de l'arrêt, changements d'état, envois
        self.reasons: list[str] = []  # motif enregistré avec chaque changement d'état
        self.moved_at: datetime = NOW
        self.refusals: tuple[str, ...] = ()  # signature, compte, serveur, mode (toute commande)
        self.doubts: tuple[str, ...] | type[Exception] = ()  # gardien, issues inconnues (entrées)
        self.unknown_stop_moves: set[int] | type[Exception] = set()  # positions au stop à l'issue inconnue
        self.sends = 0
        self.executed = False
        self.crash_at: int | None = None
        self.on_move: Callable[[CommandStatus], None] = lambda after: None
        self.on_prepare: Callable[[], None] = lambda: None  # vérification lente : le temps passe, un arrêt arrive
        self._steps = 0
        self._stops = list(stops)
        self._advances = list(advances)

    def restart(self, crash_at: int | None = None) -> None:
        self.crash_at, self._steps = crash_at, 0

    def step(self) -> None:
        """Un point où le processus peut mourir et où le temps peut passer."""
        self._steps += 1
        if self._advances:
            self.clock.advance(self._advances.pop(0))
        if self._steps == self.crash_at:
            raise CrashError

    @property
    def current(self) -> CommandStatus | None:
        return self.states.get(self.command.command_id)

    # --- journal des états (``CommandJournal``)

    def status(self, command_id: UUID) -> CommandStatus | None:
        return self.states.get(command_id)

    def move(self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str = "") -> None:
        """Écriture durable, acceptée seulement si l'état enregistré est encore ``before``."""
        self.step()
        if self.states.get(command_id) is not before:
            raise ConflictError
        self.states[command_id] = after
        self.moves.append((before, after))
        self.reasons.append(reason)
        self.moved_at = self.now()
        self.events.append(f"move:{after}")
        self.on_move(after)
        self.step()

    # --- contrôles avant l'envoi

    def verify(self, sent: Command) -> tuple[str, ...]:
        """Signature, compte, serveur et mode ; vide si tout est conforme."""
        assert sent == self.command
        self.step()
        self.events.append("verify")
        return self.refusals

    def entry_doubts(self, account_ref: str) -> tuple[str, ...]:
        """Gardien et issues inconnues ; vide si une entrée est permise."""
        assert account_ref == self.command.account_ref
        self.step()
        self.events.append("doubts")
        if isinstance(self.doubts, tuple):
            return self.doubts
        raise self.doubts("lecture impossible")

    def stop_move_unknown(self, position_ticket: int) -> bool:
        """Un déplacement de stop précédent, sur cette position, est-il encore à l'issue inconnue ?"""
        if isinstance(self.unknown_stop_moves, set):
            return position_ticket in self.unknown_stop_moves
        raise self.unknown_stop_moves("lecture impossible")

    # --- arrêt d'urgence

    def stop_state(self, account_ref: str) -> KillSwitchState | None:
        assert account_ref == self.command.account_ref
        self.step()
        reading = self._stops.pop(0) if len(self._stops) > 1 else self._stops[0]
        self.events.append("stop:doubt" if not isinstance(reading, KillSwitchLevel) else f"stop:{reading}")
        if reading is None:
            return None
        if isinstance(reading, KillSwitchLevel):
            return KillSwitchState(level=reading, since=self.now())
        raise reading("lecture impossible")

    def set_stop(self, reading: StopReading) -> None:
        """Toute lecture suivante rend ``reading``."""
        self._stops = [reading]

    def now(self) -> datetime:
        return self.clock.now()

    # --- courtier

    def prepare(self, sent: Command) -> Callable[[], BrokerTradeResult]:
        """Tout ce qui prend du temps (``order_check``, attente du quota), avant l'écriture de ``SENDING``. Rend l'appel
        au terminal, prêt à partir."""
        assert sent == self.command
        assert self.current is CommandStatus.PENDING
        self.events.append("prepare")
        self.step()
        self.on_prepare()
        return self.send

    def send(self) -> BrokerTradeResult:
        assert self.current is CommandStatus.SENDING, "SENDING doit être enregistré avant l'appel"
        if self.answer is Answer.DISCONNECTED:
            raise BrokerDisconnectedError("session absente")
        self.sends += 1
        self.events.append("send")
        self.step()  # mort pendant l'appel, avant l'exécution
        self.executed = self.executed or self.answer in EXECUTED
        self.step()  # mort pendant l'appel, après l'exécution
        if self.answer in (Answer.LOST_EXECUTED, Answer.LOST_NOTHING):
            raise BrokerOutcomeUnknownError("réponse perdue")
        if self.answer is Answer.BUG_EXECUTED:
            raise OSError("défaut imprévu")
        return self._result()

    def _result(self) -> BrokerTradeResult:
        if self.answer is Answer.REFUSED:
            return BrokerTradeResult(retcode=int(TradeRetcode.REJECT))
        if self.answer is Answer.TIMEOUT_EXECUTED:
            return BrokerTradeResult(retcode=int(TradeRetcode.TIMEOUT))
        volume = volume_of(self.command)
        if volume is None:  # ordre en attente posé, stop déplacé, ordre annulé : aucune exécution
            return BrokerTradeResult(retcode=int(TradeRetcode.DONE), order_ticket=1)
        partial = self.answer is Answer.PARTIAL
        return BrokerTradeResult(
            retcode=int(TradeRetcode.DONE_PARTIAL if partial else TradeRetcode.DONE),
            order_ticket=1,
            deal_ticket=2,
            volume=volume / 2 if partial else volume,
            price=Decimal("4550.00"),
        )
