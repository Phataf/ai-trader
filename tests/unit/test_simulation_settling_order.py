"""Ordre du règlement des issues inconnues : les sorties d'abord, et aucune commande n'en cache une autre."""

from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import timedelta
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.dispatch_support import closing, entry, partial_closing
from tests.factories import NOW
from tests.fake_broker_support import make_broker
from tests.mt5_support import AuditTrail
from tests.simulation_support import scope
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import FixedClock
from traderia.mt5 import simulation_settling
from traderia.mt5.dispatch import Command, settled_status
from traderia.mt5.gateway import GatewayClosedError
from traderia.mt5.reconcile import OutstandingBook, ReconcileQuery, ReconcileResult, ReconcileStatus
from traderia.mt5.simulation_settling import UnknownOutcomes
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

UNKNOWN, FILLED = CommandStatus.UNKNOWN, CommandStatus.FILLED


class Waiting:
    """Des commandes sans issue, de la plus ancienne à la plus récente. ``refused`` : leur issue ne s'écrit jamais.
    ``shuts`` : cet échec referme la passerelle, qui refuse ensuite toute écriture."""

    def __init__(self, *commands: Command, refused: Collection[Command] = (), shuts: bool = False) -> None:
        self.commands = {command.command_id: command for command in commands}
        self.states: dict[UUID, CommandStatus | None] = dict.fromkeys(self.commands, UNKNOWN)
        self.refused = {command.command_id for command in refused}
        self.unreadable: set[UUID] = set()
        self.shuts = shuts
        self.shut = False
        self.dying = False  # le programme meurt au premier règlement
        self.defects: set[UUID] = set()  # commandes qui révèlent un défaut du programme
        self.book = OutstandingBook(AuditTrail())

    def read(self, command_id: UUID) -> Command | None:
        if command_id in self.unreadable:
            raise CommandJournalError("commande illisible")
        return self.commands.get(command_id)

    def settle(self, command: Command, result: ReconcileResult) -> CommandStatus:
        if self.dying:
            raise KeyboardInterrupt
        if command.command_id in self.defects:
            raise TypeError("défaut")
        if self.shut:
            raise GatewayClosedError("passerelle fermée")
        if command.command_id in self.refused:
            self.shut = self.shuts
            raise CommandJournalError("numéro refusé")
        self.states[command.command_id] = settled_status(result)
        return settled_status(result)

    def run(self) -> bool:
        return UnknownOutcomes(
            scope=scope(),
            unsettled=lambda ref: {key: status for key, status in self.states.items() if status is UNKNOWN},
            status=self.states.get,
            command=self.read,
            settle=self.settle,
            broker=make_broker(FixedClock(NOW)),
            outstanding=self.book,
            clock=FixedClock(NOW),
            clock_skew=timedelta(seconds=5),
            expected=(CommandJournalError, GatewayClosedError),
        ).run()

    def blocking(self) -> set[UUID]:
        return {held.command_id for held in self.book.entries()}


@pytest.fixture(autouse=True)
def proven(monkeypatch: pytest.MonkeyPatch) -> None:
    """Le courtier prouve l'exécution de tout ce qu'on lui demande."""

    def filled(reader: object, query: ReconcileQuery) -> ReconcileResult:
        return ReconcileResult(ReconcileStatus.FILLED, query, filled_volume=query.volume, final=True)

    monkeypatch.setattr(simulation_settling, "reconcile", filled)


@pytest.mark.parametrize("shuts", [False, True], ids=["passerelle-ouverte", "passerelle-refermee"])
@pytest.mark.parametrize("make", [closing, partial_closing])
def test_an_entry_that_never_settles_does_not_hide_a_newer_exit(make: Callable[[], Command], shuts: bool) -> None:
    """Sinon, la fermeture reste sans issue, et aucune autre n'est signée tant que dure la panne."""
    older, newer = entry(), make()
    waiting = Waiting(older, newer, refused=[older], shuts=shuts)
    with pytest.raises(CommandJournalError, match="numéro refusé"):
        waiting.run()
    assert waiting.states == {older.command_id: UNKNOWN, newer.command_id: FILLED}
    assert waiting.blocking() == {older.command_id}


def test_the_other_entries_are_settled_too() -> None:
    older, newer = entry(), entry()
    waiting = Waiting(older, newer, refused=[older])
    with pytest.raises(CommandJournalError, match="numéro refusé"):
        waiting.run()
    assert waiting.states == {older.command_id: UNKNOWN, newer.command_id: FILLED}


def test_the_first_error_is_the_one_told() -> None:
    first, second = entry(), entry()
    with pytest.raises(CommandJournalError, match="numéro refusé"):  # pas « passerelle fermée », sa conséquence
        Waiting(first, second, refused=[first], shuts=True).run()


def test_a_defect_is_never_hidden_by_a_known_error() -> None:
    """La boucle s'arrête sur un défaut et continue après une erreur connue : lever la seconde cacherait le premier."""
    first, second, exit_ = entry(), entry(), closing()
    waiting = Waiting(first, second, exit_, refused=[first])
    waiting.defects = {second.command_id}
    with pytest.raises(TypeError, match="défaut"):
        waiting.run()
    assert waiting.states[exit_.command_id] is FILLED


def test_a_command_that_cannot_be_read_does_not_hide_an_exit() -> None:
    older, newer = entry(), closing()
    waiting = Waiting(older, newer)
    waiting.unreadable = {older.command_id}
    with capture_logs() as logs, pytest.raises(CommandJournalError, match="commande illisible"):
        waiting.run()
    assert [log["event"] for log in logs if log["log_level"] != "info"] == ["simulation_settling.one_failed"]
    assert waiting.states == {older.command_id: UNKNOWN, newer.command_id: FILLED}


def test_a_crash_is_never_put_aside() -> None:
    older, newer = closing(), entry()
    waiting = Waiting(older, newer)
    waiting.dying = True
    with pytest.raises(KeyboardInterrupt):
        waiting.run()
    assert waiting.states == {older.command_id: UNKNOWN, newer.command_id: UNKNOWN}
