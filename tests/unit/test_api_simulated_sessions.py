"""Sessions du service simulé à l'écran : lues dans le journal ``services.audit`` d'une base ``SIMULATION``.

Aucune session n'est dite finie sans un événement de fin lu ; un journal rompu, trop long, retenu ou illisible ne donne
aucune session et dit pourquoi ; une base qui n'est pas de simulation n'est pas lue.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.unit.test_api_read import NOW, FakeRepository, assembler
from traderia.api import read as r
from traderia.api.app import API_PREFIX, create_app
from traderia.api.schemas import Availability, ServiceSessionsResponse, SessionJournalProblem
from traderia.core.contracts.events import AuditCategory
from traderia.core.ports import FixedClock
from traderia.core.simulated_sessions import ENDED, NOT_CONSTATED, STARTED, STOP_REQUESTED, EndKind
from traderia.storage.audit import AuditLog
from traderia.storage.chained_log import GENESIS, record_hash

pytestmark = pytest.mark.unit

FIRST = "sim-s01"
SIGNER = "sim-signer-of-the-mandate"


def facts(account_ref: str = FIRST, **over: Any) -> dict[str, Any]:
    return {"account_ref": account_ref, "data_origin": "SIMULATED", **over}


def end_facts(ending: EndKind = EndKind.ORDINARY, **over: Any) -> dict[str, Any]:
    end: dict[str, Any] = {
        "kind": ending.value,
        "limits": [],
        "limits_touched": [],
        "ledger_seq": 4,
        "open_positions": 0,
        "resting_orders": 0,
        "unsettled_commands": 0,
    }
    return facts(**{**end, **over})


class Journal:
    """Événements d'audit réels, écrits sur un fichier jetable puis rendus comme des lignes de la base."""

    def __init__(self, path: Path) -> None:
        self.clock = FixedClock(NOW - timedelta(hours=2))
        self.audit = AuditLog(path, self.clock, actor="control")

    def write(
        self, action: str, payload: Mapping[str, Any], *, category: AuditCategory = "SYSTEM", subject: str | None = None
    ) -> None:
        subject_id = str(payload.get("account_ref")) if subject is None else subject
        self.audit.record(category, action, subject_id=subject_id, payload=payload)
        self.clock.advance(60)

    def start(self, account_ref: str = FIRST) -> None:
        self.write(STARTED, facts(account_ref, key_id=SIGNER, guardian="NOT_ASKED"))

    def bodies(self) -> list[dict[str, Any]]:
        return [event.model_dump(mode="json") for event in self.audit.events()]


@pytest.fixture
def journal(tmp_path: Path) -> Journal:
    return Journal(tmp_path / "audit.jsonl")


def rows_of(bodies: Sequence[dict[str, Any]]) -> tuple[r.ChainRow, ...]:
    rows: list[r.ChainRow] = []
    prev = GENESIS
    for seq, body in enumerate(bodies):
        digest = record_hash(seq, prev, body)
        rows.append(r.ChainRow(seq, prev, digest, json.dumps(body), NOW))
        prev = digest
    return tuple(rows)


def audit_stream(rows: tuple[r.ChainRow, ...], count: int | None = None) -> r.ChainStream:
    return r.ChainStream("audit_events", "services.audit", len(rows) if count is None else count, rows, NOW)


def read(*streams: r.ChainStream) -> ServiceSessionsResponse:
    return assembler(FakeRepository(chain_streams=streams)).service_sessions()


def read_journal(journal: Journal) -> ServiceSessionsResponse:
    return read(audit_stream(rows_of(journal.bodies())))


def refused(response: ServiceSessionsResponse) -> SessionJournalProblem | None:
    assert response.sessions == ()
    assert response.availability is Availability.UNKNOWN
    return response.problem


def test_a_finished_session_shows_its_instants_its_end_and_its_limits(journal: Journal) -> None:
    started = journal.clock.now()
    journal.start()
    asked = journal.clock.now()
    journal.write(STOP_REQUESTED, facts(positions=[7]))
    ended = journal.clock.now()
    touched = ["risk.ledger.loss_budget", "risk.ledger.loss_pause"]
    journal.write(ENDED, end_facts(EndKind.ON_LIMIT, limits=["risk.ledger.loss_budget"], limits_touched=touched))
    response = read_journal(journal)
    assert (response.availability, response.problem) == (Availability.AVAILABLE, None)
    assert response.source.name == "tia.audit_events"
    assert response.source.data_origin == "SIMULATED"
    [session] = response.sessions
    assert session.model_dump() == {
        "account_ref": FIRST,
        "data_origin": "SIMULATED",
        "started_at": started,
        "stop_requested_at": asked,
        "ended_at": ended,
        "end_kind": EndKind.ON_LIMIT,
        "limits": ("risk.ledger.loss_budget",),
        "limits_touched": ("risk.ledger.loss_budget", "risk.ledger.loss_pause"),
    }


def test_nothing_of_the_event_beyond_the_shown_fields_is_served(journal: Journal) -> None:
    journal.start()
    journal.write(STOP_REQUESTED, facts(positions=[987654]))
    text = read_journal(journal).model_dump_json()
    assert SIGNER not in text
    assert "987654" not in text
    assert "NOT_ASKED" not in text


def test_a_session_without_an_end_is_never_shown_as_finished(journal: Journal) -> None:
    journal.start()
    [session] = read_journal(journal).sessions
    assert (session.end_kind, session.ended_at, session.limits, session.stop_requested_at) == (None, None, None, None)


def test_limits_of_an_end_without_a_read_register_are_unknown_not_empty(journal: Journal) -> None:
    journal.start()
    journal.write(NOT_CONSTATED, end_facts(EndKind.NOT_CONSTATED, ledger_seq=None))
    [session] = read_journal(journal).sessions
    assert (session.end_kind, session.limits) == (EndKind.NOT_CONSTATED, None)


def test_an_ordinary_end_has_no_limit(journal: Journal) -> None:
    journal.start()
    journal.write(ENDED, end_facts())
    [session] = read_journal(journal).sessions
    assert (session.end_kind, session.limits) == (EndKind.ORDINARY, ())


def test_an_end_not_constated_that_holds_no_limit_leaves_them_unknown(journal: Journal) -> None:
    """Le service écrit une liste vide quand il n'a pas lu les limites, même avec le numéro du registre."""
    journal.start()
    journal.write(NOT_CONSTATED, end_facts(EndKind.NOT_CONSTATED, open_positions=1))
    [session] = read_journal(journal).sessions
    assert (session.end_kind, session.limits) == (EndKind.NOT_CONSTATED, None)


def test_an_end_not_constated_still_shows_the_limits_it_holds(journal: Journal) -> None:
    held = ["risk.ledger.loss_budget"]
    journal.start()
    journal.write(NOT_CONSTATED, end_facts(EndKind.NOT_CONSTATED, open_positions=1, limits=held))
    [session] = read_journal(journal).sessions
    assert (session.end_kind, session.limits) == (EndKind.NOT_CONSTATED, ("risk.ledger.loss_budget",))


def test_an_end_without_a_register_number_never_says_it_has_no_limit(journal: Journal) -> None:
    journal.start()
    journal.write(ENDED, end_facts(ledger_seq=None))
    [session] = read_journal(journal).sessions
    assert session.limits is None


def test_a_session_without_an_end_has_no_limits_touched_to_show(journal: Journal) -> None:
    journal.start()
    [session] = read_journal(journal).sessions
    assert session.limits_touched is None


@pytest.mark.parametrize(
    ("written", "shown"), [(None, None), ([], ()), (["risk.ledger.open_risk"], ("risk.ledger.open_risk",))]
)
def test_limits_touched_are_shown_as_written_unknown_apart_from_none(
    journal: Journal, written: list[str] | None, shown: tuple[str, ...] | None
) -> None:
    journal.start()
    journal.write(NOT_CONSTATED, end_facts(EndKind.NOT_CONSTATED, ledger_seq=None, limits_touched=written))
    [session] = read_journal(journal).sessions
    assert (session.limits, session.limits_touched) == (None, shown)


def test_a_read_journal_without_any_session_is_available_and_empty(journal: Journal) -> None:
    journal.write("order_command.issued", {"command_id": "x"}, category="ORDER", subject="x")
    for response in (read_journal(journal), read()):
        assert (response.availability, response.problem, response.sessions) == (Availability.AVAILABLE, None, ())


def test_only_the_services_audit_stream_of_the_audit_table_is_read(journal: Journal) -> None:
    journal.start()
    rows = rows_of(journal.bodies())
    other_stream = r.ChainStream("audit_events", "control.test", len(rows), rows, NOW)
    other_table = r.ChainStream("checkpoint_log", "services.audit", len(rows), rows, NOW)
    assert read(other_stream, other_table).sessions == ()


def test_a_broken_chain_gives_no_session(journal: Journal) -> None:
    journal.start()
    journal.write(ENDED, end_facts())
    rows = rows_of(journal.bodies())
    assert refused(read(audit_stream(rows[1:], count=len(rows)))) is SessionJournalProblem.BROKEN
    assert refused(read(audit_stream(rows[:1], count=len(rows)))) is SessionJournalProblem.BROKEN


def test_a_broken_event_chain_gives_no_session(journal: Journal) -> None:
    journal.start()
    journal.write(ENDED, end_facts())
    first, last = journal.bodies()
    edited = {**first, "occurred_at": last["occurred_at"]}
    for bodies in ([edited, last], [first, {**last, "prev_hash": GENESIS}], [last]):
        assert refused(read(audit_stream(rows_of(bodies)))) is SessionJournalProblem.BROKEN


def test_a_journal_too_long_to_verify_gives_no_session() -> None:
    long_stream = r.ChainStream("audit_events", "services.audit", 20_001, None, NOW)
    assert refused(read(long_stream)) is SessionJournalProblem.TOO_LONG


def test_a_withheld_body_gives_no_session(journal: Journal) -> None:
    journal.start()
    [row] = rows_of(journal.bodies())
    withheld = r.ChainRow(row.seq, row.prev_hash, row.hash, None, NOW)
    assert refused(read(audit_stream((withheld,)))) is SessionJournalProblem.WITHHELD


def test_a_body_that_is_not_an_audit_event_gives_no_session() -> None:
    assert refused(read(audit_stream(rows_of([{"kind": "other"}])))) is SessionJournalProblem.UNREADABLE


@pytest.mark.parametrize(
    ("action", "payload", "category", "subject"),
    [
        ("simulation_session.finie", facts(), "SYSTEM", None),
        (ENDED, end_facts(kind="FINIE"), "SYSTEM", None),
        (ENDED, end_facts(), "ORDER", None),
        (ENDED, end_facts(data_origin="XM_REAL"), "SYSTEM", None),
        (ENDED, {key: value for key, value in end_facts().items() if key != "data_origin"}, "SYSTEM", None),
        (ENDED, end_facts(), "SYSTEM", "sim-s02"),
        (ENDED, end_facts(limits=["Texte libre : compte 1234"]), "SYSTEM", None),
        (ENDED, end_facts(limits_touched=["Texte libre : compte 1234"]), "SYSTEM", None),
        (ENDED, end_facts(limits_touched="risk.ledger.loss_budget"), "SYSTEM", None),
        (ENDED, {key: value for key, value in end_facts().items() if key != "limits_touched"}, "SYSTEM", None),
    ],
    ids=[
        "unknown action",
        "unknown kind",
        "category",
        "origin",
        "no origin",
        "subject",
        "limit name",
        "touched limit name",
        "touched not a list",
        "touched missing",
    ],
)
def test_an_unreadable_session_event_gives_no_session(
    journal: Journal, action: str, payload: Mapping[str, Any], category: AuditCategory, subject: str | None
) -> None:
    journal.start()
    journal.write(action, payload, category=category, subject=subject)
    assert refused(read_journal(journal)) is SessionJournalProblem.UNREADABLE


def test_an_account_outside_the_simulated_range_gives_no_session(journal: Journal) -> None:
    journal.start("xm-compte-1")
    response = read_journal(journal)
    assert refused(response) is SessionJournalProblem.UNREADABLE
    assert "xm-compte-1" not in response.model_dump_json()


@pytest.mark.parametrize(
    ("failure", "availability"),
    [
        (r.NotDeployedError("not_deployed", "42P01"), Availability.NOT_DEPLOYED),
        (r.ReadUnavailableError("OperationalError", "08006"), Availability.UNAVAILABLE),
    ],
    ids=["not deployed", "unavailable"],
)
def test_a_failed_read_says_so_without_any_session(failure: Exception, availability: Availability) -> None:
    response = assembler(FakeRepository(chain_streams=failure)).service_sessions()
    assert (response.availability, response.problem, response.sessions) == (availability, None, ())


@pytest.mark.parametrize(
    ("environment", "availability"),
    [
        (r.EnvironmentRow("OPERATIONAL", NOW), Availability.NOT_DEPLOYED),
        (None, Availability.NOT_DEPLOYED),
        (r.EnvironmentRow("AUTRE", NOW), Availability.UNKNOWN),
        (r.ReadUnavailableError("OperationalError", "08006"), Availability.UNAVAILABLE),
    ],
    ids=["operational", "undeclared", "unknown", "unreadable"],
)
def test_a_base_that_is_not_a_simulation_is_not_read(
    environment: r.EnvironmentRow | Exception | None, availability: Availability
) -> None:
    never = AssertionError("journal lu hors d'une base de simulation")
    response = assembler(FakeRepository(env=environment, chain_streams=never)).service_sessions()
    assert (response.availability, response.problem, response.sessions) == (availability, None, ())


def test_the_route_serves_the_sessions(journal: Journal) -> None:
    journal.start()
    repo = FakeRepository(chain_streams=[audit_stream(rows_of(journal.bodies()))])
    client = TestClient(create_app(assembler(repo)), base_url="http://127.0.0.1:8766")
    body = client.get(f"{API_PREFIX}/service-sessions").json()
    assert [session["account_ref"] for session in body["sessions"]] == [FIRST]
