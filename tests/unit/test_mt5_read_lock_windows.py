"""Verrou exclusif nommé des lectures MT5 (conception v1.1) : le vrai mutex Windows, marqueur ``windows``.

Chaque test prend un nom propre (``tests/read_lock_support.py``), jamais celui de production. Le vrai noyau garde la
session fixée à 1 (``SessionOne``) : la garde de session 0 se prouve avec le faux noyau.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import pytest
from structlog.testing import capture_logs

from tests.read_lock_support import (
    close_handle,
    create_event,
    finish,
    first_line,
    fresh_name,
    holder_pid,
    open_process,
    real_kernel,
    set_event,
    start_child,
    terminate_process,
    wait_process,
)
from traderia.mt5 import read_lock

pytestmark = [pytest.mark.unit, pytest.mark.windows]

RACE_ROUNDS: Final = 20


def _events(logs: Sequence[Mapping[str, Any]]) -> list[object]:
    return [log["event"] for log in logs]


def test_the_system_kernel_reads_the_session_of_this_process() -> None:
    kernel = read_lock.system_kernel()
    assert kernel is not None
    assert isinstance(kernel.session_id(), int)


def test_a_real_lock_is_taken_released_and_taken_again() -> None:
    name, kernel = fresh_name(), real_kernel()
    read_lock.release(read_lock.acquire(name, kernel))
    read_lock.release(read_lock.acquire(name, kernel))


def test_a_second_take_in_the_same_process_is_refused_while_the_first_holds() -> None:
    name, kernel = fresh_name(), real_kernel()
    taken = read_lock.acquire(name, kernel)
    try:
        with pytest.raises(read_lock.ReadLockRefusedError) as refused:
            read_lock.acquire(name, kernel)
        assert refused.value.reason == read_lock.READ_LOCK_HELD
        event_name = fresh_name()
        event = create_event(event_name)
        try:
            child = start_child("read_lock_child", "race", name, event_name)
            assert first_line(child) == "ready"
            set_event(event)
            assert finish(child) == (0, read_lock.READ_LOCK_HELD + "\n")  # un autre processus est refusé aussi
        finally:
            close_handle(event)
    finally:
        read_lock.release(taken)


def _race(name: str, *children: tuple[str, str, tuple[str, ...]]) -> list[tuple[int, str]]:
    """Lance chaque enfant ``(module, mode, suite)`` sur le même nom, les libère ensemble par un événement nommé, et
    rend le code et la sortie standard de chacun, dans l'ordre."""
    event_name = fresh_name()
    event = create_event(event_name)
    try:
        started = [start_child(module, mode, name, event_name, *tail) for module, mode, tail in children]
        assert [first_line(child) for child in started] == ["ready"] * len(started)
        set_event(event)
        return [finish(child) for child in started]
    finally:
        close_handle(event)


def test_of_two_simultaneous_starts_exactly_one_takes_the_lock() -> None:
    for _round in range(RACE_ROUNDS):
        outputs = _race(fresh_name(), ("read_lock_child", "race", ()), ("read_lock_child", "race", ()))
        assert Counter(outputs) == Counter([(0, "acquired\n"), (0, read_lock.READ_LOCK_HELD + "\n")]), outputs


def test_through_the_real_entries_the_loser_reads_neither_table_nor_configuration(tmp_path: Path) -> None:
    marks = {entry: tmp_path / f"{entry}.marks" for entry in ("launcher", "d12")}
    outputs = _race(
        fresh_name(),
        ("read_lock_entry_child", "launcher", (str(marks["launcher"]),)),
        ("read_lock_entry_child", "d12", (str(marks["d12"]),)),
    )
    seen = []
    for entry, (code, out) in zip(("launcher", "d12"), outputs, strict=True):
        counted = marks[entry].read_text(encoding="utf-8").split() if marks[entry].exists() else []
        seen.append((code, json.loads(out)["reasons"], counted))
    assert sorted(seen) == [
        (1, ["CONFIGURATION_REFUSED"], ["configuration"]),
        (1, [read_lock.READ_LOCK_HELD], []),
    ], seen


def test_a_killed_holder_alone_on_the_name_leaves_it_free_without_a_mark() -> None:
    """Chemin « objet détruit » : le test n'ouvre jamais le nom avant la mort du détenteur, attendue jusqu'au bout."""
    name = fresh_name()
    child = start_child("read_lock_child", "hold", name)
    holder = open_process(holder_pid(child))
    try:
        terminate_process(holder)
        wait_process(holder)
    finally:
        close_handle(holder)
    finish(child)
    with capture_logs() as logs:
        read_lock.release(read_lock.acquire(name, real_kernel()))
    assert _events(logs) == []


@pytest.mark.parametrize("death", ["kill", "exit"])
def test_a_dead_holder_on_a_surviving_name_leaves_it_free_with_one_mark(death: str) -> None:
    """Chemin « objet survivant » : le test tient une poignée sur le nom avant que l'enfant ne le prenne."""
    name, kernel = fresh_name(), real_kernel()
    handle = kernel.create(name)
    assert handle is not None
    try:
        child = start_child("read_lock_child", "hold" if death == "kill" else "exit", name, feed=True)
        holder = open_process(holder_pid(child))
        try:
            if death == "kill":
                terminate_process(holder)
            else:
                assert child.stdin is not None
                child.stdin.write("exit\n")
                child.stdin.flush()
            wait_process(holder)
        finally:
            close_handle(holder)
        finish(child)
        with capture_logs() as logs:
            read_lock.release(read_lock.acquire(name, kernel))
        with capture_logs() as later:
            read_lock.release(read_lock.acquire(name, kernel))
        assert (_events(logs), _events(later)) == (["read_lock_abandoned"], [])
    finally:
        kernel.close(handle)


def test_a_name_taken_by_another_kind_of_object_refuses_the_read() -> None:
    name = fresh_name()
    event = create_event(name)
    try:
        with pytest.raises(read_lock.ReadLockRefusedError) as refused:
            read_lock.acquire(name, real_kernel())
        assert refused.value.reason == read_lock.READ_LOCK_UNAVAILABLE
    finally:
        close_handle(event)
