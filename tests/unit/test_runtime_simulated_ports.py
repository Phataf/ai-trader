"""Lectures réelles du début et de la fin d'une session simulée : chacune réussit une fois et échoue une fois.

Un échec au début refuse le démarrage et rend ce qui était pris. Un échec à la fin vaut « non lu », jamais « rien ».
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NoReturn, cast

import pytest
from sqlalchemy.exc import OperationalError

from tests.simulated_service_support import Bench
from tests.simulation_support import SESSION
from traderia.config.accounts import SIMULATED_SERVER
from traderia.control_service.session_closing import SessionExits
from traderia.control_service.simulated_run import Remaining
from traderia.control_service.simulated_session import BaseFacts, EndKind
from traderia.control_service.simulated_start import StartRefusedError
from traderia.core.contracts import Mandate
from traderia.core.contracts.enums import CommandStatus
from traderia.mt5.fake_broker import Timeout
from traderia.runtime.simulated_ports import SimulatedRun, SimulatedStart, unfinished
from traderia.runtime.simulated_service import RunningSession
from traderia.storage.db.command_journal import CommandJournalError
from traderia.storage.db.records import RecordIntegrityError

pytestmark = pytest.mark.unit

SECOND = "sim-s02"


def failing(error: Exception) -> Callable[..., NoReturn]:
    def fail(*_: object, **__: object) -> NoReturn:
        raise error

    return fail


def lost() -> OperationalError:
    return OperationalError("SELECT 1", {}, Exception("base perdue"))


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bench:
    return Bench(monkeypatch, tmp_path)


def trading(bench: Bench) -> RunningSession:
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.publish(SESSION)
    bench.run(running, 2)
    assert bench.statuses(SESSION) == [("order", CommandStatus.FILLED)]
    return running


def finished(bench: Bench) -> None:
    running = trading(bench)
    running.account.stop.ask()
    end = bench.run(running, 6)[-1].end
    assert end is not None and end.kind is EndKind.ORDINARY
    running.close()
    bench.clock.advance(60)


def start_port(bench: Bench) -> SimulatedStart:
    return SimulatedStart(
        bench.stores(), account=bench.settings.account, stops=lambda ref: (), directory=bench.directory
    )


# --- début ------------------------------------------------------------------------------------------------------------


def test_the_start_reads_what_the_base_holds(bench: Bench) -> None:
    finished(bench)
    bench.sign(SECOND)
    found = start_port(bench).facts(SECOND)
    (first,) = found.sessions
    assert first.end is not None and first.end.ledger_seq is not None
    assert found.recorded == {
        SESSION: BaseFacts(ledger_seq=first.end.ledger_seq, open_positions=0, unsettled_commands=0)
    }
    assert found.accounts_with_commands == {SESSION}
    assert found.names_of_number == frozenset()
    assert found.mandate is not None and found.mandate.mandate.mandate_id == SECOND
    assert found.stops == ()


def test_the_number_of_a_session_is_found_under_its_name(bench: Bench) -> None:
    finished(bench)
    assert start_port(bench).facts(SESSION).names_of_number == {SESSION}
    assert {(deal.login, deal.server) for deal in bench.base.deals} == {(1, SIMULATED_SERVER)}


def test_a_number_already_used_under_another_name_refuses_the_start(bench: Bench) -> None:
    finished(bench)
    bench.sign(SECOND)
    bench.base.deals = [deal.model_copy(update={"login": 2}) for deal in bench.base.deals]
    with pytest.raises(StartRefusedError):
        bench.service().start(SECOND)


@pytest.mark.parametrize(
    "reading", ["last_state", "last_snapshot", "commands", "accounts_with_commands", "names_of_number"]
)
def test_a_failed_reading_of_the_base_refuses_the_start(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, reading: str
) -> None:
    finished(bench)
    bench.sign(SECOND)
    monkeypatch.setattr(bench.base, reading, failing(lost()))
    with pytest.raises(OperationalError):
        bench.service().start(SECOND)
    assert (bench.base.locked_by, bench.base.leases) == (None, set())
    monkeypatch.undo()
    assert [item.account_ref for item in bench.sessions()] == [SESSION]


@pytest.mark.parametrize("source", ["registry", "audit"])
def test_unread_mandates_or_sessions_refuse_the_start(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    bench.sign(SESSION)
    target, name = (bench.registry, "latest") if source == "registry" else (bench.audit, "events")
    monkeypatch.setattr(target, name, failing(lost()))
    with pytest.raises(OperationalError):
        bench.service().start(SESSION)
    assert (bench.base.locked_by, bench.base.leases) == (None, set())


@pytest.mark.parametrize("missing", ["ledgers", "snapshots"])
def test_a_finished_session_without_its_facts_is_constated_and_refuses(bench: Bench, missing: str) -> None:
    finished(bench)
    bench.sign(SECOND)
    getattr(bench.base, missing).clear()
    assert start_port(bench).facts(SECOND).recorded == {}
    with pytest.raises(StartRefusedError, match="n'a pas de fin constatée"):
        bench.service().start(SECOND)
    (first,) = bench.sessions()
    assert first.end is not None and first.end.kind is EndKind.NOT_CONSTATED
    with pytest.raises(StartRefusedError, match="nouvelle décision nécessaire"):
        bench.service().start(SECOND)
    bench.clock.advance(60)
    bench.sign("sim-s03")
    bench.service().start("sim-s03").close()  # un mandat signé après le constat suffit


# --- fin --------------------------------------------------------------------------------------------------------------


def registered(bench: Bench) -> Mandate:
    entry = bench.registry.latest(SESSION)
    assert entry is not None
    return entry.document


def run_port(bench: Bench, running: RunningSession, *, current: bool = True, **over: Any) -> SimulatedRun:
    fields: dict[str, Any] = {
        "account_ref": SESSION,
        "stores": bench.stores(),
        "broker": running.account.broker,
        "exits": cast(SessionExits, SimpleNamespace(close_everything=lambda: None)),
        "steps": SimpleNamespace(register_current=current, register_missed=False),
        "mandate": lambda: registered(bench),
        "clock": bench.clock,
    }
    return SimulatedRun(**{**fields, **over})


def test_the_end_reads_what_is_left(bench: Bench) -> None:
    running = trading(bench)
    state = bench.base.last_state(SESSION)
    assert state is not None
    expected = Remaining(ledger_seq=state.ledger_head_seq, open_positions=1, resting_orders=0, unsettled_commands=0)
    assert run_port(bench, running).remaining() == expected
    (held,) = running.account.broker.positions()
    assert run_port(bench, running).close_everything() == (held.ticket,)


@pytest.mark.parametrize(
    ("reading", "field"),
    [
        ("last_state", "ledger_seq"),
        ("last_snapshot", "open_positions"),
        ("positions", "open_positions"),
        ("open_orders", "resting_orders"),
        ("commands", "unsettled_commands"),
    ],
)
@pytest.mark.parametrize("error", [lost(), CommandJournalError("illisible"), RecordIntegrityError("abîmé")])
def test_a_failed_reading_at_the_end_is_unread_and_hides_no_other(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, reading: str, field: str, error: Exception
) -> None:
    running = trading(bench)
    complete = run_port(bench, running).remaining()
    owner = running.account.broker if reading in {"positions", "open_orders"} else bench.base
    monkeypatch.setattr(owner, reading, failing(error))
    assert run_port(bench, running).remaining() == replace(complete, **{field: None})


def test_a_register_or_a_photograph_that_lags_is_unread(bench: Bench) -> None:
    running = trading(bench)
    assert run_port(bench, running, current=False).remaining().ledger_seq is None
    bench.base.snapshots[:] = [item for item in bench.base.snapshots if not item.positions]
    assert run_port(bench, running).remaining().open_positions is None


def test_a_command_without_an_issue_is_counted(bench: Bench) -> None:
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    running.account.broker.script_send(Timeout(executed=False))
    bench.publish(SESSION)
    bench.run(running, 2)
    assert run_port(bench, running).remaining().unsettled_commands == 1
    assert unfinished(bench.base.commands(SESSION)) == 1


def test_the_rules_of_the_register_are_read_or_unread(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    running = trading(bench)
    assert run_port(bench, running).register_limits() == ()
    assert run_port(bench, running, mandate=lambda: None).register_limits() is None
    for reading in ("read", "last_state"):
        with monkeypatch.context() as patch:
            patch.setattr(bench.base, reading, failing(lost()))
            assert run_port(bench, running).register_limits() is None


def test_the_lock_is_read_again_each_time(bench: Bench) -> None:
    running = trading(bench)
    stores = bench.stores()
    port = run_port(bench, running, stores=stores)
    assert not port.holds_lock()  # ce processus-ci ne l'a pas pris
    bench.base.locked_by = stores.lock
    assert port.holds_lock()
