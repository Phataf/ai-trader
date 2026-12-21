"""Enfant du tour B4 (Windows) : l'entrée réelle du lanceur ou de D12, avec le nom de test et un banc à compteurs.

``python -m tests.read_lock_entry_child <launcher|d12> <nom> <événement> <fichier des marques>``

Le banc pose le nom de test et le vrai noyau (session fixée à 1), puis remplace la lecture de la configuration, le
chargement du paquet et les lectures de la table des processus par des compteurs écrits dans le fichier des marques. La
configuration retient le verrou 1,5 s, puis refuse (``CONFIGURATION_REFUSED``) : le gagnant ne va pas plus loin.
L'enfant écrit « ready », attend l'événement nommé, appelle ``main`` ; le rapport JSON suit sur la sortie standard.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Final, NoReturn

import pytest

from tests.read_lock_support import open_event, real_kernel, wait_event
from traderia.mt5 import d12_launch, observation_launch, read_lock
from traderia.observability.logging import configure_logging

CONFIGURATION_HOLD_SECONDS: Final = 1.5
ENTRIES: Final[dict[str, ModuleType]] = {"launcher": observation_launch, "d12": d12_launch}


def _mark(marks: Path, what: str) -> None:
    with marks.open("a", encoding="utf-8") as stream:
        stream.write(what + "\n")


def main(argv: list[str]) -> int:
    entry, name, event_name, marks = ENTRIES[argv[0]], argv[1], argv[2], Path(argv[3])
    configure_logging(service="read-lock-entry-child", level="WARNING", stream=sys.stderr)
    kernel = real_kernel()

    def configuration(*_args: object) -> NoReturn:
        _mark(marks, "configuration")
        time.sleep(CONFIGURATION_HOLD_SECONDS)
        raise entry._RefusedError("CONFIGURATION_REFUSED")

    def table(*_args: object) -> NoReturn:
        _mark(marks, "table")
        raise AssertionError("table des processus lue")

    def package() -> NoReturn:
        _mark(marks, "package")
        raise AssertionError("paquet chargé")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(read_lock, "READ_LOCK_NAME", name)
        patch.setattr(read_lock, "_kernel", lambda: kernel)
        patch.setattr(entry, "_configuration", configuration)
        patch.setattr(entry, "local_machine", table)
        patch.setattr(entry, "load_official_module", package)
        if entry is d12_launch:
            patch.setattr(entry, "local_processes", table)
        event = open_event(event_name)
        sys.stdout.write("ready\n")
        sys.stdout.flush()
        wait_event(event)
        return int(entry.main(["--accounts", "absent.yaml", "--compliance", "absent.yaml"]))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
