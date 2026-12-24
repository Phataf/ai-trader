"""Le service simulé et le producteur, par leur vraie commande, devant un écran qui ne répond plus.

La base est en mémoire et rien ne part vers un courtier : tout est ``SIMULATED``.
"""

from __future__ import annotations

import io
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.simulated_service_support import ROOT, Bench
from tests.simulation_support import SESSION
from tests.unit.test_runtime_entry_point import FILE, Desk
from traderia import strategy_runtime
from traderia.config.loading import ConfigError
from traderia.mt5.simulation_stop import SIMULATION_STATE
from traderia.observability import console
from traderia.observability.console import SESSION_JOURNALS
from traderia.runtime import entry_point

pytestmark = pytest.mark.unit

SERVICE = "traderia.runtime.entry_point"
PRODUCER = "traderia.strategy_runtime"
CHILD = """
import importlib, sys, threading
class Stuck:
    encoding = "utf-8"
    def write(self, text):
        threading.Event().wait()
    def flush(self):
        pass
sys.stdout = sys.stderr = Stuck()
importlib.import_module(sys.argv.pop(1)).main()
"""
IN_ONE_PROCESS = {SERVICE: entry_point.main, PRODUCER: strategy_runtime.main}


def run(folder: Path, module: str, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, "-X", "utf8", "-c", CHILD, module, *arguments],
        cwd=folder,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )


@contextmanager
def a_screen(*, stuck: bool) -> Iterator[io.StringIO]:
    """``stuck`` : une écriture n'y revient pas avant la fin de l'essai."""
    moves = threading.Event()

    class Screen(io.StringIO):
        def write(self, text: str) -> int:
            if stuck:
                moves.wait()
            return super().write(text)

    screen = Screen()
    try:
        with redirect_stdout(screen), redirect_stderr(screen):
            yield screen
    finally:
        moves.set()


CASES = [
    pytest.param(SERVICE, ("start",), 2, "Missing option", id="service-without-session"),
    pytest.param(SERVICE, ("start", "--session", "ailleurs/sim-s02.yaml"), 1, "Refus : ", id="service-bad-file"),
    pytest.param(PRODUCER, (), 2, "required: session", id="producer-without-session"),
    pytest.param(PRODUCER, ("ailleurs/sim-s02.yaml",), 1, "Arrêt : ConfigError, ", id="producer-bad-file"),
]


@pytest.mark.parametrize(("module", "arguments", "code", "words"), CASES)
@pytest.mark.parametrize("stuck", [False, True], ids=["free-screen", "blocked-screen"])
def test_an_error_before_the_session_is_known_reaches_the_screen_and_ends(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    module: str,
    arguments: tuple[str, ...],
    code: int,
    words: str,
    stuck: bool,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(console, "SCREEN_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(sys, "excepthook", lambda *_: None)
    monkeypatch.setattr(sys, "argv", ["commande", *arguments])
    with a_screen(stuck=stuck) as screen, pytest.raises((SystemExit, ConfigError)) as left:
        IN_ONE_PROCESS[module]()
    assert not isinstance(left.value, SystemExit) or left.value.code == code
    assert stuck or (words in screen.getvalue() and "Traceback" not in screen.getvalue())
    assert list(tmp_path.iterdir()) == []  # aucune session connue : aucun fichier


@pytest.mark.parametrize(
    ("module", "arguments", "code"),
    [
        pytest.param(SERVICE, ("start",), 2, id="service-without-session"),
        pytest.param(PRODUCER, ("ailleurs/sim-s02.yaml",), 1, id="producer-bad-file"),
    ],
)
def test_a_blocked_screen_never_hangs_the_end_of_the_real_process(
    tmp_path: Path, module: str, arguments: tuple[str, ...], code: int
) -> None:
    """La fin de Python compte aussi : elle ne doit attendre ni l'écran, ni le fil qui y écrit."""
    assert run(tmp_path, module, *arguments).returncode == code


def test_the_journals_live_with_the_state_of_the_simulation() -> None:
    assert SESSION_JOURNALS == SIMULATION_STATE / "journaux"


def test_a_whole_session_ends_in_front_of_a_blocked_screen(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(ROOT)
    desk = Desk(Bench(monkeypatch, tmp_path))
    desk.bench.sign(SESSION)
    desk.at = {2: lambda: desk.bench.publish(SESSION), 6: lambda: desk.bench.service().request_stop(SESSION)}
    monkeypatch.setattr(entry_point, "opened_service", desk.opened)
    monkeypatch.setattr(entry_point, "time", SimpleNamespace(sleep=desk.sleep))
    monkeypatch.setattr(entry_point, "SESSION_JOURNALS", tmp_path / "journaux")
    monkeypatch.setattr(console, "SCREEN_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(sys, "argv", ["traderia-runtime", "start", "--session", FILE])
    with a_screen(stuck=True), pytest.raises(SystemExit) as left:
        entry_point.main()
    assert left.value.code == 0
    lines = (tmp_path / "journaux" / f"{SESSION}-service.log").read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith(f"===== Démarrage : traderia-runtime, session {SESSION} ; ")
    said = [line for line in lines if line.startswith(("Session ", "Limites "))]
    assert said[0].startswith(f"Session {SESSION} commencée.")
    assert said[1] == f"Session {SESSION} : session finie. Reste : positions 0, ordres 0, issues inconnues 0."
    assert len(said) == 4
    assert any('"event": "order_command_issued"' in line for line in lines)
    assert '"event": "screen.lines_dropped"' in lines[-1]
