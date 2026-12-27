"""L'issue d'une entrée et son numéro d'ordre, du journal durable à la passerelle (ADR 0048, amendement 2, partie A).

Base réduite à des dictionnaires, coupures programmées : ces essais prouvent ce que fait le connecteur, jamais ce que
fait PostgreSQL (``tests/integration/test_pg_signed_entries.py``).
"""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy.exc import DBAPIError
from structlog.testing import capture_logs

from tests import gateway_support as gateways
from tests.command_journal_support import A, Fault, JournalBase, journal, refused, server_error
from tests.dispatch_support import World, closing, entry
from tests.factories import NOW
from tests.modification_support import no_previous_modification
from traderia.core.contracts import ExecutionReport, OrderCommand
from traderia.core.contracts.enums import CommandStatus, DataOrigin
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.mt5.dispatch import Dispatcher
from traderia.mt5.gateway import AccountGateway, GatewayClosedError
from traderia.storage.db.command_journal import CommandJournalError, CommandMoveRefusedError, MoveRefusal

pytestmark = pytest.mark.unit

S = CommandStatus


def report(command: OrderCommand, order: int = 41, **over: Any) -> ExecutionReport:
    base: dict[str, Any] = {
        "report_id": uuid7(),
        "command_id": command.command_id,
        "reported_at": NOW,
        "account_ref": command.account_ref,
        "mode": command.mode,
        "status": S.SENT,
        "order_ticket": order,
        "data_origin": DataOrigin.SIMULATED,
    }
    return ExecutionReport.model_validate({**base, **over})


class Base(JournalBase):
    """La base du double, avec la table des comptes rendus. ``refusal`` : la ligne du numéro est refusée."""

    def __init__(self, command: OrderCommand, *faults: Fault | DBAPIError) -> None:
        super().__init__({command.command_id: S.SENDING}, faults)
        self.rows: dict[UUID, Mapping[str, Any]] = {}
        self.refusal: DBAPIError | None = None

    def execute(self, statement: object, parameters: Mapping[str, Any] | None = None) -> Any:
        sql = str(statement)
        if "tia.execution_reports" not in sql:
            return super().execute(statement, parameters)
        assert parameters is not None
        self.statements.append(sql)
        if "EXISTS" in sql:
            contradicted = any(self._contradicts(row, parameters) for row in self.rows.values())
            return SimpleNamespace(one=lambda: SimpleNamespace(refused=contradicted))
        known = self.rows.get(parameters["report_id"])
        if sql.startswith("INSERT"):
            if self.refusal is not None:
                raise self.refusal
            if known is None:
                self.rows[parameters["report_id"]] = dict(parameters)
            return SimpleNamespace(first=lambda: 1 if known is None else None)
        found = None if known is None else SimpleNamespace(payload_sha256=known["payload_sha256"])
        return SimpleNamespace(first=lambda: found)

    @staticmethod
    def _contradicts(row: Mapping[str, Any], wanted: Mapping[str, Any]) -> bool:
        number, entry_ = (bool(row[key] == wanted[key]) for key in ("order_ticket", "command_id"))
        return bool(row["account_ref"] == wanted["account_ref"]) and number is not entry_

    def numbers(self) -> list[tuple[UUID, int]]:
        return [(row["command_id"], row["order_ticket"]) for row in self.rows.values()]


# --- le journal durable -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("fault", [Fault.NONE, Fault.LOST_BEFORE, Fault.LOST_AFTER])
def test_one_outcome_and_one_number_whatever_the_link_does(fault: Fault) -> None:
    command = entry()
    base = Base(command, fault)
    assert journal(base).move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command))
    assert base.moves == [(S.SENDING, S.SENT)]
    assert base.numbers() == [(command.command_id, 41)]
    assert len({call["transition_id"] for call in base.calls}) == 1
    assert len(base.calls) == (1 if fault is Fault.NONE else 2)


def test_an_answer_always_lost_is_told_and_still_written_once() -> None:
    command = entry()
    base = Base(command, *[Fault.LOST_AFTER] * 3)
    with capture_logs() as logs, pytest.raises(CommandJournalError, match="sans confirmation"):
        journal(base).move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command))
    assert (len(base.moves), len(base.rows)) == (1, 1)
    assert [log["event"] for log in logs if log["log_level"] == "critical"] == ["command_journal.write_unconfirmed"]


def test_a_number_of_another_entry_is_never_written_again() -> None:
    first, second = entry(), entry()
    base = Base(first)
    base.states[second.command_id] = S.SENDING
    the_journal = journal(base)
    assert the_journal.move_entry(first.command_id, S.SENDING, S.SENT, "accepté", report(first))
    assert not the_journal.move_entry(second.command_id, S.SENDING, S.SENT, "accepté", report(second))
    assert base.states == {first.command_id: S.SENT, second.command_id: S.SENT}
    assert base.numbers() == [(first.command_id, 41)]


def test_the_same_entry_may_be_told_twice_under_its_number() -> None:
    """Une exécution partielle, puis totale : deux comptes rendus, un seul numéro."""
    command = entry()
    base = Base(command)
    the_journal = journal(base)
    for before, after in ((S.SENDING, S.SENT), (S.SENT, S.FILLED)):
        told = report(command, status=after, fill_price="1.1", filled_volume_lots="0.02")
        assert the_journal.move_entry(command.command_id, before, after, "accepté", told)
    assert base.numbers() == [(command.command_id, 41)] * 2


def test_a_second_number_for_the_same_entry_is_never_written() -> None:
    command = entry()
    base = Base(command)
    the_journal = journal(base)
    assert the_journal.move_entry(command.command_id, S.SENDING, S.UNKNOWN, "incertain", report(command, 41))
    assert not the_journal.move_entry(command.command_id, S.UNKNOWN, S.SENT, "relu", report(command, 42))
    assert (base.states[command.command_id], base.numbers()) == (S.SENT, [(command.command_id, 41)])


def test_a_refused_number_is_certain_and_is_not_retried() -> None:
    command = entry()
    base = Base(command)
    base.refusal = server_error("23514")
    with pytest.raises(CommandJournalError, match="refusée par la base"):
        journal(base).move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command))
    assert (len(base.calls), base.rows) == (1, {})


def test_an_identifier_already_used_for_another_content_is_an_error_of_the_journal() -> None:
    command = entry()
    base = Base(command)
    told = report(command)
    base.rows[told.report_id] = {**base_row(told), "payload_sha256": "autre"}
    with pytest.raises(CommandJournalError, match="impossible"):
        journal(base).move_entry(command.command_id, S.SENDING, S.SENT, "accepté", told)


def base_row(told: ExecutionReport) -> dict[str, Any]:
    return {"account_ref": told.account_ref, "order_ticket": told.order_ticket, "command_id": told.command_id}


def test_a_refused_move_writes_no_number() -> None:
    command = entry()
    base = Base(command, refused(MoveRefusal.STATE_CHANGED))
    with pytest.raises(CommandMoveRefusedError):
        journal(base).move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command))
    assert base.rows == {}


def test_the_report_names_the_same_command_and_the_same_account() -> None:
    command = entry()
    assert command.account_ref == A
    for other in (report(entry()), report(command, account_ref="xm-demo-b")):
        base = Base(command)
        with pytest.raises(ValueError, match="autre commande"):
            journal(base).move_entry(command.command_id, S.SENDING, S.SENT, "accepté", other)
        assert base.calls == []


def test_a_move_alone_never_reads_nor_writes_a_number() -> None:
    """Une sortie passe par ici : la table des numéros peut être en panne sans la retenir."""
    command = entry()
    base = Base(command)
    journal(base).move(command.command_id, S.SENDING, S.SENT, "accepté")
    assert not [sql for sql in base.statements if "execution_reports" in sql]


# --- la passerelle ----------------------------------------------------------------------------------------------------


class Entries:
    """Le même journal que la passerelle, qui garde aussi les numéros."""

    def __init__(self, memory: gateways.MemoryJournal) -> None:
        self.memory = memory
        self.told: list[ExecutionReport] = []
        self.failure: BaseException | None = None

    def move_entry(self, command_id: UUID, before: S, after: S, reason: str, told: ExecutionReport) -> bool:
        if self.failure is not None:
            raise self.failure
        self.memory.move(command_id, before, after, reason)
        self.told.append(told)
        return True


def gateway(memory: gateways.MemoryJournal, entries: Entries | None) -> AccountGateway:
    built = AccountGateway(
        memory,
        account_ref=gateways.A,
        reread=lambda: None,
        book_open=lambda account_ref: True,
        entry_gate=lambda account_ref: (),
        nothing_written=lambda error: isinstance(error, gateways.RefusedError),
        clock=FixedClock(NOW),
        entries=entries,
    )
    assert built.rebuild()
    return built


def test_the_gateway_writes_the_outcome_with_its_number() -> None:
    command = entry()
    memory = gateways.MemoryJournal(command)
    entries = Entries(memory)
    the_gateway = gateway(memory, entries)
    the_gateway.move(command.command_id, S.PENDING, S.SENDING, "envoi")
    assert the_gateway.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command))
    assert (memory.states[command.command_id], len(entries.told)) == (S.SENT, 1)
    assert the_gateway.exits_open
    assert the_gateway.entries_open


@pytest.mark.parametrize("kept", [True, False], ids=["ecriture-perdue", "aucun-journal-des-numeros"])
def test_a_failed_outcome_closes_the_gateway_until_it_is_rebuilt(kept: bool) -> None:
    """Comme pour toute issue non écrite. La reconstruction rouvre les sorties tout de suite, pas les entrées."""
    command, exit_ = entry(), closing()
    memory = gateways.MemoryJournal(command, exit_)
    entries = Entries(memory)
    entries.failure = gateways.RefusedError()  # même un refus certain : la base garde ``SENDING``
    the_gateway = gateway(memory, entries if kept else None)
    the_gateway.move(command.command_id, S.PENDING, S.SENDING, "envoi")
    if kept:  # la base refuse aussi l'issue seule
        memory.plan["move:UNKNOWN"] = (gateways.RefusedError(), False)
    with pytest.raises(gateways.RefusedError if kept else ValueError):
        the_gateway.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command))
    with pytest.raises(GatewayClosedError):
        the_gateway.move(exit_.command_id, S.PENDING, S.SENDING, "envoi")
    assert the_gateway.rebuild()
    assert (the_gateway.exits_open, the_gateway.entries_open) == (True, False)
    the_gateway.move(exit_.command_id, S.PENDING, S.SENDING, "envoi")
    assert memory.states == {command.command_id: S.UNKNOWN, exit_.command_id: S.SENDING}


def unknown_entry() -> tuple[OrderCommand, gateways.MemoryJournal, Entries, AccountGateway]:
    """Une entrée sans issue, à réconcilier ; la passerelle est reconstruite."""
    command = entry()
    memory = gateways.MemoryJournal(command)
    memory.states[command.command_id] = S.UNKNOWN
    entries = Entries(memory)
    return command, memory, entries, gateway(memory, entries)


def test_a_reconciled_outcome_that_is_not_written_never_holds_an_exit() -> None:
    """Aucun envoi n'attend cette écriture : la passerelle ne retient que les entrées."""
    command, memory, entries, the_gateway = unknown_entry()
    entries.failure = CommandJournalError("numéro refusé")
    for _ in range(3):
        with pytest.raises(CommandJournalError):
            the_gateway.move_entry(command.command_id, S.UNKNOWN, S.SENT, "relu", report(command))
        assert (the_gateway.exits_open, the_gateway.open_entries()) == (True, False)
    entries.failure = None
    assert the_gateway.move_entry(command.command_id, S.UNKNOWN, S.SENT, "relu", report(command))
    assert not the_gateway.entries_open  # seule une relecture du journal rouvre
    assert the_gateway.open_entries()
    assert memory.states == {command.command_id: S.SENT}


@pytest.mark.parametrize(
    ("error", "held", "open_after"),
    [(gateways.RefusedError, False, True), (gateways.LostError, False, False), (gateways.LostError, True, False)],
    ids=["refus-certain", "ecriture-perdue", "ecriture-tenue-sans-reponse"],
)
def test_no_exit_leaves_when_the_journal_refuses_its_own_line_too(
    error: type[Exception], held: bool, open_after: bool
) -> None:
    """La passerelle est restée ouverte aux sorties après l'échec d'une entrée. Pourtant, aucune ne part sans sa propre
    ligne au journal, écrite avant l'envoi."""
    command, memory, entries, the_gateway = unknown_entry()
    entries.failure = CommandJournalError("numéro refusé")
    with pytest.raises(CommandJournalError):
        the_gateway.move_entry(command.command_id, S.UNKNOWN, S.SENT, "relu", report(command))
    exit_ = closing()
    memory.commands[exit_.command_id], memory.states[exit_.command_id] = exit_, S.PENDING
    world = World(exit_)
    world.states = memory.states
    dispatcher = Dispatcher(
        journal=the_gateway,
        verify=world.verify,
        prepare=world.prepare,
        entry_doubts=the_gateway.entry_doubts,
        stop_move_unknown=world.stop_move_unknown,
        stop_state=world.stop_state,
        clock=world.clock,
        modifications=no_previous_modification(),
    )
    memory.plan["move:SENDING"] = (error(), held)
    with pytest.raises(error):
        dispatcher.dispatch(exit_)
    assert (world.sends, the_gateway.exits_open) == (0, open_after)
    assert memory.states[exit_.command_id] is (S.SENDING if held else S.PENDING)
    if open_after:  # rien n'est parti : la même fermeture part dès que sa ligne s'écrit
        assert dispatcher.dispatch(exit_) is S.FILLED
        assert world.sends == 1


def test_a_program_that_dies_while_reconciling_closes_the_gateway() -> None:
    command, _, entries, the_gateway = unknown_entry()
    entries.failure = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        the_gateway.move_entry(command.command_id, S.UNKNOWN, S.SENT, "relu", report(command))
    assert not the_gateway.exits_open
