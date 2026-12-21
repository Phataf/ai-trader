"""HISTO-XM sous Windows, marqueur ``windows`` : le vrai mutex, avec des noms de test seulement, et la vraie lecture de
l'élévation du processus.

De deux départs simultanés par les entrées réelles, un seul passe le verrou ; le perdant n'a regardé ni le dossier, ni
la configuration, ni la table des processus, ni le paquet. Un détenteur tué laisse passer le suivant.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final

import pytest

from tests.read_lock_support import (
    close_handle,
    finish,
    fresh_name,
    holder_pid,
    open_process,
    real_kernel,
    start_child,
    terminate_process,
    wait_process,
)
from tests.unit.test_mt5_histo_launch import Launch
from tests.unit.test_mt5_read_lock_windows import _race
from traderia.mt5 import histo_launch, read_lock

pytestmark = [pytest.mark.unit, pytest.mark.windows]

type Outcome = tuple[int, list[str], list[str]]

LOSER: Final[Outcome] = (1, [read_lock.READ_LOCK_HELD], [])
HISTO_WINNER: Final[Outcome] = (1, ["DESTINATION_EXISTS"], ["folder"])
OTHER_WINNER: Final[Outcome] = (1, ["CONFIGURATION_REFUSED"], ["configuration"])


@pytest.mark.parametrize(
    ("module", "entry", "winner"),
    [
        ("histo_lock_child", "histo", HISTO_WINNER),
        ("read_lock_entry_child", "launcher", OTHER_WINNER),
        ("read_lock_entry_child", "d12", OTHER_WINNER),
    ],
    ids=["histo", "launcher", "d12"],
)
def test_of_two_simultaneous_entries_exactly_one_reads(
    tmp_path: Path, module: str, entry: str, winner: Outcome
) -> None:
    marks = (tmp_path / "histo.marks", tmp_path / "other.marks")
    outputs = _race(
        fresh_name(),
        ("histo_lock_child", "histo", (str(marks[0]),)),
        (module, entry, (str(marks[1]),)),
    )
    first, second = (
        (code, json.loads(out)["reasons"], path.read_text("utf-8").split() if path.exists() else [])
        for path, (code, out) in zip(marks, outputs, strict=True)
    )
    assert (first, second) in [(HISTO_WINNER, LOSER), (LOSER, winner)], (first, second)


def test_the_elevation_of_this_process_is_readable() -> None:
    assert isinstance(histo_launch.console_elevated(), bool)


def test_a_killed_holder_lets_the_next_reading_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    launch = Launch(tmp_path, monkeypatch, capsys)
    name, kernel = fresh_name(), real_kernel()
    monkeypatch.setattr(read_lock, "READ_LOCK_NAME", name)
    monkeypatch.setattr(read_lock, "_kernel", lambda: kernel)
    child = start_child("read_lock_child", "hold", name)
    holder = open_process(holder_pid(child))
    try:
        assert launch.refused()["reasons"] == [read_lock.READ_LOCK_HELD]
    finally:
        terminate_process(holder)
        wait_process(holder)
        close_handle(holder)
        finish(child)
    assert launch.module.calls == []
    assert launch.run()[1]["result"] == "publié"
