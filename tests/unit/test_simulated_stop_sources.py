"""Ce qui arrête une session simulée : son arrêt d'urgence, lu entier, et la demande posée dans un fichier."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.factories import NOW
from tests.simulation_support import KEYS, OWNER, OWNER_KEY_ID, SESSION
from traderia.control.kill_switch import JOURNAL_ERRORS, RecordedStop, initialise_journal, recorded_stops
from traderia.control.stop_request import StopRequest
from traderia.control_service.simulated_stops import emergency_stops
from traderia.core.contracts import KillSwitchCommand, KillSwitchState, RearmDocument
from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.core.signing import seal
from traderia.mt5.simulation_stop import simulation_journal, simulation_kill_switch, simulation_stops

pytestmark = pytest.mark.unit

OTHER = "sim-s02"


def order(*accounts: str, **over: Any) -> KillSwitchCommand:
    fields: dict[str, Any] = {
        "command_id": uuid7(),
        "issued_at": NOW,
        "level": KillSwitchLevel.PAUSE_ENTRIES,
        "origin": KillSwitchOrigin.OWNER_CLI,
        "reason": "essai",
        "account_refs": accounts,
    }
    return KillSwitchCommand(**{**fields, **over})


def state(level: KillSwitchLevel) -> KillSwitchState:
    return KillSwitchState(level=level, since=NOW, origin=KillSwitchOrigin.OWNER_CLI)


NONE, PAUSED = KillSwitchLevel.NONE, KillSwitchLevel.PAUSE_ENTRIES


# --- journal de l'arrêt d'urgence -------------------------------------------------------------------------------------


def test_every_recorded_stop_is_read_lifted_or_not(tmp_path: Path) -> None:
    clock = FixedClock(NOW)
    initialise_journal(simulation_journal(tmp_path), clock)
    switch = simulation_kill_switch(tmp_path, (SESSION, OTHER), KEYS, clock)
    first, second = order(SESSION, OTHER), order(OTHER)
    assert switch.engage(first) == () and switch.engage(second) == ()
    clock.advance(1)
    document = RearmDocument(
        document_id=uuid7(),
        issued_at=clock.now(),
        valid_until=clock.now() + timedelta(hours=1),
        account_refs=(SESSION, OTHER),
        lock_command_id=first.command_id,
        lock_level=first.level,
        reason="cause traitée",
    )
    clock.advance(1)
    switch.rearm(seal(document, OWNER, OWNER_KEY_ID, clock.now()), KEYS)
    assert simulation_stops(tmp_path) == (
        RecordedStop(command=first, lifted=frozenset({SESSION, OTHER})),
        RecordedStop(command=second, lifted=frozenset()),
    )


@pytest.mark.parametrize("content", [None, "", "illisible\n"])
def test_a_journal_that_cannot_be_read_gives_nothing_never_an_empty_list(tmp_path: Path, content: str | None) -> None:
    if content is not None:
        simulation_journal(tmp_path).write_text(content, encoding="utf-8")
    with pytest.raises(JOURNAL_ERRORS):
        recorded_stops(simulation_journal(tmp_path))
    assert simulation_stops(tmp_path) is None


def test_a_new_journal_holds_no_stop(tmp_path: Path) -> None:
    initialise_journal(simulation_journal(tmp_path), FixedClock(NOW))
    assert simulation_stops(tmp_path) == ()


# --- ce que le démarrage en juge --------------------------------------------------------------------------------------


FREE = {SESSION: state(NONE), OTHER: state(NONE)}


def test_nothing_is_known_without_the_journal_or_without_every_state() -> None:
    assert emergency_stops(SESSION, recorded=None, states=FREE) is None
    assert emergency_stops(SESSION, recorded=(), states={**FREE, SESSION: None}) is None
    assert emergency_stops(SESSION, recorded=(), states={**FREE, OTHER: None}) is None  # une autre session, illisible
    assert emergency_stops(SESSION, recorded=(), states={OTHER: state(NONE)}) is None  # la session demandée, non lue
    assert emergency_stops(SESSION, recorded=(), states=FREE) == ()


@pytest.mark.parametrize(
    ("named", "lifted", "expected"),
    [
        ((SESSION, OTHER), {SESSION, OTHER}, True),
        ((SESSION, OTHER), {SESSION}, False),
        ((), {SESSION}, True),
        ((), {OTHER}, False),
    ],
)
def test_a_stop_is_lifted_for_every_account_it_names(named: tuple[str, ...], lifted: set[str], expected: bool) -> None:
    recorded = (RecordedStop(command=order(*named), lifted=frozenset(lifted)),)
    found = emergency_stops(SESSION, recorded=recorded, states=FREE)
    assert found is not None
    assert [(stop.at, stop.account_refs, stop.lifted) for stop in found] == [(NOW, named, expected)]


@pytest.mark.parametrize("locked", [SESSION, OTHER])
def test_a_lock_without_a_recorded_stop_counts_as_a_stop_whatever_its_session(locked: str) -> None:
    found = emergency_stops(SESSION, recorded=(), states={**FREE, locked: state(PAUSED)})
    assert found is not None
    assert [(stop.at, stop.account_refs, stop.lifted) for stop in found] == [(NOW, (locked,), False)]


def test_a_lock_is_told_apart_from_the_recorded_stop_of_another_session() -> None:
    mine, others = order(SESSION), order(OTHER)
    recorded = (
        RecordedStop(command=mine, lifted=frozenset()),
        RecordedStop(command=others, lifted=frozenset({OTHER})),
    )
    found = emergency_stops(SESSION, recorded=recorded, states={SESSION: state(PAUSED), OTHER: state(PAUSED)})
    assert found is not None
    assert [(stop.account_refs, stop.lifted) for stop in found] == [
        ((SESSION,), False),  # le verrou de cette session est celui de l'arrêt inscrit : compté une fois
        ((OTHER,), True),
        ((OTHER,), False),  # le verrou de l'autre n'est plus celui de son arrêt, déjà levé
    ]


def test_a_lock_already_explained_by_a_stop_of_every_session_is_not_counted_twice() -> None:
    recorded = (RecordedStop(command=order(), lifted=frozenset()),)
    found = emergency_stops(SESSION, recorded=recorded, states=dict.fromkeys((SESSION, OTHER), state(PAUSED)))
    assert found is not None
    assert [(stop.account_refs, stop.lifted) for stop in found] == [((), False)]


# --- demande d'arrêt --------------------------------------------------------------------------------------------------


def test_a_request_is_a_file_named_after_the_session(tmp_path: Path) -> None:
    mine, other = StopRequest(tmp_path, SESSION), StopRequest(tmp_path, OTHER)
    assert not mine.asked()
    mine.ask()
    mine.ask()  # une demande répétée ne change rien
    assert mine.asked() and not other.asked()
    assert [path.name for path in tmp_path.iterdir()] == [f"{SESSION}.stop"]


def test_a_missing_folder_counts_as_a_request_and_refuses_a_new_one(tmp_path: Path) -> None:
    request = StopRequest(tmp_path / "absent", SESSION)
    assert request.asked()
    with pytest.raises(OSError):
        request.ask()


def test_an_unreadable_request_counts_as_a_request(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    request = StopRequest(tmp_path, SESSION)

    def denied(self: Path, *, follow_symlinks: bool = True) -> object:
        raise PermissionError(str(self))

    monkeypatch.setattr(Path, "stat", denied)
    assert request.asked()


@pytest.mark.parametrize(
    "name", [pytest.param("xm-demo-a", id="xm-account"), "sim-s00", "sim-fake", "../sim-s01", "", "sim-s01\n"]
)
def test_a_request_only_names_a_session(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="nom de session"):
        StopRequest(tmp_path, name)
