"""Un processus de la passerelle dans les bancs : son journal, son répartiteur réel et un courtier factice par commande.

Le journal, les lectures du courtier, le carnet des sorties et le contrôle d'entrée notent chacun leur passage dans
``events``, dans l'ordre. Tout est ``SIMULATED`` ; rien ici ne prouve PostgreSQL ni un terminal.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from uuid import UUID

from tests.dispatch_support import Answer, Command, World
from tests.factories import NOW
from tests.modification_support import no_previous_modification
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import BrokerTradeResult, FixedClock
from traderia.mt5.dispatch import Call, Dispatcher
from traderia.mt5.gateway import AccountGateway, AccountJournal

A = "xm-demo-a"
S = CommandStatus


class RefusedError(Exception):
    """Refus certain du journal : rien n'est écrit."""


class LostError(Exception):
    """Écriture sans réponse : personne ne sait si elle a tenu. Le message ne doit paraître dans aucun journal."""

    def __init__(self) -> None:
        super().__init__("adresse-de-la-base")


class MemoryJournal:
    """Journal d'un compte, en mémoire. ``plan`` programme une panne : opération, erreur, écriture tenue ou non."""

    def __init__(self, *commands: Command) -> None:
        self.commands = {command.command_id: command for command in commands}
        self.states = {command.command_id: S.PENDING for command in commands}
        self.damaged: set[UUID] = set()
        self.plan: dict[str, tuple[BaseException, bool]] = {}
        self.events: list[str] = []

    def _step(self, name: str) -> tuple[BaseException, bool] | None:
        self.events.append(name)
        return self.plan.pop(name, None)

    def status(self, command_id: UUID) -> CommandStatus | None:
        failure = self._step("status")
        if failure is not None:
            raise failure[0]
        return self.states.get(command_id)

    def move(self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str) -> None:
        failure = self._step(f"move:{after}")
        if failure is None or failure[1]:
            assert self.states[command_id] is before
            self.states[command_id] = after
        if failure is not None:
            raise failure[0]

    def unsettled(self, account_ref: str) -> Mapping[UUID, CommandStatus | None]:
        assert account_ref == A
        failure = self._step("unsettled")
        if failure is not None:
            raise failure[0]
        return {
            command_id: None if command_id in self.damaged else state
            for command_id, state in self.states.items()
            if command_id in self.damaged or state in (S.SENDING, S.UNKNOWN)
        }

    def expire_overdue(self, account_ref: str, now: datetime) -> tuple[UUID, ...]:
        assert account_ref == A
        failure = self._step("expire")
        if failure is not None:
            raise failure[0]
        due = [
            command_id
            for command_id, command in self.commands.items()
            if self.states[command_id] is S.PENDING and command.expires_at <= now
        ]
        self.states.update(dict.fromkeys(due, S.EXPIRED))
        return tuple(due)


class Desk:
    """Une vie du processus. Le journal et les courtiers (``worlds``) lui survivent ; la passerelle est neuve."""

    def __init__(
        self,
        the_journal: AccountJournal,
        states: dict[UUID, CommandStatus],
        commands: Sequence[Command],
        *,
        events: list[str] | None = None,
        clock: FixedClock | None = None,
        worlds: Mapping[UUID, World] | None = None,
        account: str = A,
        nothing_written: Callable[[Exception], bool] = lambda error: isinstance(error, RefusedError),
    ) -> None:
        self.account = account
        self.events: list[str] = [] if events is None else events
        self.clock = clock or FixedClock(NOW)
        self.worlds = dict(worlds) if worlds else {command.command_id: World(command) for command in commands}
        for world in self.worlds.values():
            world.states, world.clock = states, self.clock
        self.book: bool | type[Exception] = True  # carnet des sorties ouvert, ou lecture impossible
        self.gate: tuple[str, ...] = ()  # doutes du contrôle d'entrée
        self.unreadable: type[Exception] | None = None  # positions et ordres illisibles
        self.on_reread: Callable[[], None] = lambda: None  # ce qui arrive pendant cette lecture
        self.gateway = AccountGateway(
            the_journal,
            account_ref=account,
            reread=self._reread,
            book_open=self._book_open,
            entry_gate=self._entry_gate,
            nothing_written=nothing_written,
            clock=self.clock,
        )
        self.dispatcher = Dispatcher(
            journal=self.gateway,
            verify=lambda command: (),
            prepare=self._prepare,
            entry_doubts=self.gateway.entry_doubts,
            stop_move_unknown=lambda ticket: False,
            stop_state=lambda account_ref: next(iter(self.worlds.values())).stop_state(account_ref),
            clock=self.clock,
            modifications=no_previous_modification(),
        )

    def _reread(self) -> None:
        self.events.append("reread")
        self.on_reread()
        if self.unreadable is not None:
            raise self.unreadable("adresse-du-terminal")

    def _book_open(self, account_ref: str) -> bool:
        assert account_ref == self.account
        self.events.append("book")
        if isinstance(self.book, bool):
            return self.book
        raise self.book("lecture impossible")

    def _entry_gate(self, account_ref: str) -> tuple[str, ...]:
        self.events.append("gate")
        return self.gate

    def _prepare(self, command: Command) -> Call:
        call = self.worlds[command.command_id].prepare(command)

        def traced() -> BrokerTradeResult:
            self.events.append("send")
            return call()

        return traced

    def answer(self, command: Command, answer: Answer) -> None:
        self.worlds[command.command_id].answer = answer

    def sends(self, command: Command) -> int:
        return self.worlds[command.command_id].sends


def desk(*commands: Command, rebuilt: bool = True) -> tuple[Desk, MemoryJournal]:
    """Un processus sur un journal en mémoire ; ``rebuilt`` : passerelle déjà reconstruite, événements remis à zéro."""
    memory = MemoryJournal(*commands)
    the_desk = Desk(memory, memory.states, commands, events=memory.events)
    if rebuilt:
        assert the_desk.gateway.rebuild()
        memory.events.clear()
    return the_desk, memory
