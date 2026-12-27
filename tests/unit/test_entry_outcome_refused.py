"""La base refuse l'issue d'une entrée et son numéro d'ordre : aucune fermeture n'attend, et le propriétaire le sait.

Juste après l'envoi, la passerelle écrit aussitôt l'issue seule, ``UNKNOWN`` : si la base l'accepte, elle répond, et une
fermeture part sans attendre de reconstruction. L'entrée ne repart jamais. Base réduite à des dictionnaires : rien ici
ne prouve PostgreSQL.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from structlog.testing import capture_logs

from tests import gateway_support as gateways
from tests.dispatch_support import World, closing, entry
from tests.factories import NOW
from tests.modification_support import no_previous_modification
from tests.simulation_support import SESSION
from tests.unit.test_entry_outcome_writing import Entries, gateway, report, unknown_entry
from tests.unit.test_mt5_outcome_reports import WHOLE, ReportingBench, passes_to_close, told
from traderia.core.contracts.enums import CommandStatus, DataOrigin
from traderia.core.ports import FixedClock
from traderia.mt5.dispatch import Dispatcher, TransitionError
from traderia.mt5.gateway import AccountGateway
from traderia.mt5.outcome_reports import OutcomeReports
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

S = CommandStatus
NOT_WRITTEN, WRITTEN = "outcome_report.not_written", "outcome_report.written_at_last"
INTERNAL = "adresse-de-la-base"  # le texte de ``gateways.LostError``


def dispatcher(world: World, the_gateway: AccountGateway, clock: FixedClock) -> Dispatcher:
    return Dispatcher(
        journal=the_gateway,
        verify=world.verify,
        prepare=world.prepare,
        entry_doubts=the_gateway.entry_doubts,
        stop_move_unknown=world.stop_move_unknown,
        stop_state=world.stop_state,
        clock=world.clock,
        modifications=no_previous_modification(),
        outcomes=OutcomeReports(the_gateway, clock=clock, data_origin=DataOrigin.SIMULATED),
    )


# --- les fermetures ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [gateways.RefusedError(), gateways.LostError(), CommandJournalError("numéro refusé")],
    ids=lambda e: type(e).__name__,
)
def test_a_number_refused_right_after_the_send_holds_no_exit(error: Exception) -> None:
    command, exit_ = entry(), closing()
    memory = gateways.MemoryJournal(command, exit_)
    entries = Entries(memory)
    entries.failure = error
    the_gateway = gateway(memory, entries)
    the_gateway.move(command.command_id, S.PENDING, S.SENDING, "envoi")
    with pytest.raises(type(error)):
        the_gateway.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command))
    assert (the_gateway.exits_open, the_gateway.entries_open) == (True, False)
    the_gateway.move(exit_.command_id, S.PENDING, S.SENDING, "envoi")  # sans aucune reconstruction
    the_gateway.move(exit_.command_id, S.SENDING, S.FILLED, "fermée")
    assert memory.states == {command.command_id: S.UNKNOWN, exit_.command_id: S.FILLED}
    assert not the_gateway.open_entries()
    entries.failure = None
    assert the_gateway.move_entry(command.command_id, S.UNKNOWN, S.SENT, "relu", report(command))
    assert the_gateway.open_entries()


@pytest.mark.parametrize(
    ("error", "held"),
    [(gateways.RefusedError, False), (gateways.LostError, False), (gateways.LostError, True)],
    ids=["refus", "coupure", "coupure-ecriture-tenue"],
)
def test_everything_closes_when_the_outcome_alone_is_not_written_either(error: type[Exception], held: bool) -> None:
    command = entry()
    memory = gateways.MemoryJournal(command)
    entries = Entries(memory)
    entries.failure = CommandJournalError("numéro refusé")
    the_gateway = gateway(memory, entries)
    the_gateway.move(command.command_id, S.PENDING, S.SENDING, "envoi")
    memory.plan["move:UNKNOWN"] = (error(), held)
    with capture_logs() as logs, pytest.raises(CommandJournalError, match="numéro refusé"):  # la première cause
        the_gateway.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command))
    assert (the_gateway.exits_open, the_gateway.entries_open) == (False, False)
    assert told(logs) == ["gateway.closed"]
    assert the_gateway.rebuild()
    assert (the_gateway.exits_open, the_gateway.entries_open) == (True, False)
    assert memory.states == {command.command_id: S.UNKNOWN}


def test_a_program_that_dies_during_the_second_write_leaves_everything_closed() -> None:
    command = entry()
    memory = gateways.MemoryJournal(command)
    entries = Entries(memory)
    entries.failure = CommandJournalError("numéro refusé")
    the_gateway = gateway(memory, entries)
    the_gateway.move(command.command_id, S.PENDING, S.SENDING, "envoi")
    memory.plan["move:UNKNOWN"] = (KeyboardInterrupt(), False)
    with capture_logs() as logs, pytest.raises(KeyboardInterrupt):
        the_gateway.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command))
    assert (the_gateway.exits_open, the_gateway.entries_open) == (False, False)
    assert told(logs) == ["gateway.closed"]
    assert memory.states == {command.command_id: S.SENDING}


def test_the_outcome_alone_is_only_written_right_after_a_send() -> None:
    """Aucun chemin n'y mène aujourd'hui : un état déjà connu ne redevient jamais inconnu."""
    command = entry()
    memory = gateways.MemoryJournal(command)
    entries = Entries(memory)
    the_gateway = gateway(memory, entries)
    the_gateway.move(command.command_id, S.PENDING, S.SENDING, "envoi")
    assert the_gateway.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command))
    entries.failure = CommandJournalError("numéro refusé")
    with pytest.raises(CommandJournalError):
        the_gateway.move_entry(command.command_id, S.SENT, S.FILLED, "exécuté", report(command))
    assert not the_gateway.exits_open
    assert memory.states == {command.command_id: S.SENT}


def test_an_outcome_written_without_an_answer_is_never_replaced() -> None:
    """L'écriture commune avait tenu : la base refuse ``UNKNOWN``, et la reconstruction lit l'issue vraie."""

    class Held(Entries):
        def move_entry(self, *args: object, **kwargs: object) -> bool:
            memory.states[command.command_id] = S.SENT
            memory.plan["move:UNKNOWN"] = (gateways.RefusedError(), False)
            raise gateways.LostError

    command = entry()
    memory = gateways.MemoryJournal(command)
    the_gateway = gateway(memory, Held(memory))
    the_gateway.move(command.command_id, S.PENDING, S.SENDING, "envoi")
    with pytest.raises(gateways.LostError):
        the_gateway.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command))
    assert not the_gateway.exits_open
    assert the_gateway.rebuild()
    assert (memory.states[command.command_id], the_gateway.entries_open) == (S.SENT, True)


def test_a_program_that_dies_right_after_the_send_writes_nothing_more() -> None:
    command = entry()
    memory = gateways.MemoryJournal(command)
    entries = Entries(memory)
    entries.failure = KeyboardInterrupt()
    the_gateway = gateway(memory, entries)
    the_gateway.move(command.command_id, S.PENDING, S.SENDING, "envoi")
    with pytest.raises(KeyboardInterrupt):
        the_gateway.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command))
    assert not the_gateway.exits_open
    assert memory.states == {command.command_id: S.SENDING}


def test_the_entry_is_never_sent_again() -> None:
    command = entry()
    world, memory = World(command), gateways.MemoryJournal(command)
    world.states = memory.states
    entries = Entries(memory)
    entries.failure = gateways.LostError()
    the_dispatcher = dispatcher(world, gateway(memory, entries), world.clock)
    with capture_logs() as logs, pytest.raises(gateways.LostError):
        the_dispatcher.dispatch(command)
    assert (world.sends, memory.states) == (1, {command.command_id: S.UNKNOWN})
    with pytest.raises(TransitionError):
        the_dispatcher.dispatch(command)
    assert world.sends == 1
    assert told(logs) == [NOT_WRITTEN]
    assert INTERNAL not in str(logs)


@pytest.mark.parametrize("before", range(3))
def test_in_the_service_a_close_due_right_after_a_refused_number_waits_no_longer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, before: int
) -> None:
    """Une passerelle fermée attend cinq secondes après sa dernière reconstruction : au démarrage, une fermeture
    attendrait donc un ou deux passages de plus."""
    waited = []
    for failure in (None, CommandJournalError("numéro refusé")):
        folder = tmp_path / ("sain" if failure is None else "en-panne")
        folder.mkdir()
        bench = ReportingBench(monkeypatch, folder)
        bench.sign(SESSION)
        running = bench.service().start(SESSION)
        bench.run(running, before)
        bench.failure = failure
        bench.publish(SESSION)
        for _ in range(4):
            if not running.account.broker.positions():
                bench.run(running, 1)
        assert len(running.account.broker.positions()) == 1
        waited.append(passes_to_close(bench, running))
        assert running.account.broker.send_count == 2  # une ouverture, une fermeture
        running.close()
    assert waited[0] == waited[1]


# --- l'alerte ---------------------------------------------------------------------------------------------------------


def test_a_reconciled_outcome_that_is_not_written_is_told_now_then_every_five_minutes_then_its_end() -> None:
    command, memory, entries, the_gateway = unknown_entry()
    world, clock = World(command), FixedClock(NOW)
    world.states = memory.states
    the_dispatcher = dispatcher(world, the_gateway, clock)
    entries.failure = gateways.LostError()
    with capture_logs() as logs:
        for seconds in (0, 2, 297, 1, 2):  # dite au premier essai, puis au quatrième
            clock.advance(seconds)
            with pytest.raises(gateways.LostError):
                the_dispatcher.settle(command, WHOLE)
            assert (the_gateway.exits_open, the_gateway.entries_open) == (True, False)
        assert told(logs) == [NOT_WRITTEN] * 2
        entries.failure = None
        assert the_dispatcher.settle(command, WHOLE) is S.FILLED
    assert [log["event"] for log in logs].count(WRITTEN) == 1
    assert told(logs) == [NOT_WRITTEN] * 2
    assert INTERNAL not in str(logs)


def test_a_clock_set_back_never_silences_the_alert() -> None:
    command, memory, entries, the_gateway = unknown_entry()
    world, clock = World(command), FixedClock(NOW)
    world.states = memory.states
    the_dispatcher = dispatcher(world, the_gateway, clock)
    entries.failure = gateways.LostError()
    with capture_logs() as logs:
        for seconds in (0, -3600):
            clock.advance(seconds)
            with pytest.raises(gateways.LostError):
                the_dispatcher.settle(command, WHOLE)
    assert told(logs) == [NOT_WRITTEN] * 2
    first = next(log for log in logs if log["event"] == NOT_WRITTEN)
    assert first["order_ticket"] and first["status"] == S.FILLED  # la seule trace de ce que le courtier a dit


def test_an_outcome_written_at_once_says_nothing() -> None:
    command = entry()
    world, memory = World(command), gateways.MemoryJournal(command)
    world.states = memory.states
    with capture_logs() as logs:
        assert dispatcher(world, gateway(memory, Entries(memory)), world.clock).dispatch(command) is S.FILLED
    assert not [log for log in logs if str(log["event"]).startswith("outcome_report.")]


def test_the_service_tells_it_once_with_its_end_and_never_the_text_of_the_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = ReportingBench(monkeypatch, tmp_path)
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.failure = CommandJournalError("texte-interne")
    bench.publish(SESSION)
    with capture_logs() as logs:
        bench.run(running, 4)
        assert bench.statuses(SESSION) == [("order", S.UNKNOWN)]
        assert (told(logs).count(NOT_WRITTEN), told(logs).count("gateway.closed")) == (1, 0)
        bench.failure = None
        bench.run(running, 3)
    assert bench.statuses(SESSION) == [("order", S.FILLED)]
    assert [log["event"] for log in logs].count(WRITTEN) == 1
    assert "texte-interne" not in str(logs)
    running.close()
