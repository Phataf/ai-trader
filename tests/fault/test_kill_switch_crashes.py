"""Arrêt d'urgence sous pannes (jalon 1.8.2) : service tué à chaque étape, fichiers abîmés, processus concurrents.

Dossiers temporaires seulement : ni PostgreSQL, ni terminal, ni courtier. Ces essais portent sur le verrou et le
journal ; ils ne prouvent pas qu'une position se ferme (gardien MQL5 à écrire, AC1-19 et AC1-25).
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.unit.test_control_kill_switch import A, B, Bench
from traderia.control.kill_switch import RearmRefusedError
from traderia.core.contracts import KillSwitchCommand
from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin
from traderia.mt5 import guardian_bridge as bridge
from traderia.storage import chained_log

L = KillSwitchLevel
PAUSE, CLOSE = L.PAUSE_ENTRIES, L.CLOSE_ALL_AND_LOCK


class Killed(BaseException):
    """Service tué : rien ne l'intercepte, comme un arrêt brutal."""


def settle(bench: Bench) -> None:
    """Redémarrage du service, puis synchronisation jusqu'à l'accord."""
    bench.restart()
    for _ in range(3):
        if bench.switch.sync() == ():
            return
    raise AssertionError(bench.switch.sync())


def kill_at(monkeypatch: pytest.MonkeyPatch, step: int, *, after: bool) -> list[int]:
    """Tue le service au ``step``-ième geste sur le disque, juste avant ou juste après ce geste."""
    count = [0]

    def wrap(function: Callable[..., Any]) -> Callable[..., Any]:
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            count[0] += 1
            mine = count[0]
            if mine == step and not after:
                raise Killed
            result = function(*args, **kwargs)
            if mine == step:
                raise Killed
            return result

        return wrapped

    for name in ("_move_new", "_set_lock_aside", "_delete"):
        monkeypatch.setattr(bridge, name, wrap(getattr(bridge, name)))
    monkeypatch.setattr(os, "fsync", wrap(os.fsync))
    monkeypatch.setattr(chained_log, "_atomic_write", wrap(chained_log._atomic_write))
    return count


STEPS = [(step, after) for step in range(1, 16) for after in (False, True)]


@pytest.mark.parametrize(("step", "after"), STEPS)
def test_a_service_killed_while_stopping_never_lowers_a_guardian_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: int, after: bool
) -> None:
    bench = Bench(tmp_path)
    bench.stop(PAUSE, A)
    bench.guardian_lock(A)
    with monkeypatch.context() as patch:
        kill_at(patch, step, after=after)
        with contextlib.suppress(Killed):
            bench.stop(CLOSE, A)
    bench.restart()
    assert bench.level(A) is CLOSE  # avant même la synchronisation
    assert bench.level(B) is L.NONE
    settle(bench)
    assert (bench.level(A), bench.lock_level(A)) == (CLOSE, CLOSE)
    assert KillSwitchOrigin.GUARDIAN in {c.origin for c in bench.switch.active_stops(A)}


@pytest.mark.parametrize(("step", "after"), STEPS)
@pytest.mark.parametrize("remaining", [None, PAUSE, CLOSE])
def test_a_service_killed_while_rearming_lifts_the_aimed_stop_or_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: int, after: bool, remaining: KillSwitchLevel | None
) -> None:
    bench = Bench(tmp_path)
    aimed = bench.stop(CLOSE, A)
    other: KillSwitchCommand | None = bench.stop(remaining, A) if remaining else None
    bench.clock.advance(1)
    envelope = bench.sealed(bench.document(aimed, A))
    keys = bench.switch._locks._keys  # type: ignore[attr-defined]
    with monkeypatch.context() as patch:
        kill_at(patch, step, after=after)
        with contextlib.suppress(Killed):
            bench.switch.rearm(envelope, keys)
    settle(bench)
    active = {c.command_id for c in bench.switch.active_stops(A)}
    if aimed.command_id in active:
        assert bench.lock_level(A) is CLOSE
        assert bench.switch.rearm(envelope, keys) == ()  # rien n'a été consommé : le même document sert encore
    else:
        with pytest.raises(RearmRefusedError, match="déjà"):
            bench.switch.rearm(envelope, keys)
    assert {c.command_id for c in bench.switch.active_stops(A)} == ({other.command_id} if other else set())
    assert bench.level(A) is (remaining or L.NONE)
    assert (bench.lock_level(A) or L.NONE) is (remaining or L.NONE)


# --- fichiers abîmés ou disparus -------------------------------------------------------------------------------------


@pytest.mark.parametrize("content", [b"", b"{", b"\xff\xfe\x00", b"[]", b"{}", b"null"])
def test_any_damaged_lock_refuses_entries_for_its_account_only(tmp_path: Path, content: bytes) -> None:
    bench = Bench(tmp_path)
    bench.files[A].lock_path.write_bytes(content)
    bench.restart()
    assert bench.switch.state(A) is None
    assert bench.level(B) is L.NONE
    failures = bench.switch.sync()
    assert [A in failure for failure in failures] == [True]
    bench.stop(PAUSE, B)
    assert (bench.level(B), bench.lock_level(B)) == (PAUSE, PAUSE)


def test_a_lock_saying_none_is_a_doubt_not_a_rearm(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.guardian_lock(A, L.NONE)
    assert bench.switch.state(A) is None
    assert bench.switch.sync()
    bench.stop(CLOSE)
    settle(bench)
    assert (bench.level(A), bench.lock_level(A), bench.level(B)) == (CLOSE, CLOSE, CLOSE)


def test_a_missing_common_folder_is_not_the_absence_of_a_lock(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.common.rename(tmp_path / "moved")
    assert bench.switch.state(A) is None
    assert len(bench.switch.sync()) == 2
    bench.stop(PAUSE)  # aucun verrou possible, mais les entrées restent refusées
    assert bench.level(A) is PAUSE
    (tmp_path / "moved").rename(bench.common)
    settle(bench)
    assert (bench.level(A), bench.lock_level(A)) == (PAUSE, PAUSE)


@pytest.mark.parametrize("keep", range(1, 12))
def test_a_damaged_journal_never_says_none(tmp_path: Path, keep: int) -> None:
    bench = Bench(tmp_path)
    bench.stop(CLOSE)
    bench.stop(PAUSE)
    for files in bench.files.values():
        files.lock_path.unlink()
    data = bench.journal.read_bytes()
    damaged = {
        1: data[: len(data) // 2],
        2: data[: data.index(b"\n") + 1],
        3: data[data.index(b"\n") + 1 :],
        4: data.replace(b"CLOSE_ALL_AND_LOCK", b"PAUSE_ENTRIES"),
        5: data.replace(b"kill_switch_engaged", b"kill_switch_ignored"),
        6: b"",
        7: data[:-1],
        8: b"\n" + data,
        9: data + data,
        10: b"\x00" * len(data),
        11: data.replace(b"}\n", b"}\r\n", 1) + b"{}\n",
    }[keep]
    bench.journal.write_bytes(damaged)
    bench.restart()
    state = bench.switch.state(A)
    assert state is None or state.level is not L.NONE


@pytest.mark.parametrize("suffix", ["", ".head"])
def test_a_missing_journal_file_never_says_none(tmp_path: Path, suffix: str) -> None:
    bench = Bench(tmp_path)
    command = bench.stop(CLOSE)
    bench.rearm(command)
    assert bench.level(A) is L.NONE
    bench.journal.with_name(bench.journal.name + suffix).unlink()
    bench.restart()
    assert bench.switch.state(A) is None


# --- vrais processus, tués pour de bon --------------------------------------------------------------------------------

WORKER = """
import os, sys, time
from pathlib import Path
from traderia.control.kill_switch import KillSwitch
from traderia.core.contracts import KillSwitchCommand, LockFile
from traderia.core.contracts.enums import KillSwitchLevel as L, KillSwitchOrigin
from traderia.core.ids import uuid7
from traderia.core.ports import SystemClock
from traderia.mt5.guardian_bridge import GuardianFiles
from traderia.mt5.guardian_locks import GuardianLocks
from tests.guardian_support import write_as_guardian

role, common, journal, login = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]), int(sys.argv[4])
files, clock = GuardianFiles(common, login), SystemClock()
print("ready", flush=True)
if role == "guardian":
    sys.stdin.readline()
    for _ in range(200):
        lock = LockFile(login=login, level=L.CLOSE_ALL_AND_LOCK, since_utc=clock.now(), origin="GUARDIAN", reason="x")
        try:
            write_as_guardian(files, lock)
        except PermissionError:
            time.sleep(0.002)
            continue
        break
    else:
        sys.exit(3)
else:
    switch = KillSwitch(journal, GuardianLocks({"xm-demo-a": files}, {}), clock)
    sys.stdin.readline()
    for _ in range(40):
        switch.engage(KillSwitchCommand(command_id=uuid7(), issued_at=clock.now(), level=L.PAUSE_ENTRIES,
                                        origin=KillSwitchOrigin.OWNER_CLI, reason="essai", account_refs=("xm-demo-a",)))
"""


@pytest.mark.parametrize("kill_after", [0.05, 0.2, None])
def test_concurrent_processes_never_lower_the_guardian_lock(tmp_path: Path, kill_after: float | None) -> None:
    bench = Bench(tmp_path)
    login = str(bench.files[A].login)
    root = Path(__file__).resolve().parents[2]
    procs = [
        subprocess.Popen(  # noqa: S603 - interpréteur du test, code constant
            [sys.executable, "-c", WORKER, role, str(bench.common), str(bench.journal), login],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            cwd=root,
            text=True,
        )
        for role in ("python", "python", "guardian")
    ]
    try:
        for proc in procs:
            assert proc.stdout is not None
            assert proc.stdout.readline().strip() == "ready"
        for proc in procs:
            assert proc.stdin is not None
            proc.stdin.write("\n")
            proc.stdin.flush()
        assert procs[2].wait(timeout=60) == 0
        if kill_after is not None:
            time.sleep(kill_after)
            for proc in procs[:2]:
                proc.kill()
        for proc in procs[:2]:
            proc.wait(timeout=120)
    finally:
        for proc in procs:
            proc.kill()
            proc.communicate()
    bench.restart()
    assert bench.level(A) is CLOSE
    settle(bench)
    assert (bench.level(A), bench.lock_level(A)) == (CLOSE, CLOSE)
    guardian = [c for c in bench.switch.active_stops(A) if c.origin is KillSwitchOrigin.GUARDIAN]
    assert len(guardian) == 1  # repris une seule fois malgré deux processus
