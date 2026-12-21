"""Enfant des tests du vrai mutex (Windows) : ``python -m tests.read_lock_child <mode> <nom> [<événement>]``.

- ``race`` : écrit « ready », attend l'événement nommé, essaie le verrou, écrit « acquired » ou le motif du refus,
  garde le verrou 1 s, le rend.
- ``hold`` : prend le verrou, écrit « held <pid> », puis attend d'être tué par le test.
- ``exit`` : prend le verrou, écrit « held <pid> », attend une ligne sur l'entrée standard, puis sort par ``os._exit``
  sans le rendre.

Le pid écrit est celui de l'interpréteur qui tient le verrou : sous Windows, le ``python.exe`` d'un venv n'est qu'un
relais qui lance l'interpréteur dans un processus enfant.
"""

from __future__ import annotations

import os
import sys
import time
from typing import Final

from tests.read_lock_support import open_event, real_kernel, wait_event
from traderia.mt5 import read_lock
from traderia.observability.logging import configure_logging

HOLD_SECONDS: Final = 1.0
KILL_WAIT_SECONDS: Final = 60.0


def _say(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def main(argv: list[str]) -> int:
    mode, name = argv[0], argv[1]
    configure_logging(service="read-lock-child", level="WARNING", stream=sys.stderr)
    kernel = real_kernel()
    if mode == "race":
        event = open_event(argv[2])
        _say("ready")
        wait_event(event)
        try:
            taken = read_lock.acquire(name, kernel)
        except read_lock.ReadLockRefusedError as refused:
            _say(refused.reason)
            return 0
        _say("acquired")
        time.sleep(HOLD_SECONDS)
        read_lock.release(taken)
        return 0
    read_lock.acquire(name, kernel)
    _say(f"held {os.getpid()}")
    if mode == "exit":
        sys.stdin.readline()
        os._exit(0)
    time.sleep(KILL_WAIT_SECONDS)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
