"""La base coupée pendant l'écriture du numéro d'ordre d'une entrée (ADR 0048, amendement 2, partie A).

La coupure tombe **dans** l'écriture : l'issue est posée, le numéro ne l'est pas encore. Ce qui est vérifié :

- **au journal**, le vrai ``PgCommandJournal`` sur un double qui annule la transaction, comme le fait PostgreSQL :
  jamais l'issue sans le numéro, ni le numéro sans l'issue ; au retour, les deux, une seule fois ;
- **dans le service simulé**, avec le courtier factice : l'ordre est exécuté, la base tombe pendant l'écriture et reste
  coupée. Rien d'autre ne part, l'entrée n'est jamais renvoyée. Au retour, dans le même processus ou dans un processus
  neuf, l'issue et le numéro s'écrivent, puis chaque position due se ferme une seule fois.

La même coupure sur PostgreSQL : ``tests/integration/test_pg_number_write_cut.py``.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from enum import StrEnum
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.command_journal_support import JournalBase, journal, lost
from tests.dispatch_support import entry
from tests.simulation_support import SESSION
from tests.stop_move_release_support import Entry
from tests.unit.test_entry_outcome_writing import Base, report
from tests.unit.test_simulated_entry_proof_failures import (
    LATE,
    Cut,
    CutBench,
    CutJournal,
    buy,
    closes,
    ends_of,
    engine_error,
    held,
    nothing_may_be_held,
    restarted,
)
from traderia.control_service.simulated_run import Phase
from traderia.core.contracts import ExecutionReport, OrderCommand
from traderia.core.contracts.enums import CommandStatus
from traderia.runtime.simulated_stores import LeasedAccount
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

S = CommandStatus


# --- au journal -------------------------------------------------------------------------------------------------------


class CutWhileNumbering(Base):
    """La liaison tombe quand la ligne du numéro s'écrit, après l'issue : la base annule toute la transaction."""

    def __init__(self, command: OrderCommand, *, cuts: int) -> None:
        super().__init__(command)
        self._command = command
        self._cuts = cuts
        self.after_a_cut: list[tuple[S, int]] = []  # ce qui reste en base après chaque coupure

    @contextmanager
    def begin(self) -> Iterator[JournalBase]:
        kept = dict(self.states), list(self.moves), dict(self._written), dict(self.rows)
        try:
            yield self
        except Exception:
            self.states, self.moves, self._written, self.rows = kept
            self.after_a_cut.append((self.states[self._command.command_id], len(self.rows)))
            raise

    def execute(self, statement: object, parameters: Mapping[str, Any] | None = None) -> Any:
        sql = str(statement)
        if self._cuts and sql.startswith("INSERT") and "tia.execution_reports" in sql:
            assert self.states[self._command.command_id] is S.SENT  # l'issue est posée, pas encore validée
            self._cuts -= 1
            raise lost()
        return super().execute(statement, parameters)


@pytest.mark.parametrize("cuts", [1, 2])
def test_a_cut_while_the_number_is_written_leaves_neither_then_both_once(cuts: int) -> None:
    command = entry()
    base = CutWhileNumbering(command, cuts=cuts)
    assert journal(base).move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command))
    assert base.after_a_cut == [(S.SENDING, 0)] * cuts
    assert (base.states[command.command_id], base.moves) == (S.SENT, [(S.SENDING, S.SENT)])
    assert base.numbers() == [(command.command_id, 41)]


def test_a_cut_at_every_attempt_writes_neither_and_is_told_then_both_come_at_the_return() -> None:
    command = entry()
    base = CutWhileNumbering(command, cuts=3)
    the_journal = journal(base)
    with capture_logs() as logs, pytest.raises(CommandJournalError, match="sans confirmation"):
        the_journal.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command))
    assert base.after_a_cut == [(S.SENDING, 0)] * 3
    assert (base.moves, base.numbers()) == ([], [])
    assert [log["event"] for log in logs if log["log_level"] == "critical"] == ["command_journal.write_unconfirmed"]
    assert the_journal.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command))
    assert (base.moves, base.numbers()) == ([(S.SENDING, S.SENT)], [(command.command_id, 41)])


# --- dans le service simulé -------------------------------------------------------------------------------------------


class Falls(StrEnum):
    """Ce que la base a gardé quand elle tombe pendant l'écriture."""

    NOTHING_KEPT = "rien-d-ecrit"
    ANSWER_LOST = "ecrit-reponse-perdue"


class NumberWriter:
    """L'écriture commune de l'issue et du numéro ; la base peut tomber pendant qu'elle a lieu."""

    def __init__(self, bench: NumberedCutBench, journal_: CutJournal) -> None:
        self._bench, self._journal = bench, journal_

    def move_entry(self, command_id: UUID, before: S, after: S, reason: str, report: ExecutionReport) -> bool:
        falls, self._bench.falls = self._bench.falls, None
        if falls is not Falls.NOTHING_KEPT:
            self._journal.move(command_id, before, after, reason)  # lève pendant la coupure
            self._bench.rows.append(report)
        if falls is not None:
            self._bench.cut = Cut.ALL_BUT_LOCK
            raise CommandJournalError("texte-interne")
        return True


class NumberedCutBench(CutBench):
    """``CutBench``, où chaque entrée garde le numéro d'ordre du courtier. ``falls`` : la base tombe à la prochaine
    écriture d'un numéro, et reste coupée."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        super().__init__(monkeypatch, tmp_path)
        self.rows: list[ExecutionReport] = []
        self.falls: Falls | None = None

    def _through(self, name: str, real: Any) -> Any:
        return self.signed if name == "entries" else super()._through(name, real)

    def _leased(self, real: LeasedAccount) -> LeasedAccount:
        made = super()._leased(real)
        journal_: Any = made.journal
        return replace(made, entries=NumberWriter(self, journal_))

    def openings(self) -> list[OrderCommand]:
        return [command for command in self.base.commands_.values() if isinstance(command, OrderCommand)]

    def signed(self, account_ref: str) -> list[Entry]:
        if self.unreachable("entries"):
            raise engine_error("texte-interne")
        assert account_ref == SESSION
        return [
            Entry(
                command_id=command.command_id,
                symbol=command.symbol,
                side=command.side,
                volume_lots=command.volume_lots,
                stop_loss=command.stop_loss,
                order_tickets=frozenset(row.order_ticket or 0 for row in self.rows_of(command)),
            )
            for command in self.openings()
        ]

    def rows_of(self, command: OrderCommand) -> list[ExecutionReport]:
        return [row for row in self.rows if row.command_id == command.command_id]


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> NumberedCutBench:
    return NumberedCutBench(monkeypatch, tmp_path)


@pytest.mark.parametrize("restart", [False, True], ids=["meme-processus", "processus-neuf"])
@pytest.mark.parametrize("falls", Falls)
def test_an_entry_whose_number_was_being_written_is_never_sent_again_and_is_closed_once(
    falls: Falls, restart: bool, bench: NumberedCutBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = held(bench)
    broker = running.account.broker
    (older,) = broker.positions()
    bench.falls = falls
    buy(bench)
    bench.run(running, 1)
    assert bench.cut is Cut.ALL_BUT_LOCK  # la coupure a bien eu lieu, pendant l'écriture du numéro
    (newer,) = [position for position in broker.positions() if position.ticket != older.ticket]
    first, second = bench.openings()
    kept = falls is Falls.ANSWER_LOST
    assert (bench.base.states[second.command_id].status is S.FILLED, len(bench.rows_of(second))) == (kept, int(kept))

    nothing_may_be_held(bench)
    buy(bench)
    bench.run(running, LATE)
    assert (len(broker.positions()), broker.send_count, closes(bench)) == (2, 2, [])  # rien ne part sans journal
    assert (bench.base.states[second.command_id].status is S.FILLED, len(bench.rows_of(second))) == (kept, int(kept))

    if restart:
        bench.cut = Cut.EVERYTHING
        assert {state.phase for state in bench.run(running, 1)} == {Phase.LOCK_LOST}
    bench.cut = Cut.NOTHING
    if restart:
        running = restarted(bench, monkeypatch, running)
    bench.run(running, LATE)
    for command, position in ((first, older), (second, newer)):
        (row,) = bench.rows_of(command)
        assert (row.order_ticket, bench.base.states[command.command_id].status) == (position.identifier, S.FILLED)
    assert sorted(close.position_ticket or 0 for close in closes(bench)) == [older.ticket, newer.ticket]
    assert ends_of(bench) == [S.FILLED] * 2
    assert (broker.positions(), broker.send_count) == ((), 4)  # deux ouvertures, deux fermetures
    assert len(bench.openings()) == 2 and running.account.steps.due_exits() == ()
