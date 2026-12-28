"""La fin d'un arrêt demandé, et la reprise : quand le silence du service est normal, et quand il ne l'est plus."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.test_notify_durable import REF, ServiceLog, overdue
from traderia.notify.exit_alert_reader import ExitAlertReader
from traderia.notify.incidents import Nature

pytestmark = pytest.mark.unit

ENDED = "xm_loop.ended"
BACK = ("xm_service.starting", "xm_service.started", "xm_loop.state", "exit_alert.watching")
QUIET = {"overdue_count": 0, "book_read": True, "exits_decided": True}


def write(log: ServiceLog, event: str, account_ref: object = REF, **fields: object) -> None:
    with log.path.open("ab") as handle:
        handle.write(json.dumps({"event": event, "account_ref": account_ref, **fields}).encode() + b"\n")


@pytest.fixture
def log(tmp_path: Path) -> ServiceLog:
    """Un service qui tourne et dont tout va bien."""
    log = ServiceLog(tmp_path)
    log.watching()
    assert log.natures() == set()
    return log


def after(log: ServiceLog, seconds: float) -> set[Nature]:
    log.ticks.now += seconds
    return log.natures()


def test_a_finished_stop_makes_silence_normal(log: ServiceLog) -> None:
    write(log, ENDED, kind="FLAT")
    assert log.natures() == set()
    assert after(log, 3600) == set()


def test_a_finished_stop_with_positions_is_told_without_urgency(log: ServiceLog) -> None:
    write(log, ENDED, kind="POSITIONS_LEFT")
    assert after(log, 3600) == {Nature.STOPPED_WITH_POSITIONS}
    (left,) = log.reader.open()
    assert not left.urgent and "stop" in left.text() and "ALERTE" not in left.text() and "terminé" not in left.text()


@pytest.mark.parametrize("fields", [{}, {"kind": "HALTED"}, {"kind": "flat"}, {"kind": None}, {"kind": ["FLAT"]}])
def test_an_end_of_unknown_kind_suspends_nothing(log: ServiceLog, fields: dict[str, object]) -> None:
    write(log, ENDED, **fields)
    assert after(log, 179) == set()
    assert after(log, 1) == {Nature.SERVICE_SILENT}


def test_a_halt_is_not_an_end(log: ServiceLog) -> None:
    write(log, "xm_loop.halted", kind="FLAT")
    assert after(log, 180) == {Nature.SERVICE_SILENT}


@pytest.mark.parametrize("kind", ["FLAT", "POSITIONS_LEFT"])
@pytest.mark.parametrize("event", BACK)
def test_a_service_started_again_then_frozen_is_told(log: ServiceLog, event: str, kind: str) -> None:
    write(log, ENDED, kind=kind)
    after(log, 3600)
    write(log, event, **QUIET)
    assert log.natures() == set()  # les 180 secondes partent d'ici, et « positions ouvertes » a fini
    assert after(log, 179) == set()
    assert after(log, 1) == {Nature.SERVICE_SILENT}


@pytest.mark.parametrize("event", ["xm_service.starting", "xm_service.started", "xm_loop.state"])
def test_a_running_loop_that_only_says_its_state_is_silent(log: ServiceLog, event: str) -> None:
    for _ in range(3):
        write(log, event)
        after(log, 60)
    assert log.natures() == {Nature.SERVICE_SILENT}


@pytest.mark.parametrize("kind", ["FLAT", "POSITIONS_LEFT"])
def test_an_end_closes_no_incident(log: ServiceLog, kind: str) -> None:
    overdue(log)
    log.watching(overdue=1, decided=False)
    before = log.natures()
    assert before == {Nature.EXIT_WAITING, Nature.EXITS_NOT_DECIDED}
    write(log, ENDED, kind=kind)
    assert log.natures() >= before


def test_the_last_line_of_one_reading_wins(log: ServiceLog) -> None:
    write(log, ENDED, kind="POSITIONS_LEFT")
    write(log, "xm_service.started")
    assert log.natures() == set()
    assert after(log, 180) == {Nature.SERVICE_SILENT}
    write(log, "exit_alert.watching", **QUIET)
    write(log, ENDED, kind="FLAT")
    assert after(log, 3600) == set()


@pytest.mark.parametrize("account_ref", ["un-autre", None])
def test_the_end_of_another_account_changes_nothing(log: ServiceLog, account_ref: object) -> None:
    write(log, ENDED, account_ref, kind="FLAT")
    assert after(log, 180) == {Nature.SERVICE_SILENT}


@pytest.mark.parametrize("account_ref", ["un-autre", None])
def test_the_return_of_another_account_changes_nothing(log: ServiceLog, account_ref: object) -> None:
    write(log, ENDED, kind="FLAT")
    write(log, "xm_service.started", account_ref)
    assert after(log, 3600) == set()


def test_a_reader_started_after_the_end_stays_quiet(log: ServiceLog) -> None:
    write(log, ENDED, kind="FLAT")
    log.reader = ExitAlertReader(log.path, account_ref=REF, monotonic=log.ticks)
    assert log.natures() == set()
    assert after(log, 3600) == set()


def test_a_watcher_started_again_counts_from_its_own_start(log: ServiceLog) -> None:
    """Le service se tait depuis 100 secondes. Relancé, le veilleur prévient 180 secondes après son propre départ."""
    after(log, 100)
    log.reader = ExitAlertReader(log.path, account_ref=REF, monotonic=log.ticks)
    assert log.natures() == set()
    assert after(log, 179) == set()
    assert after(log, 1) == {Nature.SERVICE_SILENT}


def test_a_restart_refused_after_a_finished_stop_is_told(log: ServiceLog) -> None:
    """Le propriétaire croit l'avoir relancé : il apprend que rien ne tourne."""
    write(log, ENDED, kind="FLAT")
    after(log, 3600)
    write(log, "xm_service.starting")
    write(log, "xm_service.start_refused", reasons=["CONNECTION"])
    assert log.natures() == set()  # les 180 secondes partent de cette lecture
    assert after(log, 179) == set()
    assert after(log, 1) == {Nature.SERVICE_SILENT}
