"""Bancs du verrou des lectures MT5 (conception v1.1) : faux noyau, outils Windows des tests du vrai mutex, enfants.

- Aucun nom de test n'est le nom de production : tous le prolongent par ``-test-`` et un ``uuid7``.
- Les outils Windows passent par un test littéral ``if sys.platform == "win32":``, que mypy élague sous Linux ;
  ailleurs, ils font échouer le test. Les tests qui les emploient portent le marqueur ``windows``.
- ``SessionOne`` garde le vrai mutex et fixe la session à 1 : la garde de session 0 se prouve par le faux noyau, et le
  contrôle Windows de la CI peut tourner hors d'une session interactive.
"""

from __future__ import annotations

import ctypes
import functools
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import pytest

from traderia.core.ids import uuid7
from traderia.mt5 import read_lock

ROOT: Final = Path(__file__).resolve().parents[1]
TEST_PREFIX: Final = "Local\\TraderIA-MT5-Read-test-"
CHILD_TIMEOUT_SECONDS: Final = 60
EVENT_WAIT_MS: Final = 30_000
_SYNCHRONIZE: Final = 0x00100000
_EVENT_MODIFY_STATE: Final = 0x0002
_PROCESS_TERMINATE: Final = 0x0001


def fresh_name() -> str:
    """Nom de verrou ou d'événement propre à un test, jamais celui de production."""
    return f"{TEST_PREFIX}{uuid7()}"


@dataclass
class ScriptedKernel:
    """Faux noyau : chaque appel est noté, chaque réponse est réglée par le test. Par défaut, le verrou est libre."""

    session: int | None = 1
    handle: int | None = 7
    outcome: int = read_lock.WAIT_OBJECT_0
    released: bool = True
    calls: list[str] = field(default_factory=list)

    def session_id(self) -> int | None:
        self.calls.append("session")
        return self.session

    def create(self, name: str) -> int | None:
        assert name.startswith(TEST_PREFIX), name
        self.calls.append("create")
        return self.handle

    def wait(self, handle: int) -> int:
        self.calls.append("wait")
        return self.outcome

    def release(self, handle: int) -> bool:
        self.calls.append("release")
        return self.released

    def close(self, handle: int) -> None:
        self.calls.append("close")


@dataclass
class SessionOne:
    """Le vrai noyau, session fixée à 1 (voir l'en-tête)."""

    inner: read_lock.Kernel

    def session_id(self) -> int | None:
        return 1

    def create(self, name: str) -> int | None:
        return self.inner.create(name)

    def wait(self, handle: int) -> int:
        return self.inner.wait(handle)

    def release(self, handle: int) -> bool:
        return self.inner.release(handle)

    def close(self, handle: int) -> None:
        self.inner.close(handle)


def real_kernel() -> read_lock.Kernel:
    """Le vrai noyau Windows, session fixée à 1 ; ailleurs, le test échoue."""
    kernel = read_lock.system_kernel()
    if kernel is None:
        pytest.fail("Windows uniquement")
    return SessionOne(kernel)


@functools.cache
def _kernel32() -> Any:
    if sys.platform == "win32":
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateEventW.restype = ctypes.c_void_p
        k32.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
        k32.OpenEventW.restype = ctypes.c_void_p
        k32.OpenEventW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
        k32.SetEvent.restype = ctypes.c_int
        k32.SetEvent.argtypes = [ctypes.c_void_p]
        k32.WaitForSingleObject.restype = ctypes.c_uint32
        k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.CloseHandle.restype = ctypes.c_int
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.TerminateProcess.restype = ctypes.c_int
        k32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        return k32
    pytest.fail("Windows uniquement")


def create_event(name: str) -> int:
    """Événement nommé à réarmement manuel, non signalé : les enfants l'attendent ensemble."""
    handle = _kernel32().CreateEventW(None, 1, 0, name)
    assert handle
    return int(handle)


def open_event(name: str) -> int:
    handle = _kernel32().OpenEventW(_SYNCHRONIZE | _EVENT_MODIFY_STATE, 0, name)
    assert handle
    return int(handle)


def set_event(handle: int) -> None:
    assert _kernel32().SetEvent(handle)


def wait_event(handle: int) -> None:
    assert int(_kernel32().WaitForSingleObject(handle, EVENT_WAIT_MS)) == read_lock.WAIT_OBJECT_0


def close_handle(handle: int) -> None:
    _kernel32().CloseHandle(handle)


def open_process(pid: int) -> int:
    """Le vrai détenteur, ouvert tant qu'il vit. Sous Windows, le ``python.exe`` d'un venv relance l'interpréteur dans
    un processus enfant : ``Popen.kill`` et ``Popen.wait`` n'atteignent que ce relais."""
    handle = _kernel32().OpenProcess(_SYNCHRONIZE | _PROCESS_TERMINATE, 0, pid)
    assert handle
    return int(handle)


def terminate_process(handle: int) -> None:
    """``TerminateProcess``, la primitive de ``Popen.kill``, sur le vrai détenteur."""
    assert _kernel32().TerminateProcess(handle, 1)


def wait_process(handle: int) -> None:
    """Attend la fin du processus : ses poignées sont alors fermées."""
    assert int(_kernel32().WaitForSingleObject(handle, EVENT_WAIT_MS)) == read_lock.WAIT_OBJECT_0


def _child_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(("TRADERIA_TEST_PG", "PG_LOCAL"))}


def start_child(module: str, *args: str, feed: bool = False) -> subprocess.Popen[str]:
    """Un enfant ``python -m tests.<module>`` : il écrit une première ligne quand il est prêt, puis son résultat ;
    ``feed`` ouvre son entrée standard au test."""
    return subprocess.Popen(  # noqa: S603 - interpréteur du test, module de tests/, aucune entrée extérieure
        [sys.executable, "-m", f"tests.{module}", *args],
        cwd=ROOT,
        env=_child_env(),
        stdin=subprocess.PIPE if feed else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )


def first_line(child: subprocess.Popen[str]) -> str:
    assert child.stdout is not None
    return child.stdout.readline().strip()


def holder_pid(child: subprocess.Popen[str]) -> int:
    """Lit « held <pid> » : le pid de l'interpréteur qui tient le verrou."""
    word, _, pid = first_line(child).partition(" ")
    assert word == "held", word
    return int(pid)


def finish(child: subprocess.Popen[str]) -> tuple[int, str]:
    """Attend la fin de l'enfant ; rend son code et la suite de sa sortie standard."""
    out, err = child.communicate(timeout=CHILD_TIMEOUT_SECONDS)
    assert child.returncode is not None, err
    return child.returncode, out
