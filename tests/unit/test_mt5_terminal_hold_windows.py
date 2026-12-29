"""La réservation du terminal avec le vrai verrou Windows, marqueur ``windows`` (ADR 0058, § 7 ; ADR 0055, § B3).

Le nom vient d'un dossier propre à chaque essai : aucun terminal du poste n'est visé.
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.read_lock_support import (
    close_handle,
    finish,
    holder_pid,
    open_process,
    real_kernel,
    start_child,
    terminate_process,
    wait_process,
)
from tests.terminal_hold_support import machine_running, make_terminal
from traderia.mt5.terminal_hold import TERMINAL_RESERVED, DesignatedTerminal, TerminalRefusedError, terminal_lock_name

if sys.platform == "win32":
    import _winapi

pytestmark = [pytest.mark.unit, pytest.mark.windows]


def _terminal(program: Path) -> DesignatedTerminal:
    return DesignatedTerminal(program, machine=machine_running(program), kernel=real_kernel)


def _free(program: Path) -> bool:
    """Ce qu'un nouveau service obtient sur ce terminal ; il le rend aussitôt."""
    terminal = _terminal(program)
    try:
        terminal.take()
    except TerminalRefusedError as refused:
        assert refused.reason == TERMINAL_RESERVED
        return False
    terminal.give_back()
    return True


@contextmanager
def _frozen_program(program: Path) -> Iterator[None]:
    """Un autre programme, figé, qui tient ce terminal ; tué à la sortie."""
    child = start_child("terminal_hold_child", str(program))
    holder = open_process(holder_pid(child))
    try:
        yield
    finally:
        terminate_process(holder)
        wait_process(holder)
        close_handle(holder)
        finish(child)


def test_a_frozen_program_keeps_its_terminal_until_it_dies(tmp_path: Path) -> None:
    program = make_terminal(tmp_path, "one")
    with _frozen_program(program):
        assert not _free(program)
    assert _free(program)


def test_another_terminal_stays_free(tmp_path: Path) -> None:
    first, second = make_terminal(tmp_path, "one"), make_terminal(tmp_path, "two")
    with _frozen_program(first):
        assert _free(second)


def test_a_renamed_folder_is_still_the_same_terminal(tmp_path: Path) -> None:
    program = make_terminal(tmp_path, "one")
    with _frozen_program(program):
        program.parent.rename(tmp_path / "renamed")
        assert not _free(tmp_path / "renamed" / program.name)


def test_case_and_junction_do_not_hide_the_folder(tmp_path: Path) -> None:
    program = make_terminal(tmp_path, "one")
    assert terminal_lock_name(tmp_path / "ONE" / program.name) == terminal_lock_name(program)
    if sys.platform == "win32":
        _winapi.CreateJunction(str(program.parent), str(tmp_path / "alias"))
    assert terminal_lock_name(tmp_path / "alias" / program.name) == terminal_lock_name(program)


def test_the_end_of_another_thread_does_not_free_the_terminal(tmp_path: Path) -> None:
    program = make_terminal(tmp_path, "one")
    terminal = _terminal(program)
    terminal.take()
    try:
        worker = threading.Thread(target=int)
        worker.start()
        worker.join()
        assert finish(start_child("terminal_hold_child", str(program))) == (0, TERMINAL_RESERVED + "\n")
    finally:
        terminal.give_back()
    assert _free(program)
