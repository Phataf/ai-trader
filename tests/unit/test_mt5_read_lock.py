"""Verrou exclusif nommé des lectures MT5 (conception v1.1), avec un faux noyau : tourne sur toute plateforme.

Les tests du vrai mutex Windows sont dans ``test_mt5_read_lock_windows.py``. Aucun test ne prend le nom de production :
il est lu une fois, à l'import de ce module, avant qu'une fixture ne le remplace.
"""

from __future__ import annotations

import io
import json
import re
import sys
from collections.abc import Iterator
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.read_lock_support import TEST_PREFIX, ScriptedKernel, fresh_name
from traderia.mt5 import d12_launch, observation_launch, read_lock

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
PRODUCTION_NAME = read_lock.READ_LOCK_NAME
PRODUCTION_BODY = PRODUCTION_NAME.removeprefix("Local\\")
PRODUCTION_IN_TESTS = re.compile(re.escape(PRODUCTION_BODY) + r"(?!-test-)")


@pytest.fixture
def name() -> str:
    return fresh_name()


@pytest.fixture
def kernel(monkeypatch: pytest.MonkeyPatch, name: str) -> Iterator[ScriptedKernel]:
    """Le verrou de production, avec un nom de test et un faux noyau réglable."""
    scripted = ScriptedKernel()
    monkeypatch.setattr(read_lock, "READ_LOCK_NAME", name)
    monkeypatch.setattr(read_lock, "_kernel", lambda: scripted)
    yield scripted


# Nom et portée


def test_the_production_name_is_a_session_name_written_in_one_module_only() -> None:
    assert PRODUCTION_NAME.startswith("Local\\")
    assert PRODUCTION_BODY
    assert TEST_PREFIX.startswith(PRODUCTION_NAME + "-test-")
    writers = sorted(
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "src").rglob("*.py")
        if PRODUCTION_BODY in path.read_text(encoding="utf-8")
    )
    assert writers == ["src/traderia/mt5/read_lock.py"]


def test_no_test_file_takes_the_production_name() -> None:
    """Un nom de test prolonge le nom de production par ``-test-`` ; le nom seul n'apparaît dans aucun fichier."""
    offenders = [
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "tests").rglob("*")
        if path.is_file() and path.suffix in {".py", ".ps1", ".psm1", ".json", ".yaml", ".txt"}
        if PRODUCTION_IN_TESTS.search(path.read_text(encoding="utf-8-sig", errors="replace"))
    ]
    assert offenders == []


# Prise et rendu, faux noyau


def test_a_free_lock_is_taken_then_released_then_taken_again(name: str) -> None:
    scripted = ScriptedKernel()
    taken = read_lock.acquire(name, scripted)
    read_lock.release(taken)
    read_lock.release(read_lock.acquire(name, scripted))
    assert scripted.calls == ["session", "create", "wait", "release", "close"] * 2


def test_a_lock_held_elsewhere_is_refused_and_its_handle_closed(name: str) -> None:
    scripted = ScriptedKernel(outcome=read_lock.WAIT_TIMEOUT)
    with pytest.raises(read_lock.ReadLockRefusedError) as refused:
        read_lock.acquire(name, scripted)
    assert refused.value.reason == read_lock.READ_LOCK_HELD
    assert scripted.calls == ["session", "create", "wait", "close"]
    read_lock.release(read_lock.acquire(name, ScriptedKernel()))  # rien n'est resté tenu dans ce processus


def test_a_second_take_in_the_same_process_is_refused_and_the_first_stays_held(name: str) -> None:
    first, second = ScriptedKernel(), ScriptedKernel()
    taken = read_lock.acquire(name, first)
    with pytest.raises(read_lock.ReadLockRefusedError) as refused:
        read_lock.acquire(name, second)
    assert refused.value.reason == read_lock.READ_LOCK_HELD
    assert "create" not in second.calls
    assert first.calls == ["session", "create", "wait"]
    read_lock.release(taken)
    assert first.calls[-2:] == ["release", "close"]


def test_an_abandoned_lock_is_taken_and_marked_once_in_the_journal(name: str) -> None:
    scripted = ScriptedKernel(outcome=read_lock.WAIT_ABANDONED)
    with capture_logs() as logs:
        taken = read_lock.acquire(name, scripted)
        read_lock.release(taken)
    assert [(log["event"], log["log_level"]) for log in logs] == [("read_lock_abandoned", "warning")]
    assert scripted.calls == ["session", "create", "wait", "release", "close"]


def test_a_free_lock_writes_nothing_in_the_journal(name: str) -> None:
    with capture_logs() as logs:
        read_lock.release(read_lock.acquire(name, ScriptedKernel()))
    assert logs == []


@pytest.mark.parametrize(
    ("setting", "calls"),
    [
        pytest.param({"session": 0}, ["session"], id="session-0"),
        pytest.param({"session": None}, ["session"], id="session-unreadable"),
        pytest.param({"handle": None}, ["session", "create"], id="creation-failed"),
        pytest.param({"outcome": read_lock.WAIT_FAILED}, ["session", "create", "wait", "close"], id="wait-failed"),
        pytest.param({"outcome": 0x7F}, ["session", "create", "wait", "close"], id="wait-unknown"),
    ],
)
def test_an_unusable_lock_refuses_the_read(name: str, setting: dict[str, Any], calls: list[str]) -> None:
    scripted = ScriptedKernel(**setting)
    with pytest.raises(read_lock.ReadLockRefusedError) as refused:
        read_lock.acquire(name, scripted)
    assert refused.value.reason == read_lock.READ_LOCK_UNAVAILABLE
    assert scripted.calls == calls


def test_without_a_windows_kernel_the_read_is_refused(name: str) -> None:
    with pytest.raises(read_lock.ReadLockRefusedError) as refused:
        read_lock.acquire(name, None)
    assert refused.value.reason == read_lock.READ_LOCK_UNAVAILABLE


def test_off_windows_there_is_no_system_kernel(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert read_lock.system_kernel() is None


def test_a_failed_release_is_journaled_and_the_handle_still_closed(name: str) -> None:
    scripted = ScriptedKernel(released=False)
    taken = read_lock.acquire(name, scripted)
    with capture_logs() as logs:
        read_lock.release(taken)
    assert scripted.calls[-2:] == ["release", "close"]
    assert [(log["event"], log["log_level"]) for log in logs] == [("read_lock_release_failed", "warning")]
    read_lock.release(read_lock.acquire(name, ScriptedKernel()))  # le drapeau local est levé malgré l'échec


def test_held_takes_the_production_lock_and_gives_it_back_even_on_error(kernel: ScriptedKernel) -> None:
    with read_lock.held():
        kernel.calls.append("read")
    with pytest.raises(RuntimeError), read_lock.held():
        kernel.calls.append("read")
        raise RuntimeError
    assert kernel.calls == ["session", "create", "wait", "read", "release", "close"] * 2


# Entrées réelles du lanceur et de D12, faux noyau


ENTRIES = [pytest.param(observation_launch, id="launcher"), pytest.param(d12_launch, id="d12")]
BODIES = [
    pytest.param(observation_launch, "_observe", id="launcher"),
    pytest.param(d12_launch, "_read", id="d12"),
]


def _run(entry: Any) -> tuple[int, dict[str, Any]]:
    out = io.StringIO()
    with redirect_stdout(out):
        code = entry.main(["--accounts", "absent.yaml", "--compliance", "absent.yaml"])
    return int(code), json.loads(out.getvalue())


def _record_reads(monkeypatch: pytest.MonkeyPatch, entry: Any, seen: list[str]) -> None:
    def note(what: str) -> Any:
        def recorded(*_args: object, **_kwargs: object) -> Any:
            seen.append(what)
            raise AssertionError(what)

        return recorded

    monkeypatch.setattr(entry, "_configuration", note("configuration"))
    monkeypatch.setattr(entry, "local_machine", note("table"))
    if entry is d12_launch:
        monkeypatch.setattr(entry, "local_processes", note("table"))
    monkeypatch.setattr(entry, "load_official_module", note("package"))


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize(
    ("setting", "reason"),
    [
        pytest.param({"outcome": read_lock.WAIT_TIMEOUT}, read_lock.READ_LOCK_HELD, id="held"),
        pytest.param({"session": 0}, read_lock.READ_LOCK_UNAVAILABLE, id="session-0"),
    ],
)
def test_a_refused_lock_stops_the_entry_before_configuration_table_and_package(
    monkeypatch: pytest.MonkeyPatch, name: str, entry: Any, setting: dict[str, Any], reason: str
) -> None:
    seen: list[str] = []
    scripted = ScriptedKernel(**setting)
    monkeypatch.setattr(read_lock, "READ_LOCK_NAME", name)
    monkeypatch.setattr(read_lock, "_kernel", lambda: scripted)
    _record_reads(monkeypatch, entry, seen)
    code, report = _run(entry)
    assert seen == []
    assert code == 1
    assert (report["result"], report["palier"], report["reasons"], report["data_origin"]) == (
        "refus",
        None,
        [reason],
        None,
    )
    assert report["attached"] is False and report["account_checked"] is False


@pytest.mark.parametrize("entry", ENTRIES)
def test_off_windows_the_entry_refuses(monkeypatch: pytest.MonkeyPatch, name: str, entry: Any) -> None:
    seen: list[str] = []
    monkeypatch.setattr(read_lock, "READ_LOCK_NAME", name)
    _record_reads(monkeypatch, entry, seen)
    monkeypatch.setattr(sys, "platform", "linux")
    code, report = _run(entry)
    assert (code, report["reasons"], seen) == (1, [read_lock.READ_LOCK_UNAVAILABLE], [])


@pytest.mark.parametrize(("entry", "held_body"), BODIES)
@pytest.mark.parametrize(
    "outcome", [pytest.param((0, {"result": "lu"}), id="read"), pytest.param((1, {"palier": "compte"}), id="tier")]
)
def test_the_entry_reads_inside_the_lock_and_gives_it_back_after_shutdown(
    monkeypatch: pytest.MonkeyPatch,
    kernel: ScriptedKernel,
    entry: Any,
    held_body: str,
    outcome: tuple[int, dict[str, object]],
) -> None:
    def body(*_args: object) -> tuple[int, dict[str, object]]:
        kernel.calls.append("read, then shutdown")
        return outcome

    monkeypatch.setattr(entry, held_body, body)
    assert _run(entry) == outcome
    assert kernel.calls == ["session", "create", "wait", "read, then shutdown", "release", "close"]


@pytest.mark.parametrize(("entry", "held_body"), BODIES)
def test_the_entry_gives_the_lock_back_when_the_read_raises(
    monkeypatch: pytest.MonkeyPatch, kernel: ScriptedKernel, entry: Any, held_body: str
) -> None:
    def body(*_args: object) -> tuple[int, dict[str, object]]:
        kernel.calls.append("read")
        raise RuntimeError

    monkeypatch.setattr(entry, held_body, body)
    with pytest.raises(RuntimeError):
        _run(entry)
    assert kernel.calls == ["session", "create", "wait", "read", "release", "close"]
