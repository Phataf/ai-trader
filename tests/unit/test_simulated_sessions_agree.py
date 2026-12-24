"""La lecture des sessions du service simulé et sa copie pour l'écran disent la même chose.

``traderia.core.simulated_sessions`` recopie ``read_sessions`` de ``traderia.control_service.simulated_session`` pour
que l'API puisse l'importer. Les deux reçoivent les mêmes événements d'audit : mêmes sessions, mêmes refus avec les
mêmes messages, sans cause rattachée. Une règle changée d'un seul côté échoue ici.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from traderia.control_service import simulated_session as service
from traderia.core import simulated_sessions as screen
from traderia.core.contracts import AuditEvent
from traderia.core.ports import FixedClock
from traderia.storage.audit import AuditLog

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 24, 13, 0, tzinfo=UTC)
FIRST, SECOND = "sim-s01", "sim-s02"

Step = tuple[str, Mapping[str, Any]]


def _facts(account_ref: str = FIRST, **over: Any) -> dict[str, Any]:
    return {"account_ref": account_ref, "data_origin": "SIMULATED", **over}


def _start(account_ref: str = FIRST, **over: Any) -> Step:
    return screen.STARTED, _facts(account_ref, **{"key_id": "sim-signer", "guardian": "NOT_ASKED", **over})


def _stop(account_ref: str = FIRST, positions: Any = None) -> Step:
    return screen.STOP_REQUESTED, _facts(account_ref, positions=[] if positions is None else positions)


def _end_payload(account_ref: str, kind: str, **over: Any) -> dict[str, Any]:
    end = {
        "kind": kind,
        "limits": [],
        "limits_touched": [],
        "ledger_seq": 4,
        "open_positions": 0,
        "resting_orders": 0,
        "unsettled_commands": 0,
    }
    return _facts(account_ref, **{**end, **over})


def _ended(account_ref: str = FIRST, kind: str = "ORDINARY", **over: Any) -> Step:
    return screen.ENDED, _end_payload(account_ref, kind, **over)


def _lost(account_ref: str = FIRST, kind: str = "NOT_CONSTATED", **over: Any) -> Step:
    return screen.NOT_CONSTATED, _end_payload(account_ref, kind, **over)


def _without(step: Step, key: str) -> Step:
    action, payload = step
    return action, {name: value for name, value in payload.items() if name != key}


READ: dict[str, list[Step]] = {
    "nothing": [],
    "other-events-only": [("order.sent", {"note": "x"}), ("simulation.other", {"note": "y"})],
    "started": [_start()],
    "stop-asked": [_start(), _stop(positions=[7, 8])],
    "ordinary": [_start(), _stop(), _ended()],
    "ended-without-a-stop": [_start(), _ended()],
    "on-limit": [_start(), _stop(), _ended(kind="ON_LIMIT", limits=["risk.loss_budget", "risk.open_risk"])],
    "limits-not-texts": [_start(), _ended(kind="ON_LIMIT", limits=[1, True])],
    "not-constated-unread": [
        _start(),
        _lost(ledger_seq=None, open_positions=None, resting_orders=None, unsettled_commands=None),
    ],
    "not-constated-twice": [_start(), _lost(open_positions=1), _lost(open_positions=2)],
    "ended-then-contradicted": [_start(), _ended(), _lost(open_positions=1)],
    "stop-then-lost": [_start(), _stop(positions=[7]), _lost()],
    "two-sessions-interleaved": [_start(SECOND), _start(FIRST), _ended(FIRST), _stop(SECOND)],
    "extra-fields-ignored": [_start(extra="z"), _ended(extra=[1])],
    "account-as-number": [(screen.STARTED, {"account_ref": 7, "key_id": "sim-signer"})],
    "key-as-number": [_start(key_id=1)],
    "touched-unknown": [_start(), _lost(limits_touched=None)],
    "touched-none": [_start(), _ended(limits_touched=[])],
    "touched-then-lifted": [_start(), _ended(limits=[], limits_touched=["risk.loss_pause"])],
    "touched-order-kept": [_start(), _ended(limits_touched=["risk.open_risk", "risk.loss_budget"])],
    "active-not-among-touched": [_start(), _ended(kind="ON_LIMIT", limits=["risk.loss_budget"], limits_touched=[])],
}

REFUSED: dict[str, list[Step]] = {
    "no-account": [_without(_start(), "account_ref")],
    "start-without-key": [_without(_start(), "key_id")],
    "start-with-empty-key": [_start(key_id="")],
    "two-starts": [_start(), _start()],
    "stop-before-start": [_stop()],
    "end-before-start": [_ended()],
    "end-of-another-account": [_start(), _ended(SECOND)],
    "unknown-before-start": [("simulation_session.other", _facts())],
    "unknown-after-start": [_start(), ("simulation_session.other", _facts())],
    "two-stops": [_start(), _stop(), _stop()],
    "stop-after-end": [_start(), _ended(), _stop()],
    "stop-without-positions": [_start(), _without(_stop(), "positions")],
    "positions-not-a-list": [_start(), _stop(positions="7")],
    "position-as-text": [_start(), _stop(positions=["7"])],
    "position-as-flag": [_start(), _stop(positions=[True])],
    "two-ends": [_start(), _ended(), _ended()],
    "end-after-lost": [_start(), _lost(), _ended()],
    "no-kind": [_start(), _without(_ended(), "kind")],
    "unknown-kind": [_start(), _ended(kind="FINE")],
    "ordinary-said-lost": [_start(), _lost(kind="ORDINARY")],
    "lost-said-ordinary": [_start(), _ended(kind="NOT_CONSTATED")],
    "no-limits": [_start(), _without(_ended(), "limits")],
    "limits-not-a-list": [_start(), _ended(limits="risk.loss_budget")],
    "no-touched": [_start(), _without(_ended(), "limits_touched")],
    "no-touched-on-a-lost-end": [_start(), _without(_lost(), "limits_touched")],
    "touched-not-a-list": [_start(), _ended(limits_touched="risk.loss_budget")],
    "touched-as-flag": [_start(), _ended(limits_touched=False)],
    "touched-with-a-number": [_start(), _ended(limits_touched=["risk.open_risk", 1])],
    "touched-with-a-null": [_start(), _ended(limits_touched=[None])],
    "no-ledger-seq": [_start(), _without(_ended(), "ledger_seq")],
    "no-open-positions": [_start(), _without(_ended(), "open_positions")],
    "no-resting-orders": [_start(), _without(_ended(), "resting_orders")],
    "no-unsettled-commands": [_start(), _without(_ended(), "unsettled_commands")],
    "count-as-flag": [_start(), _ended(open_positions=False)],
    "count-as-text": [_start(), _ended(ledger_seq="4")],
    "one-bad-event-refuses-all": [_start(), _ended(), _start(SECOND), _without(_stop(SECOND), "positions")],
}


def _events(path: Path, steps: Sequence[Step]) -> tuple[AuditEvent, ...]:
    clock = FixedClock(NOW)
    audit = AuditLog(path, clock, actor="control")
    for action, payload in steps:
        audit.record("SYSTEM", action, subject_id=FIRST, payload=payload)
        clock.advance(60)
    return tuple(audit.events())


def _outcome(module: Any, events: Sequence[AuditEvent]) -> tuple[Any, ...]:
    try:
        sessions = module.read_sessions(events)
    except module.SessionJournalError as error:
        return "refused", str(error), error.__cause__, error.__context__
    return "read", [asdict(session) for session in sessions]


def test_the_two_readings_name_the_same_events_and_ends() -> None:
    for name in ("STARTED", "STOP_REQUESTED", "ENDED", "NOT_CONSTATED"):
        assert getattr(screen, name) == getattr(service, name)
    assert [kind.value for kind in screen.EndKind] == [kind.value for kind in service.EndKind]


@pytest.mark.parametrize("case", READ)
def test_the_two_readings_give_the_same_sessions(case: str, tmp_path: Path) -> None:
    events = _events(tmp_path / "audit.jsonl", READ[case])
    seen = _outcome(screen, events)
    assert seen == _outcome(service, events)
    assert seen[0] == "read"


@pytest.mark.parametrize("case", REFUSED)
def test_the_two_readings_refuse_alike(case: str, tmp_path: Path) -> None:
    events = _events(tmp_path / "audit.jsonl", REFUSED[case])
    seen = _outcome(screen, events)
    assert seen == _outcome(service, events)
    assert seen[0] == "refused"
    assert seen[2:] == (None, None)


def test_what_the_service_writes_is_read_alike(tmp_path: Path) -> None:
    """Écrit par le journal du service lui-même : une fin ordinaire, une sur limite, une non constatée."""
    clock = FixedClock(NOW)
    audit = AuditLog(tmp_path / "audit.jsonl", clock, actor="control")
    journal = service.SessionJournal(audit)
    for account_ref, limits, touched, left in (
        ("sim-s01", (), ("risk.ledger.loss_pause",), 0),
        ("sim-s02", ("risk.ledger.loss_budget",), ("risk.ledger.loss_budget",), 0),
        ("sim-s03", (), None, None),
    ):
        journal.started(account_ref, key_id="sim-signer")
        clock.advance(60)
        journal.stop_requested(account_ref, positions=(7,))
        clock.advance(60)
        journal.ended(
            account_ref,
            service.end_of_session(
                at=clock.now(),
                limits=limits,
                limits_touched=touched,
                ledger_seq=4,
                open_positions=left,
                resting_orders=0,
                unsettled_commands=0,
            ),
        )
        clock.advance(60)
    events = tuple(audit.events())
    seen = _outcome(screen, events)
    assert seen == _outcome(service, events)
    assert [str(session["end"]["kind"]) for session in seen[1]] == ["ORDINARY", "ON_LIMIT", "NOT_CONSTATED"]
    assert [session["end"]["limits_touched"] for session in seen[1]] == [
        ("risk.ledger.loss_pause",),
        ("risk.ledger.loss_budget",),
        None,
    ]
