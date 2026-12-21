"""Lecteur des lignes de commande du poste (``traderia.mt5.process_lines`` ; fiche D12, § 7 bis).

Hors de Windows, il refuse : une liste illisible n'est jamais « rien en cours ». Sous Windows, il ne lit que la table
du poste, sans rien lancer : on y retrouve son propre processus, avec une ligne lisible. Les règles d'exclusion se
prouvent ailleurs, sur des tables synthétiques (``test_mt5_d12_launch.py``).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from traderia.mt5 import process_lines as lines
from traderia.mt5.host import HostUnreadableError

pytestmark = pytest.mark.unit


@pytest.mark.skipif(sys.platform == "win32", reason="hors de Windows seulement")
def test_outside_windows_the_table_is_unreadable() -> None:
    with pytest.raises(HostUnreadableError):
        lines.process_lines()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows")
def test_on_windows_its_own_process_is_read_with_its_command_line() -> None:
    found = {line.pid: line for line in lines.process_lines()}
    own = found[os.getpid()]
    assert Path(own.image).name.lower().startswith("python")
    assert isinstance(own.command_line, str) and own.command_line.strip()


def test_a_size_outside_the_bounds_is_unreadable() -> None:
    def query(handle: object, kind: int, buffer: object, length: int, size: object) -> int:
        return 0  # taille rendue : 0, sous celle d'un en-tête

    assert lines._command_line(query, object()) is None


def test_the_module_writes_nothing_and_never_logs_a_line() -> None:
    source = Path(lines.__file__).read_text("utf-8")
    for word in ("structlog", "logging", "print(", "write_text", "open("):
        assert word not in source
