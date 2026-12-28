"""Un déplacement de stop se retrouve par tous les numéros de sa position (ADR 0048, amendement 2, partie A, point 6).

Le courtier change le ticket entre deux déplacements. Sans cette règle, le premier, à l'issue inconnue, ne retient plus
le second : en retard, il pourrait encore élargir le stop.

Journal factice, courtier inventé, aucune base.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from dataclasses import replace
from uuid import UUID

import pytest

from tests.dispatch_support import cancelling, closing, entry, partial_closing
from tests.factories import NOW
from tests.unit.test_mt5_modification_interval import Ledger, entry_doubts_never_read, move, signed
from tests.unit.test_mt5_settlement import position
from traderia.core.contracts import KillSwitchState, ManagementCommand
from traderia.core.contracts.enums import CommandStatus, KillSwitchLevel
from traderia.core.ports import BrokerPosition
from traderia.mt5.dispatch import Command, Dispatcher
from traderia.mt5.modifications import Modifications
from traderia.mt5.position_numbers import KnownPosition, PositionNumbersReader, PositionReader
from traderia.mt5.settlement import settle_stop_move

pytestmark = pytest.mark.unit

S = CommandStatus
IDENTIFIER, BEFORE, NOW_CALLED = 555, 700, 800  # l'ordre d'ouverture, un ticket intermédiaire, le ticket actuel


def renumbered(ticket: int = NOW_CALLED, identifier: int = IDENTIFIER, stop: str = "4540.00") -> BrokerPosition:
    return replace(position(stop), ticket=ticket, identifier=identifier)


class Terminal:
    """Positions du courtier et paires de la base ; compte les lectures."""

    def __init__(self, *positions: BrokerPosition, pairs: Iterable[tuple[int, int]] = ()) -> None:
        self.held = positions
        self.pairs = frozenset(pairs)
        self.reads: list[str] = []

    def positions(self) -> tuple[BrokerPosition, ...]:
        self.reads.append("courtier")
        return self.held

    def recorded(self, account_ref: str, numbers: frozenset[int]) -> frozenset[tuple[int, int]]:
        """Comme la requête : toute paire de la même position, même si seul un autre ticket est donné."""
        self.reads.append("base")
        found = {i for t, i in self.pairs if {t, i} & numbers}
        return frozenset(pair for pair in self.pairs if pair[1] in found)

    @property
    def reader(self) -> PositionNumbersReader:
        return PositionNumbersReader(self.positions, self.recorded)


def gateway(
    ledger: Ledger,
    reader: PositionReader,
    *,
    unknown: Callable[[int], bool] = lambda number: False,
    modifications: Modifications | None = None,
) -> Dispatcher:
    return Dispatcher(
        journal=ledger,
        verify=lambda command: (),
        prepare=ledger.prepare,
        entry_doubts=entry_doubts_never_read,
        stop_move_unknown=unknown,
        stop_state=lambda account_ref: KillSwitchState(level=KillSwitchLevel.NONE, since=NOW),
        clock=ledger.clock,
        modifications=modifications or signed(ledger),
        position=reader,
    )


@pytest.mark.parametrize("first", [IDENTIFIER, BEFORE], ids=["identifiant", "ticket-intermediaire"])
def test_a_stop_move_without_outcome_holds_the_next_one_under_the_new_ticket(first: int) -> None:
    ledger = Ledger()
    pairs = {(BEFORE, IDENTIFIER), (NOW_CALLED, IDENTIFIER)}
    terminal = Terminal(renumbered(), pairs=pairs)
    second = move(ledger, position_ticket=NOW_CALLED)
    assert gateway(ledger, terminal.reader, unknown=lambda number: number == first).dispatch(second) is S.CANCELLED
    assert "issue inconnue" in ledger.reasons[second.command_id]
    assert ledger.sends == 0


@pytest.mark.parametrize("first", [IDENTIFIER, BEFORE], ids=["identifiant", "ticket-intermediaire"])
def test_the_interval_counts_for_the_whole_position(first: int) -> None:
    ledger = Ledger()
    terminal = Terminal(renumbered(), pairs={(BEFORE, IDENTIFIER), (NOW_CALLED, IDENTIFIER)})
    earlier = move(ledger, position_ticket=first)
    ledger.sendings.append((earlier.command_id, ledger.clock.now()))
    ledger.clock.advance(9)
    early = move(ledger, position_ticket=NOW_CALLED)
    assert gateway(ledger, terminal.reader).dispatch(early) is S.CANCELLED
    assert "il y a moins de 10 s" in ledger.reasons[early.command_id]
    ledger.clock.advance(1)
    assert gateway(ledger, terminal.reader).dispatch(move(ledger, position_ticket=NOW_CALLED)) is S.SENT


def test_the_lock_is_the_one_of_the_whole_position() -> None:
    """Pris sous l'identifiant, il fait attendre un déplacement signé sous le nouveau ticket, avant ``SENDING``."""
    ledger = Ledger()
    terminal = Terminal(renumbered(), pairs={(NOW_CALLED, IDENTIFIER)})
    modifications = signed(ledger)
    command = move(ledger, position_ticket=NOW_CALLED)
    dispatcher = gateway(ledger, terminal.reader, modifications=modifications)
    runner = threading.Thread(target=dispatcher.dispatch, args=(command,))
    with modifications.lock(command.account_ref, IDENTIFIER):
        runner.start()
        runner.join(timeout=0.5)
        assert runner.is_alive() and not ledger.sendings
    runner.join(timeout=10)
    assert ledger.states[command.command_id] is S.SENT


def test_of_two_moves_at_once_under_two_tickets_one_leaves() -> None:
    """Les deux commandes passent la première vérification, puis se retrouvent devant ``SENDING``."""
    ledger = Ledger()
    terminal = Terminal(renumbered(), pairs={(NOW_CALLED, IDENTIFIER)})
    both = threading.Barrier(2, timeout=5)
    ledger.on_prepare = lambda: (both.wait(), None)[1]
    modifications = signed(ledger)
    commands = [move(ledger, position_ticket=ticket) for ticket in (IDENTIFIER, NOW_CALLED)]
    done: dict[UUID, CommandStatus] = {}

    def run(command: ManagementCommand) -> None:
        done[command.command_id] = gateway(ledger, terminal.reader, modifications=modifications).dispatch(command)

    threads = [threading.Thread(target=run, args=(command,)) for command in commands]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert sorted(done.values()) == sorted([S.SENT, S.CANCELLED])
    assert ledger.sends == 1


def test_a_changed_ticket_the_base_does_not_know_refuses_the_move() -> None:
    """Parti sans sa trace, il ne se retrouverait plus après un second changement."""
    ledger = Ledger()
    command = move(ledger, position_ticket=NOW_CALLED)
    terminal = Terminal(renumbered(), pairs={(BEFORE, IDENTIFIER)})
    assert gateway(ledger, terminal.reader).dispatch(command) is S.CANCELLED
    assert "absent de la base" in ledger.reasons[command.command_id]
    assert ledger.sends == 0


def test_a_ticket_that_never_changed_needs_nothing_in_the_base() -> None:
    ledger = Ledger()
    command = move(ledger, position_ticket=IDENTIFIER)
    terminal = Terminal(position("4540.00"))
    assert gateway(ledger, terminal.reader).dispatch(command) is S.SENT
    assert terminal.reads == ["courtier", "base"]  # une seule lecture pour toute l'expédition


@pytest.mark.parametrize("broken", ["courtier", "base", "deux-positions"])
def test_a_reading_that_fails_refuses_the_move(broken: str) -> None:
    ledger = Ledger()
    terminal = Terminal(renumbered(), pairs={(NOW_CALLED, IDENTIFIER)})
    if broken == "deux-positions":
        terminal.held = (renumbered(), position("4540.00", ticket=NOW_CALLED))

    def no_positions() -> tuple[BrokerPosition, ...]:
        raise OSError("lecture impossible")

    def no_pairs(account_ref: str, numbers: frozenset[int]) -> frozenset[tuple[int, int]]:
        raise OSError("lecture impossible")

    reader = PositionNumbersReader(
        no_positions if broken == "courtier" else terminal.positions,
        no_pairs if broken == "base" else terminal.recorded,
    )
    command = move(ledger, position_ticket=NOW_CALLED)
    assert gateway(ledger, reader).dispatch(command) is S.CANCELLED
    assert "contrôle illisible" in ledger.reasons[command.command_id]
    assert ledger.sends == 0


@pytest.mark.parametrize("make", [closing, partial_closing, cancelling, entry])
def test_no_other_command_reads_the_numbers(make: Callable[[], Command]) -> None:
    ledger = Ledger()

    def never(account_ref: str, position_ticket: int) -> KnownPosition:
        pytest.fail(f"numéros lus pour une autre commande ({account_ref}, {position_ticket})")

    dispatcher = Dispatcher(
        journal=ledger,
        verify=lambda command: (),
        prepare=ledger.prepare,
        entry_doubts=lambda account_ref: (),
        stop_move_unknown=lambda number: True,
        stop_state=lambda account_ref: KillSwitchState(level=KillSwitchLevel.NONE, since=NOW),
        clock=ledger.clock,
        modifications=signed(ledger),
        position=never,
    )
    dispatcher.dispatch(ledger.add(make()))
    assert ledger.sends == 1  # partie sans rien lire


@pytest.mark.parametrize("pairs", [set(), {(NOW_CALLED, IDENTIFIER)}], ids=["absent-de-la-base", "connu-de-la-base"])
def test_a_position_missing_from_the_reading_refuses_the_move(pairs: set[tuple[int, int]]) -> None:
    """La préparation lit plus tard : elle peut voir la position qu'une première liste, encore vide, ne montrait pas.
    Le déplacement partirait sous un ticket changé, sans que personne ait cherché sous l'ancien."""
    ledger = Ledger()
    terminal = Terminal(pairs=pairs)
    ledger.on_prepare = lambda: setattr(terminal, "held", (renumbered(),))
    command = move(ledger, position_ticket=NOW_CALLED)
    unknown = {IDENTIFIER}
    assert gateway(ledger, terminal.reader, unknown=unknown.__contains__).dispatch(command) is S.CANCELLED
    assert ledger.reasons[command.command_id] == "position non lue"
    assert ledger.sends == 0


# --- relire l'issue d'un déplacement


def test_the_outcome_is_read_on_the_position_under_its_new_ticket() -> None:
    command = move(Ledger(), position_ticket=IDENTIFIER)
    others = (position("4000.00", ticket=9),)
    assert settle_stop_move(command, (*others, renumbered())).status is S.SENT
    assert not settle_stop_move(command, (*others, renumbered(stop="4541.00"))).closes


def test_a_move_signed_under_a_changed_ticket_needs_the_other_numbers() -> None:
    command = move(Ledger(), position_ticket=BEFORE)
    assert not settle_stop_move(command, (renumbered(),)).closes  # dans le doute, bloque
    assert settle_stop_move(command, (renumbered(),), frozenset({IDENTIFIER}), identifier=IDENTIFIER).status is S.SENT


def test_two_positions_for_one_move_prove_nothing() -> None:
    command = move(Ledger(), position_ticket=IDENTIFIER)
    settlement = settle_stop_move(command, (position("4540.00"), renumbered()))
    assert settlement.status is S.UNKNOWN and not settlement.closes
