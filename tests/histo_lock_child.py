"""Enfant du départ simultané de HISTO-XM (Windows) : son entrée réelle, avec le nom de test et un banc à compteurs, sur
le modèle de ``tests.read_lock_entry_child``.

``python -m tests.histo_lock_child histo <nom> <événement> <fichier des marques>``

Le banc pose le nom de test et le vrai noyau (session fixée à 1), puis remplace le contrôle du dossier, la
configuration, la table des processus et le paquet par des compteurs écrits dans le fichier des marques. Le contrôle du
dossier, premier geste après le verrou, retient celui-ci 1,5 s puis refuse : le gagnant ne va pas plus loin et n'écrit
rien. L'horloge de l'entrée est fixée un mercredi en séance : avec celle du poste, le refus hors séance, antérieur au
verrou, ferait dépendre le résultat du jour et de l'heure du test.
"""

from __future__ import annotations

import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, NoReturn

import pytest

from tests.read_lock_support import open_event, real_kernel, wait_event
from traderia.core.ports import FixedClock
from traderia.mt5 import histo_launch, read_lock
from traderia.observability.logging import configure_logging

HOLD_SECONDS: Final = 1.5
LAUNCHED_AT: Final = datetime(2026, 1, 7, 10, 0, tzinfo=UTC)  # mercredi, 12:00 à l'heure du serveur
ARGUMENTS: Final = (
    "--accounts=absent.yaml",
    "--compliance=absent.yaml",
    "--server-utc-offset-seconds=7200",
    "--server-offset-measured-at=2026-01-05T10:00:00Z",
)


def main(argv: list[str]) -> int:
    _entry, name, event_name, target = argv
    marks = Path(target)
    configure_logging(service="histo-lock-child", level="WARNING", stream=sys.stderr)
    kernel = real_kernel()

    def mark(what: str) -> None:
        with marks.open("a", encoding="utf-8") as stream:
            stream.write(what + "\n")

    def folder(*_args: object) -> NoReturn:
        mark("folder")
        time.sleep(HOLD_SECONDS)
        raise histo_launch._RefusedError("DESTINATION_EXISTS")

    def reached(what: str) -> object:
        def stop(*_args: object) -> NoReturn:
            mark(what)
            raise AssertionError(what)

        return stop

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(read_lock, "READ_LOCK_NAME", name)
        patch.setattr(read_lock, "_kernel", lambda: kernel)
        patch.setattr(histo_launch, "_clock", lambda: FixedClock(LAUNCHED_AT))
        patch.setattr(histo_launch, "destination", folder)
        for what in ("_configuration", "local_machine", "local_processes", "load_official_module"):
            patch.setattr(histo_launch, what, reached(what))
        event = open_event(event_name)
        sys.stdout.write("ready\n")
        sys.stdout.flush()
        wait_event(event)
        return histo_launch.main(list(ARGUMENTS))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
