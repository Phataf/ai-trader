"""Positions perdues avec la session simulée : jamais montrées ouvertes, fermées, ni à zéro.

Le courtier simulé disparaît avec le programme : une position sans fermeture écrite, dans une session qui a une fin, est
perdue avec elle. Sans fin écrite, elle n'est dite ouverte que si le service de contrôle bat en ordre. Les tests
« guard_ » protègent un comportement qui existe déjà.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from tests.unit.test_api_read import NOW, UNAVAILABLE, FakeRepository
from tests.unit.test_api_simulated_sessions import Journal, audit_stream, end_facts, facts, rows_of
from tests.unit.test_api_simulation_views import COMMAND, command_row, intent_row, position_row
from traderia.api import read as r
from traderia.api import simulation_chain
from traderia.api.accounts import DeclaredAccounts
from traderia.api.schemas import Availability, LimitUsageView, MandateRiskView, RiskResponse, SimulationChainResponse
from traderia.api.simulation_chain import SimulationRows
from traderia.api.views import Assembler
from traderia.core.ports import FixedClock
from traderia.core.simulated_sessions import ENDED, NOT_CONSTATED, EndKind, read_sessions

pytestmark = pytest.mark.unit

FIRST = "sim-s01"
SECOND = "sim-s02"
THIRD = UUID("01890a5d-ac96-774b-bcce-b302099a805a")
READ_AT = NOW - timedelta(hours=1)
HEALTHY = r.ServiceRow("tia_control", "running", NOW, 1)
SILENT = r.ServiceRow("tia_control", "running", NOW - timedelta(minutes=10), 1)
DEGRADED = r.ServiceRow("tia_control", "degraded", NOW, 1)


class Reads:
    def __init__(self, rows: SimulationRows) -> None:
        self._rows = rows

    def simulation_rows(self) -> SimulationRows:
        return self._rows


@pytest.fixture
def journal(tmp_path: Path) -> Journal:
    return Journal(tmp_path / "audit.jsonl")


def cut(journal: Journal, account_ref: str = FIRST, *, counted: int | None = None, after: int = 0) -> Journal:
    """Une session dont la fin est constatée après coup, ``after`` secondes plus tard : « non constatée ». Le constat
    recopie, s'il y en a un, le nombre de positions du dernier relevé sous sa propre heure."""
    journal.start(account_ref)
    journal.clock.advance(after)
    base = None if counted is None else 0
    left = {"ledger_seq": None if counted is None else 1, "open_positions": counted, "unsettled_commands": base}
    end = end_facts(EndKind.NOT_CONSTATED, **left, resting_orders=None)
    journal.write(NOT_CONSTATED, end | facts(account_ref))
    return journal


def running(journal: Journal, account_ref: str = FIRST) -> Journal:
    journal.start(account_ref)
    return journal


def reading(count: int, at: datetime = READ_AT, account_ref: str = FIRST) -> r.SnapshotRow:
    return r.SnapshotRow(
        account_ref=account_ref,
        captured_at=at,
        data_origin="SIMULATED",
        balance=None,
        equity=None,
        margin=None,
        free_margin=None,
        currency=None,
        margin_mode=None,
        terminal_connected=None,
        trade_allowed=None,
        open_positions=count,
        server_time=None,
    )


def outcome(status: str, command_id: UUID = COMMAND) -> dict[str, Any]:
    return {"command_id": command_id, "reported_at": READ_AT, "status": status, "data_origin": "SIMULATED"}


def opening(*executions: dict[str, Any]) -> dict[str, Any]:
    """Une intention commandée et, s'il y en a une, son issue."""
    return {"intents": (intent_row(),), "commands": (command_row(),), "executions": executions}


def position(**over: Any) -> dict[str, Any]:
    return position_row(**{"opened_at": READ_AT - timedelta(minutes=30), **over})


def closed(**over: Any) -> dict[str, Any]:
    fields = {"position_id": THIRD, "closed_at": READ_AT - timedelta(minutes=1), "exit_price": Decimal("4561")}
    return position(**{**fields, "net_profit": Decimal("0.5"), **over})


def served(
    rows: SimulationRows,
    journal: Journal | None,
    *,
    beat: r.ServiceRow = HEALTHY,
    snapshots: tuple[r.SnapshotRow, ...] = (),
) -> SimulationChainResponse:
    streams: tuple[r.ChainStream, ...] | Exception
    streams = UNAVAILABLE if journal is None else (audit_stream(rows_of(journal.bodies())),)
    repository = FakeRepository(service_rows=(beat,), chain_streams=streams, snapshots=snapshots)
    assembler = Assembler(
        repository,
        FixedClock(NOW),
        lambda: DeclaredAccounts(Availability.NOT_DEPLOYED),
        simulation_reads=Reads(rows),
    )
    return assembler.simulation_chain()


def statuses(response: SimulationChainResponse) -> list[str | None]:
    return [item.status for item in response.positions]


def lost(response: SimulationChainResponse) -> list[dict[str, Any]]:
    assert response.lost_sessions is not None
    return [item.model_dump() for item in response.lost_sessions]


def entry(**over: Any) -> dict[str, Any]:
    return {
        "session_ref": FIRST,
        "standing": "LOST",
        "positions_at_least": None,
        "last_reading_at": None,
        "unsettled_openings": 0,
        "unrecorded_fills": 0,
        "reading_mismatch": False,
        **over,
    }


# --- statut d'une position ----------------------------------------------------------------------------------------


def test_after_a_cut_session_an_unclosed_position_is_lost_not_open(journal: Journal) -> None:
    assert statuses(served(SimulationRows(positions=(position(),)), cut(journal))) == ["LOST"]


def test_a_position_left_after_an_ordinary_end_is_lost_too(journal: Journal) -> None:
    journal.start()
    journal.write(ENDED, end_facts(open_positions=1))
    assert statuses(served(SimulationRows(positions=(position(),)), journal)) == ["LOST"]


def test_guard_a_closed_position_stays_closed_after_the_end(journal: Journal) -> None:
    assert statuses(served(SimulationRows(positions=(closed(),)), cut(journal))) == ["CLOSED"]


def test_guard_the_running_session_with_a_healthy_control_keeps_its_position_open(journal: Journal) -> None:
    assert statuses(served(SimulationRows(positions=(position(),)), running(journal))) == ["OPEN"]


@pytest.mark.parametrize("beat", [SILENT, DEGRADED], ids=["silent", "degraded"])
def test_without_a_written_end_and_a_healthy_control_the_state_is_not_confirmed(
    journal: Journal, beat: r.ServiceRow
) -> None:
    response = served(SimulationRows(positions=(position(),)), running(journal), beat=beat)
    assert statuses(response) == ["UNCONFIRMED"]
    assert lost(response) == [entry(standing="UNCONFIRMED", positions_at_least=1)]


def test_the_beat_of_a_newer_session_confirms_nothing_of_an_older_one_without_end(journal: Journal) -> None:
    running(running(journal, FIRST), SECOND)
    assert statuses(served(SimulationRows(positions=(position(),)), journal)) == ["UNCONFIRMED"]


def test_a_journal_without_any_session_confirms_no_position() -> None:
    assembler = Assembler(
        FakeRepository(service_rows=(HEALTHY,), chain_streams=()),
        FixedClock(NOW),
        lambda: DeclaredAccounts(Availability.NOT_DEPLOYED),
        simulation_reads=Reads(SimulationRows(positions=(position(),))),
    )
    response = assembler.simulation_chain()
    assert statuses(response) == ["UNCONFIRMED"]
    assert lost(response) == [entry(standing="UNCONFIRMED", positions_at_least=1)]


def test_an_unread_journal_confirms_no_position() -> None:
    response = served(SimulationRows(positions=(position(),)), None)
    assert statuses(response) == ["UNCONFIRMED"]
    assert response.lost_sessions is None


# --- ce qui est perdu, au moins -----------------------------------------------------------------------------------


def test_a_lost_session_gives_a_minimum_and_the_date_of_the_last_reading(journal: Journal) -> None:
    rows = SimulationRows(positions=(position(), position(position_id=THIRD)))
    response = served(rows, cut(journal), snapshots=(reading(2),))
    assert lost(response) == [entry(positions_at_least=2, last_reading_at=READ_AT)]


def test_a_reading_counting_more_than_written_raises_the_minimum_and_says_they_disagree(journal: Journal) -> None:
    response = served(SimulationRows(positions=(position(),)), cut(journal), snapshots=(reading(2),))
    assert lost(response) == [entry(positions_at_least=2, last_reading_at=READ_AT, reading_mismatch=True)]


def test_a_reading_older_than_a_written_closing_is_reduced_by_it(journal: Journal) -> None:
    later = closed(closed_at=READ_AT + timedelta(minutes=5))
    response = served(SimulationRows(positions=(position(), later)), cut(journal), snapshots=(reading(3),))
    assert lost(response) == [entry(positions_at_least=2, last_reading_at=READ_AT)]


def test_a_reading_older_than_a_written_opening_is_no_disagreement(journal: Journal) -> None:
    opened = position(opened_at=READ_AT + timedelta(minutes=1))
    response = served(SimulationRows(positions=(opened,)), cut(journal), snapshots=(reading(0),))
    assert lost(response) == [entry(positions_at_least=1, last_reading_at=READ_AT)]


@pytest.mark.parametrize(
    ("counted", "written", "at_least"), [(1, 2, 1), (0, 1, None)], ids=["one-of-two", "none-of-one"]
)
def test_a_newer_reading_counting_less_bounds_the_minimum(
    journal: Journal, counted: int, written: int, at_least: int | None
) -> None:
    """Le relevé s'écrit avant les transactions : une fermeture peut manquer, le minimum ne la dépasse pas."""
    rows = SimulationRows(positions=(position(), position(position_id=THIRD))[:written])
    response = served(rows, cut(journal), snapshots=(reading(counted),))
    assert lost(response) == [entry(positions_at_least=at_least, last_reading_at=READ_AT, reading_mismatch=True)]


def test_an_end_noted_afterwards_is_not_a_reading(journal: Journal) -> None:
    """Constat une demi-heure après le relevé : ni sa date ni son nombre recopié ne remplacent le relevé."""
    later = closed(closed_at=READ_AT + timedelta(minutes=1))
    rows = SimulationRows(positions=(position(), later))
    response = served(rows, cut(journal, counted=2, after=5400), snapshots=(reading(2),))
    assert lost(response) == [entry(positions_at_least=1, last_reading_at=READ_AT)]


def test_an_opening_without_outcome_in_a_cut_session_is_said_without_a_number(journal: Journal) -> None:
    response = served(SimulationRows(**opening()), cut(journal))
    assert lost(response) == [entry(unsettled_openings=1)]


@pytest.mark.parametrize("status", ["SENDING", "UNKNOWN"])
def test_an_uncertain_outcome_is_not_a_settled_one(journal: Journal, status: str) -> None:
    response = served(SimulationRows(**opening(outcome(status))), cut(journal))
    assert lost(response) == [entry(unsettled_openings=1)]


def test_a_fill_after_the_last_reading_counts_as_a_lost_position(journal: Journal) -> None:
    before = READ_AT - timedelta(minutes=1)
    response = served(SimulationRows(**opening(outcome("FILLED"))), cut(journal), snapshots=(reading(0, before),))
    assert lost(response) == [entry(positions_at_least=1, last_reading_at=before, unrecorded_fills=1)]


def test_a_fill_before_a_reading_of_none_is_said_without_a_number(journal: Journal) -> None:
    later = READ_AT + timedelta(minutes=1)
    response = served(SimulationRows(**opening(outcome("FILLED"))), cut(journal), snapshots=(reading(0, later),))
    assert lost(response) == [entry(last_reading_at=later, unrecorded_fills=1)]


def test_guard_a_refused_opening_leaves_nothing_lost(journal: Journal) -> None:
    response = served(SimulationRows(**opening(outcome("REJECTED"))), cut(journal), snapshots=(reading(0),))
    assert statuses(response) == []
    assert lost(response) == []


def test_guard_a_running_session_reports_no_loss_while_its_deal_is_not_written_yet(journal: Journal) -> None:
    response = served(SimulationRows(**opening(outcome("FILLED"))), running(journal))
    assert lost(response) == []


def test_the_minimum_of_an_end_counts_the_positions_the_end_recorded(journal: Journal) -> None:
    journal.start()
    ended = journal.clock.now()
    journal.write(ENDED, end_facts(open_positions=2))
    assert lost(served(SimulationRows(), journal)) == [
        entry(positions_at_least=2, last_reading_at=ended, reading_mismatch=True)
    ]


# --- base coupée ---------------------------------------------------------------------------------------------------


def test_a_cut_database_is_unreachable_not_undeployed() -> None:
    assembler = Assembler(
        FakeRepository(env=UNAVAILABLE),
        FixedClock(NOW),
        lambda: DeclaredAccounts(Availability.NOT_DEPLOYED),
        simulation_reads=Reads(SimulationRows()),
    )
    assert assembler.simulation_chain().availability is Availability.UNAVAILABLE
    assert assembler.incidents().refusals_availability is Availability.UNAVAILABLE


# --- part des limites ----------------------------------------------------------------------------------------------


def consumed(rows: SimulationRows, limit: str, journal: Journal) -> tuple[str | None, Availability]:
    usage_fields: dict[str, Any] = {"limit": limit, "used": None}
    usage = LimitUsageView.model_construct(**usage_fields)
    mandate_fields: dict[str, Any] = {"account_refs": (FIRST,), "simulated_account_refs": (), "limits": (usage,)}
    response_fields: dict[str, Any] = {"mandates": (MandateRiskView.model_construct(**mandate_fields),)}
    context = simulation_chain.SessionContext(
        sessions=read_sessions(journal.audit.events()), control_ok=True, readings={}
    )
    response = simulation_chain.with_consumption(
        RiskResponse.model_construct(**response_fields), rows, Availability.AVAILABLE, NOW.date(), context
    )
    (found,) = response.mandates[0].limits
    return found.used, found.used_availability


def test_lost_positions_are_neither_counted_as_open_nor_as_none(journal: Journal) -> None:
    rows = SimulationRows(positions=(position(),))
    assert consumed(rows, "max_positions", cut(journal)) == (None, Availability.UNKNOWN)


@pytest.mark.parametrize("limit", ["max_positions", "max_trades_per_day"])
def test_an_unwritten_fill_leaves_the_share_unknown_not_zero(journal: Journal, limit: str) -> None:
    rows = SimulationRows(**opening(outcome("FILLED")))
    assert consumed(rows, limit, cut(journal)) == (None, Availability.UNKNOWN)


def test_guard_the_running_session_is_still_counted(journal: Journal) -> None:
    rows = SimulationRows(positions=(position(),))
    assert consumed(rows, "max_positions", running(journal)) == ("1", Availability.AVAILABLE)


def test_guard_a_cut_session_whose_positions_are_all_closed_counts_no_open_one(journal: Journal) -> None:
    rows = SimulationRows(positions=(closed(),))
    assert consumed(rows, "max_positions", cut(journal)) == ("0", Availability.AVAILABLE)
