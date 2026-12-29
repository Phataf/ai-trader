"""Enfant des essais du vrai verrou (Windows) : ``python -m tests.terminal_hold_child <programme du terminal>``.

Il réserve le terminal, écrit « held <pid> », puis attend d'être tué : c'est un programme figé. Refusé, il écrit le
motif et sort.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Final

from tests.read_lock_support import real_kernel
from tests.terminal_hold_support import machine_running
from traderia.mt5.terminal_hold import DesignatedTerminal, TerminalRefusedError

KILL_WAIT_SECONDS: Final = 60.0


def main(argv: list[str]) -> int:
    program = Path(argv[0])
    terminal = DesignatedTerminal(program, machine=machine_running(program), kernel=real_kernel)
    try:
        terminal.take()
    except TerminalRefusedError as refused:
        sys.stdout.write(refused.reason + "\n")
        return 0
    try:
        sys.stdout.write(f"held {os.getpid()}\n")
        sys.stdout.flush()
        time.sleep(KILL_WAIT_SECONDS)
    finally:
        terminal.give_back()
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
