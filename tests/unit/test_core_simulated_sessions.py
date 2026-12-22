"""Lecture commune des sessions du service de contrôle simulé : ce qu'un journal d'audit dit, et ce qu'il refuse.

Règles copiées de ``traderia.control_service.simulated_session`` : une session n'est finie que par un événement de fin
lu ; tout événement de session inconnu, incomplet ou hors d'ordre refuse la lecture entière.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from traderia.core.ports import FixedClock
from traderia.core.simulated_sessions import (
    ENDED,
    NOT_CONSTATED,
    STARTED,
    STOP_REQUESTED,
    EndKind,
    Session,
    SessionEnd,
    SessionJournalError,
    read_sessions,
)
from traderia.storage.audit import AuditLog

pytestmark = pytest.mark.unit

BEGIN = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
FIRST = "sim-s01"


def end_facts(ending: EndKind = EndKind.ORDINARY, **over: Any) -> dict[str, Any]:
    facts: dict[str, Any] = {
        "kind": ending.value,
        "limits": [],
        "limits_touched": [],
        "ledger_seq": 3,
        "open_positions": 0,
        "resting_orders": 0,
        "unsettled_commands": 0,
    }
    return {**facts, **over}


class Written:
    """Journal d'audit réel, sur un fichier jetable."""

    def __init__(self, path: Path) -> None:
        self.clock = FixedClock(BEGIN)
        self.audit = AuditLog(path, self.clock, actor="control")

    def write(self, action: str, account_ref: str = FIRST, **facts: Any) -> None:
        payload = {"account_ref": account_ref, **facts}
        self.audit.record("SYSTEM", action, subject_id=account_ref, payload=payload)

    def start(self, account_ref: str = FIRST) -> None:
        self.write(STARTED, account_ref, key_id="sim-key-1")

    def read(self) -> tuple[Session, ...]:
        return read_sessions(self.audit.events())


@pytest.fixture
def written(tmp_path: Path) -> Written:
    return Written(tmp_path / "audit.jsonl")


def test_the_action_names_are_those_the_service_writes() -> None:
    assert (STARTED, STOP_REQUESTED, ENDED, NOT_CONSTATED) == (
        "simulation_session.started",
        "simulation_session.stop_requested",
        "simulation_session.ended",
        "simulation_session.not_constated",
    )


def test_a_whole_session_is_read_back(written: Written) -> None:
    written.start()
    written.clock.advance(3600)
    asked = written.clock.now()
    written.write(STOP_REQUESTED, positions=[7, 8])
    written.clock.advance(60)
    touched = ["risk.ledger.loss_budget", "risk.ledger.open_risk"]
    written.write(ENDED, **end_facts(EndKind.ON_LIMIT, limits=["risk.ledger.loss_budget"], limits_touched=touched))
    finished = SessionEnd(
        kind=EndKind.ON_LIMIT,
        at=written.clock.now(),
        limits=("risk.ledger.loss_budget",),
        limits_touched=("risk.ledger.loss_budget", "risk.ledger.open_risk"),
        ledger_seq=3,
        open_positions=0,
        resting_orders=0,
        unsettled_commands=0,
    )
    assert written.read() == (
        Session(account_ref=FIRST, started_at=BEGIN, stop_requested_at=asked, closing=(7, 8), end=finished),
    )


def test_a_session_without_an_end_event_has_no_end(written: Written) -> None:
    written.start()
    [read] = written.read()
    assert (read.end, read.stop_requested_at, read.closing) == (None, None, ())


def test_sessions_keep_the_order_of_their_start(written: Written) -> None:
    written.start()
    written.start("sim-s02")
    written.write(ENDED, **end_facts())
    assert [read.account_ref for read in written.read()] == [FIRST, "sim-s02"]


def test_an_unread_count_stays_unknown(written: Written) -> None:
    written.start()
    written.write(NOT_CONSTATED, **end_facts(EndKind.NOT_CONSTATED, open_positions=None, ledger_seq=None))
    [read] = written.read()
    assert read.end is not None
    assert (read.end.open_positions, read.end.ledger_seq) == (None, None)


def test_an_end_recorded_later_as_not_constated_replaces_the_first_one(written: Written) -> None:
    written.start()
    written.write(ENDED, **end_facts())
    written.clock.advance(60)
    written.write(NOT_CONSTATED, **end_facts(EndKind.NOT_CONSTATED, open_positions=None))
    [read] = written.read()
    assert read.end is not None
    assert (read.end.kind, read.end.at) == (EndKind.NOT_CONSTATED, written.clock.now())


def test_a_limit_lifted_before_the_end_stays_among_those_touched(written: Written) -> None:
    """La nature de la fin ne dépend que des limites encore actives."""
    written.start()
    written.write(ENDED, **end_facts(limits_touched=["risk.ledger.loss_pause"]))
    [read] = written.read()
    assert read.end is not None
    assert (read.end.kind, read.end.limits, read.end.limits_touched) == (
        EndKind.ORDINARY,
        (),
        ("risk.ledger.loss_pause",),
    )


def test_limits_touched_that_are_not_known_stay_unknown_not_empty(written: Written) -> None:
    written.start()
    written.write(NOT_CONSTATED, **end_facts(EndKind.NOT_CONSTATED, limits_touched=None, ledger_seq=None))
    [read] = written.read()
    assert read.end is not None
    assert read.end.limits_touched is None


def test_other_audit_events_are_ignored(written: Written) -> None:
    written.audit.record("ORDER", "order_command.issued", payload={"command_id": "x"})
    assert written.read() == ()


Step = Callable[[Written], None]


def start(written: Written) -> None:
    written.start()


def stop(written: Written) -> None:
    written.write(STOP_REQUESTED, positions=[])


def ordinary_end(written: Written) -> None:
    written.write(ENDED, **end_facts())


def unconstated_end(written: Written) -> None:
    written.write(NOT_CONSTATED, **end_facts(EndKind.NOT_CONSTATED))


INCONSISTENT: list[tuple[str, tuple[Step, ...]]] = [
    ("end without start", (ordinary_end,)),
    ("stop without start", (stop,)),
    ("two starts", (start, start)),
    ("two ends", (start, ordinary_end, ordinary_end)),
    ("end after not constated", (start, unconstated_end, ordinary_end)),
    ("stop after end", (start, ordinary_end, stop)),
    ("two stops", (start, stop, stop)),
]

MALFORMED: list[tuple[str, str, dict[str, Any]]] = [
    ("unknown action", "simulation_session.finie", {}),
    ("start without key", STARTED, {}),
    ("start with an empty key", STARTED, {"key_id": ""}),
    ("stop without positions", STOP_REQUESTED, {}),
    ("positions not a list", STOP_REQUESTED, {"positions": "7"}),
    ("position not an integer", STOP_REQUESTED, {"positions": ["7"]}),
    ("end without kind", ENDED, {"limits": [], "limits_touched": []}),
    ("limits touched missing", ENDED, {k: v for k, v in end_facts().items() if k != "limits_touched"}),
    ("limits touched not a list", ENDED, end_facts(limits_touched="risk.ledger.loss_budget")),
    ("limits touched as a flag", ENDED, end_facts(limits_touched=False)),
    ("limits touched with a number", ENDED, end_facts(limits_touched=["risk.ledger.open_risk", 1])),
    (
        "limits touched missing, not constated",
        NOT_CONSTATED,
        {k: v for k, v in end_facts(EndKind.NOT_CONSTATED).items() if k != "limits_touched"},
    ),
    ("unknown end kind", ENDED, end_facts(kind="FINIE")),
    ("limits not a list", ENDED, end_facts(limits="risk.ledger.loss_budget")),
    ("not constated written as ended", ENDED, end_facts(EndKind.NOT_CONSTATED)),
    ("ordinary written as not constated", NOT_CONSTATED, end_facts()),
    ("count not an integer", ENDED, end_facts(open_positions="0")),
    ("count as a boolean", ENDED, end_facts(open_positions=False)),
    ("count missing", ENDED, {"kind": "ORDINARY", "limits": [], "limits_touched": [], "ledger_seq": 1}),
]


@pytest.mark.parametrize("steps", [case[1] for case in INCONSISTENT], ids=[case[0] for case in INCONSISTENT])
def test_an_inconsistent_session_journal_is_refused(written: Written, steps: tuple[Step, ...]) -> None:
    for step in steps:
        step(written)
    with pytest.raises(SessionJournalError):
        written.read()


@pytest.mark.parametrize(("action", "facts"), [case[1:] for case in MALFORMED], ids=[case[0] for case in MALFORMED])
def test_an_unreadable_session_event_is_refused(written: Written, action: str, facts: dict[str, Any]) -> None:
    if action != STARTED:
        written.start()
    written.write(action, **facts)
    with pytest.raises(SessionJournalError):
        written.read()


def test_an_event_without_account_is_refused(written: Written) -> None:
    written.audit.record("SYSTEM", STARTED, payload={"key_id": "sim-key-1"})
    with pytest.raises(SessionJournalError):
        written.read()


def test_a_refusal_names_the_rank_and_quotes_nothing(written: Written) -> None:
    written.start()
    written.write(ENDED, **end_facts(kind="TEXTE_INATTENDU"))
    with pytest.raises(SessionJournalError) as refused:
        written.read()
    assert "rang 1" in str(refused.value)
    assert "TEXTE_INATTENDU" not in str(refused.value)
    assert refused.value.__cause__ is None
    assert refused.value.__context__ is None
