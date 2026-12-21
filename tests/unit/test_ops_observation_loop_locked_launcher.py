"""Lanceur illisible au moment de son empreinte (corrections avant lancement, O1 de la relecture du correctif n°155).

Entre le test d'existence et l'ouverture en flux, un lanceur verrouillé par un autre processus ne doit pas faire
échouer la boucle en exception : l'empreinte est absente, donc ``EMPREINTE_LANCEUR``, code 2, sans passage. Le banc
garde le fichier ouvert sans partage le temps de l'exécution.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.ops_loop_support import WINDOWS, Bench

pytestmark = [pytest.mark.unit, WINDOWS]

_GENERIC_READ = 0x80000000
_OPEN_EXISTING = 3
_NO_SHARING = 0


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    # Test littéral de plateforme : mypy élague cette branche sous --platform linux (n°159).
    if sys.platform == "win32":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.restype = ctypes.c_void_p
        kernel32.CreateFileW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.CreateFileW(str(path), _GENERIC_READ, _NO_SHARING, None, _OPEN_EXISTING, 0, None)
        assert handle not in (None, ctypes.c_void_p(-1).value), ctypes.get_last_error()
        try:
            yield
        finally:
            kernel32.CloseHandle(handle)
    else:
        pytest.fail("Windows uniquement")


def test_a_locked_launcher_refuses_to_start_without_an_exception(tmp_path: Path) -> None:
    bench = Bench(tmp_path, expected_launcher_sha="0" * 64)
    with _locked(bench.launcher):
        result = bench.run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "EMPREINTE_LANCEUR", 0)
