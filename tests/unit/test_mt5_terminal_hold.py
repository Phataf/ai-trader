"""Le service réserve son terminal pour toute sa vie (ADR 0058, § 7, étapes 2 et 5 ; ADR 0055, § B3) : faux noyau.

Les essais du vrai verrou Windows sont dans ``test_mt5_terminal_hold_windows.py``.
"""

from __future__ import annotations

import ast
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.read_lock_support import fresh_name
from tests.terminal_hold_support import TwoLockKernel, machine_running, make_terminal
from traderia.control_service.xm_start import StartStep
from traderia.control_service.xm_start_refusal import KNOWN_OPEN, LOOK, refusal_words
from traderia.mt5 import read_lock
from traderia.mt5.host import HostUnreadableError, LocalMachine, ProcessIdentity
from traderia.mt5.read_lock import READINGS
from traderia.mt5.terminal_hold import (
    TERMINAL,
    TERMINAL_FOLDER_UNREADABLE,
    TERMINAL_LOCK_PREFIX,
    TERMINAL_LOCK_UNAVAILABLE,
    TERMINAL_NOT_ALONE,
    TERMINAL_NOT_RUNNING,
    TERMINAL_NOT_UNIQUE,
    TERMINAL_RESERVED,
    DesignatedTerminal,
    ServiceReadings,
    TerminalRefusedError,
    terminal_lock_name,
)
from traderia.runtime.xm_start_program import StartLock

pytestmark = pytest.mark.unit

SOURCES = Path(__file__).resolve().parents[2] / "src" / "traderia"
MAX_NAME = 100


@pytest.fixture(autouse=True)
def _never_the_production_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(read_lock, "READ_LOCK_NAME", fresh_name())


def readings_of(kernel: TwoLockKernel) -> StartLock:
    return ServiceReadings(kernel=lambda: kernel)


def terminal_of(kernel: TwoLockKernel, program: Path, machine: LocalMachine | None = None) -> StartLock:
    """Sauf mention, le terminal désigné est ouvert et seul."""
    return DesignatedTerminal(program, machine=machine or machine_running(program), kernel=lambda: kernel)


def refusal(gesture: Callable[[], object]) -> str:
    with pytest.raises(TerminalRefusedError) as refused:
        gesture()
    return refused.value.reason


def gestures(kernel: TwoLockKernel, wanted: str) -> list[str]:
    return [kind for call, kind in kernel.calls if call == wanted]


# --- le nom : le dossier réel, jamais son écriture --------------------------------------------------------------------


def test_two_ways_to_write_one_folder_give_one_name(tmp_path: Path) -> None:
    program = make_terminal(tmp_path, "one")
    detour = tmp_path / "one" / ".." / "one" / program.name
    assert terminal_lock_name(detour) == terminal_lock_name(program)


@pytest.mark.skipif(sys.platform == "win32", reason="un lien vers un fichier y demande un droit d'administrateur")
def test_a_link_to_the_program_gives_the_name_of_its_real_folder(tmp_path: Path) -> None:
    program = make_terminal(tmp_path, "one")
    link = tmp_path / "shortcut" / program.name
    link.parent.mkdir()
    link.symlink_to(program)
    assert terminal_lock_name(link) == terminal_lock_name(program)


def test_two_folders_give_two_names(tmp_path: Path) -> None:
    first, second = make_terminal(tmp_path, "one"), make_terminal(tmp_path, "two")
    assert terminal_lock_name(first) != terminal_lock_name(second)


def test_the_name_is_seen_by_every_session_and_shows_no_folder(tmp_path: Path) -> None:
    name = terminal_lock_name(make_terminal(tmp_path, "private-folder"))
    assert name.startswith("Global\\") and name.startswith(TERMINAL_LOCK_PREFIX)
    assert "\\" not in name.removeprefix("Global\\") and "private-folder" not in name
    assert len(name) < MAX_NAME


def test_an_unreadable_folder_refuses_before_any_lock(tmp_path: Path) -> None:
    kernel = TwoLockKernel()
    terminal = terminal_of(kernel, tmp_path / "absent" / "terminal64.exe")
    with pytest.raises(TerminalRefusedError) as refused:
        terminal.take()
    assert refused.value.reason == TERMINAL_FOLDER_UNREADABLE and kernel.calls == []
    assert refused.value.__suppress_context__ and "absent" not in repr(refused.value)  # aucun chemin au journal


def test_a_disk_that_numbers_no_folder_is_refused(tmp_path: Path) -> None:
    """Sans numéro, deux terminaux auraient le même nom."""
    program = make_terminal(tmp_path, "one")
    with pytest.MonkeyPatch.context() as patch, pytest.raises(TerminalRefusedError) as refused:
        patch.setattr(Path, "stat", lambda _: SimpleNamespace(st_dev=1, st_ino=0))
        terminal_lock_name(program)
    assert refused.value.reason == TERMINAL_FOLDER_UNREADABLE


# --- les deux verrous ensemble, dans un même programme ----------------------------------------------------------------


def test_one_program_holds_the_readings_and_its_terminal_together(tmp_path: Path) -> None:
    """Le verrou des lectures refusait toute seconde prise du même programme, quel que soit le nom."""
    kernel = TwoLockKernel()
    readings, terminal = readings_of(kernel), terminal_of(kernel, make_terminal(tmp_path, "one"))
    readings.take()
    terminal.take()
    assert kernel.calls == [("create", READINGS), ("create", TERMINAL)]
    readings.give_back()
    assert gestures(kernel, "release") == [READINGS]  # le terminal reste réservé
    terminal.give_back()
    assert gestures(kernel, "release") == gestures(kernel, "close") == [READINGS, TERMINAL]


def test_what_was_given_back_can_be_taken_again(tmp_path: Path) -> None:
    kernel, program = TwoLockKernel(), make_terminal(tmp_path, "one")
    for _ in range(2):
        readings, terminal = readings_of(kernel), terminal_of(kernel, program)
        readings.take()
        terminal.take()
        for _ in range(2):  # rendre deux fois ne rend rien de plus
            readings.give_back()
            terminal.give_back()
    assert gestures(kernel, "release") == [READINGS, TERMINAL] * 2


def test_a_reading_in_progress_refuses_the_service() -> None:
    kernel = TwoLockKernel(outcomes={READINGS: read_lock.WAIT_TIMEOUT})
    readings = readings_of(kernel)
    with pytest.raises(read_lock.ReadLockRefusedError) as refused:
        readings.take()
    readings.give_back()
    assert refused.value.reason == read_lock.READ_LOCK_HELD and gestures(kernel, "release") == []


@pytest.mark.parametrize(
    ("setting", "reason"),
    [
        pytest.param({"outcomes": {TERMINAL: read_lock.WAIT_TIMEOUT}}, TERMINAL_RESERVED, id="held-elsewhere"),
        pytest.param({"outcomes": {TERMINAL: read_lock.WAIT_FAILED}}, TERMINAL_LOCK_UNAVAILABLE, id="wait-failed"),
        pytest.param({"without_handle": frozenset({TERMINAL})}, TERMINAL_LOCK_UNAVAILABLE, id="access-refused"),
    ],
)
def test_a_terminal_that_cannot_be_reserved_keeps_nothing(tmp_path: Path, setting: dict[str, Any], reason: str) -> None:
    kernel = TwoLockKernel(**setting)
    readings, terminal = readings_of(kernel), terminal_of(kernel, make_terminal(tmp_path, "one"))
    readings.take()
    assert refusal(terminal.take) == reason
    assert ("create", TERMINAL) in kernel.calls  # Windows a répondu, pas seulement la marque de ce programme
    terminal.give_back()
    readings.give_back()
    assert gestures(kernel, "release") == [READINGS]


def test_the_same_terminal_is_not_reserved_twice_in_one_program(tmp_path: Path) -> None:
    kernel, program = TwoLockKernel(), make_terminal(tmp_path, "one")
    first, second = terminal_of(kernel, program), terminal_of(kernel, program)
    first.take()
    assert refusal(second.take) == refusal(first.take) == TERMINAL_RESERVED
    second.give_back()
    assert gestures(kernel, "release") == []  # celui qui a été refusé ne rend pas le verrou de l'autre
    first.give_back()
    assert gestures(kernel, "release") == [TERMINAL]


@pytest.mark.parametrize("session", [0, None])
def test_a_windows_service_session_is_refused(tmp_path: Path, session: int | None) -> None:
    terminal = terminal_of(TwoLockKernel(session=session), make_terminal(tmp_path, "one"))
    assert refusal(terminal.take) == TERMINAL_LOCK_UNAVAILABLE


def test_a_terminal_left_by_a_dead_program_is_taken_with_a_warning(tmp_path: Path) -> None:
    kernel, program = TwoLockKernel(outcomes={TERMINAL: read_lock.WAIT_ABANDONED}), make_terminal(tmp_path, "one")
    readings, terminal = readings_of(kernel), terminal_of(kernel, program)
    with capture_logs() as logs:
        readings.take()
        terminal.take()
    readings.give_back()
    terminal.give_back()
    assert [(log["log_level"], log.get("lock")) for log in logs] == [("warning", TERMINAL)]  # lequel des deux
    assert terminal_lock_name(program) not in repr(logs)


def test_only_the_main_thread_takes_a_lock(tmp_path: Path) -> None:
    """Pris par un fil qui finit, un verrou Windows se perdrait alors que le service vit encore."""
    kernel, raised = TwoLockKernel(), []
    locks = readings_of(kernel), terminal_of(kernel, make_terminal(tmp_path, "one"))

    def take_both() -> None:
        for lock in locks:
            try:
                lock.take()
            except RuntimeError as error:
                raised.append(type(error).__name__)

    worker = threading.Thread(target=take_both)
    worker.start()
    worker.join()
    assert raised == ["RuntimeError", "RuntimeError"] and kernel.calls == []


# --- le terminal désigné : ouvert, seul -------------------------------------------------------------------------------


def test_other_programs_of_the_machine_do_not_matter(tmp_path: Path) -> None:
    kernel, program = TwoLockKernel(), make_terminal(tmp_path, "one")
    terminal = terminal_of(kernel, program, machine_running("C:\\Windows\\explorer.exe", program))
    terminal.take()
    assert gestures(kernel, "release") == []
    terminal.give_back()


def test_a_closed_or_accompanied_terminal_is_refused_and_given_back(tmp_path: Path) -> None:
    mine, other = make_terminal(tmp_path, "one"), make_terminal(tmp_path, "two")
    gone = tmp_path / "gone" / mine.name
    cases = [
        (TERMINAL_NOT_RUNNING, machine_running()),
        (TERMINAL_NOT_RUNNING, machine_running(other)),
        (TERMINAL_NOT_ALONE, machine_running(mine, other)),
        (TERMINAL_NOT_ALONE, machine_running(mine, gone)),  # un terminal illisible n'est pas une absence
        (TERMINAL_NOT_UNIQUE, machine_running(mine, mine)),
    ]
    for reason, machine in cases:
        kernel = TwoLockKernel()
        assert refusal(terminal_of(kernel, mine, machine).take) == reason
        assert gestures(kernel, "create") == gestures(kernel, "release") == gestures(kernel, "close") == [TERMINAL]


def test_an_unreadable_machine_is_never_a_free_machine(tmp_path: Path) -> None:
    def unreadable() -> tuple[ProcessIdentity, ...]:
        raise HostUnreadableError("processus illisibles")

    kernel = TwoLockKernel()
    terminal = terminal_of(kernel, make_terminal(tmp_path, "one"), LocalMachine(identities=unreadable))
    with pytest.raises(HostUnreadableError):
        terminal.take()
    assert gestures(kernel, "release") == [TERMINAL]


# --- ce que l'écran dit -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("known_open", [False, True])
def test_a_frozen_service_is_looked_for_before_any_close_by_hand(known_open: bool) -> None:
    """Un service figé tient d'abord les lectures : c'est à cette étape que le suivant s'arrête, pas à son terminal."""
    first, *others = refusal_words(StartStep.READ_LOCK, known_open=known_open)
    assert "peut-être figé" in first and "Cherchez-le avant de fermer une position à la main" in first
    assert LOOK in others and (KNOWN_OPEN in others) is known_open
    assert "Un service figé garde tout : fermez-le" in " ".join(others)


# --- aucune sortie n'en dépend ----------------------------------------------------------------------------------------


def test_no_piece_of_the_loop_knows_the_reservation() -> None:
    """La boucle, ses étapes et l'envoi des sorties ne reçoivent rien d'elle : aucun ne peut donc l'attendre."""
    runtime = SOURCES / "runtime"
    assembly = runtime / "xm_assembly.py"
    pieces = {
        runtime / f"{node.module}.py"
        for node in ast.walk(ast.parse(assembly.read_text(encoding="utf-8")))
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module is not None
    }
    loop = {assembly, runtime / "xm_service.py", *pieces, *(SOURCES / "control_service").glob("*.py")}
    assert runtime / "xm_exits.py" in loop and SOURCES / "control_service" / "xm_loop.py" in loop
    assert [path.name for path in sorted(loop) if "terminal_hold" in path.read_text(encoding="utf-8")] == []
