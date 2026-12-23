"""L'écran ne retient jamais un programme (constat du 23/12 : un texte sélectionné a retenu le service 59 secondes).

Chaque ligne va d'abord au fichier. L'écran a son propre fil et une file bornée : une ligne de trop n'est perdue que
pour lui, et comptée. Les deux chemins passent par le filtre des secrets.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

import pytest
import typer

from traderia.core.ports import SecretValue
from traderia.observability import console
from traderia.observability.console import UnblockedConsole, unblocked_console
from traderia.observability.logging import configure_logging, get_logger

pytestmark = pytest.mark.unit

AT = datetime(2026, 12, 24, 12, 41, 3, tzinfo=UTC)
SOON = 10.0  # secondes : bien plus que nécessaire, bien moins qu'un blocage
SECRET = "correct-horse-battery"


class StuckScreen(io.StringIO):
    """Un écran dont l'écriture ne revient pas tant que ``moves`` n'est pas levé."""

    def __init__(self) -> None:
        super().__init__()
        self.moves = threading.Event()
        self.reached = threading.Event()

    def write(self, text: str) -> int:
        self.reached.set()
        self.moves.wait()
        return super().write(text)


@pytest.fixture
def stuck(monkeypatch: pytest.MonkeyPatch) -> Iterator[StuckScreen]:
    screen = StuckScreen()
    monkeypatch.setattr(console, "SCREEN_WAIT_SECONDS", 0.2)
    yield screen
    screen.moves.set()


@pytest.fixture
def screen() -> io.StringIO:
    return io.StringIO()


@contextmanager
def shown_on(screen: io.StringIO) -> Iterator[UnblockedConsole]:
    """Les flux standard vont à ``screen``, posés ici : pytest remet les siens entre la préparation et l'essai."""
    with redirect_stdout(screen), redirect_stderr(screen), unblocked_console() as active:
        yield active


def journal(tmp_path: Path) -> Path:
    return tmp_path / "journaux" / "sim-s02-service.log"


def keep(active: UnblockedConsole, path: Path) -> None:
    configure_logging(service="essai", scrubber=active.scrubber)
    active.keep_in(path, title="traderia-runtime, session sim-s02", at=AT)


# --- un écran bloqué --------------------------------------------------------------------------------------------------


def test_a_screen_whose_write_never_returns_holds_nothing(stuck: StuckScreen, tmp_path: Path) -> None:
    path, count = journal(tmp_path), 3 * console.SCREEN_LINES
    began = time.monotonic()
    with shown_on(stuck) as active:
        keep(active, path)
        for number in range(count):
            get_logger("essai").info("tick", n=number)
        typer.echo("Session sim-s02 commencée.")
        assert stuck.reached.wait(SOON)
    assert time.monotonic() - began < SOON
    lines = path.read_text(encoding="utf-8").splitlines()
    kept = [json.loads(line) for line in lines if line.startswith("{")]
    assert [line["n"] for line in kept if line["event"] == "tick"] == list(range(count))
    assert "Session sim-s02 commencée." in lines
    (dropped,) = [line for line in kept if line["event"] == "screen.lines_dropped"]
    assert dropped["count"] > 0


def test_the_screen_says_how_many_lines_it_missed_once_it_moves(stuck: StuckScreen, tmp_path: Path) -> None:
    with shown_on(stuck) as active:
        keep(active, journal(tmp_path))
        typer.echo("première")
        assert stuck.reached.wait(SOON)
        for number in range(console.SCREEN_LINES + 7):
            typer.echo(f"ligne {number}")
        missed = active.dropped
        assert missed >= 7
        stuck.moves.set()
        assert active.drained(SOON)
    shown = stuck.getvalue().splitlines()
    assert "ligne 0" in shown
    assert any(line.startswith(f"[écran] {missed} ligne(s) non affichée(s)") for line in shown)


def test_a_screen_that_fails_stops_nothing(tmp_path: Path) -> None:
    class ClosedScreen(io.StringIO):
        def write(self, text: str) -> int:
            raise OSError(22, "fenêtre fermée")

    with shown_on(ClosedScreen()) as active:
        keep(active, journal(tmp_path))
        for number in range(5):
            typer.echo(f"ligne {number}")
        assert active.drained(SOON)
    assert "ligne 4" in journal(tmp_path).read_text(encoding="utf-8").splitlines()


class EchoingScreen(io.StringIO):
    """Un écran dont l'écriture en provoque une autre, comme un objet ramassé à ce moment-là : elle vient de son fil."""

    def __init__(self) -> None:
        super().__init__()
        self.stream: TextIO | None = None

    def write(self, text: str) -> int:
        if self.stream is not None and "dernière" in text:
            self.stream.write("différée\n")
        return super().write(text)


def test_a_line_written_by_the_screen_thread_at_the_very_end_is_in_the_file(tmp_path: Path) -> None:
    screen = EchoingScreen()
    with shown_on(screen) as active:
        keep(active, journal(tmp_path))
        screen.stream = sys.stderr
        typer.echo("dernière")
    lines = journal(tmp_path).read_text(encoding="utf-8").splitlines()
    assert lines.count("dernière") == 1 and lines.count("différée") == 1


def test_a_postponed_line_that_another_thread_took_first_is_no_error(
    screen: io.StringIO, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class JustEmptied(deque[Any]):
        """Une ligne attendait à la question ; un autre fil l'a prise avant le retrait."""

        def __bool__(self) -> bool:
            return True

    with shown_on(screen) as active:
        keep(active, journal(tmp_path))
        monkeypatch.setattr(active, "_postponed", JustEmptied())
        typer.echo("suivante")
    assert "suivante" in journal(tmp_path).read_text(encoding="utf-8").splitlines()


UNREAD = """
import sys
from datetime import UTC, datetime
from pathlib import Path
from traderia.observability.console import unblocked_console
from traderia.observability.logging import configure_logging, get_logger
with unblocked_console() as active:
    configure_logging(service="essai", scrubber=active.scrubber)
    active.keep_in(Path(sys.argv[1]), title="essai", at=datetime.now(UTC))
    for number in range(2000):
        get_logger("essai").info("tick", n=number, filler="x" * 300)
    print("fini")
"""


def test_a_real_process_ends_even_if_nobody_reads_its_output(tmp_path: Path) -> None:
    """Le tuyau se remplit, puis l'écriture du système ne revient plus, comme une fenêtre où un texte est choisi."""
    path = tmp_path / "essai.log"
    child = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", UNREAD, str(path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    try:
        assert child.wait(timeout=60) == 0
    finally:
        child.kill()
        child.communicate()
    lines = path.read_text(encoding="utf-8").splitlines()
    assert sum('"event": "tick"' in line for line in lines) == 2000
    assert "fini" in lines


WITHOUT = """
import sys
from pathlib import Path
from traderia.observability.logging import configure_logging, get_logger
configure_logging(service="essai")
for number in range(2000):
    get_logger("essai").info("tick", n=number, filler="x" * 300)
    Path(sys.argv[1]).write_text(str(number), encoding="utf-8")
"""


def test_without_this_module_the_same_process_stays_blocked(tmp_path: Path) -> None:
    """Témoin : l'essai précédent sait voir le blocage. Le compte s'arrête bien avant la fin et n'avance plus."""
    path = tmp_path / "compte.txt"
    child = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", WITHOUT, str(path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    try:
        began = time.monotonic()
        while not path.exists() and time.monotonic() - began < 60:
            time.sleep(0.05)
        time.sleep(2)
        reached = path.read_text(encoding="utf-8")
        time.sleep(2)
        assert child.poll() is None
        assert path.read_text(encoding="utf-8") == reached and int(reached) < 1999
    finally:
        child.kill()
        child.communicate()


# --- le fichier -------------------------------------------------------------------------------------------------------


def test_each_line_is_in_the_file_before_the_program_goes_on(stuck: StuckScreen, tmp_path: Path) -> None:
    with shown_on(stuck) as active:
        keep(active, journal(tmp_path))
        typer.echo("tout de suite")
        assert "tout de suite" in journal(tmp_path).read_text(encoding="utf-8").splitlines()


def test_a_second_start_adds_to_the_file_after_a_clear_first_line(screen: io.StringIO, tmp_path: Path) -> None:
    path = journal(tmp_path)
    for text in ("premier passage", "second passage"):
        with shown_on(screen) as active:
            keep(active, path)
            typer.echo(text)
    lines = path.read_text(encoding="utf-8").splitlines()
    title = "traderia-runtime, session sim-s02"
    first = f"===== Démarrage : {title} ; 2026-12-24T12:41:03Z ; processus {os.getpid()} ====="
    assert lines == [first, "premier passage", first, "second passage"]
    assert screen.getvalue().splitlines() == lines


def test_a_line_cut_by_a_dead_process_does_not_swallow_the_first_line(screen: io.StringIO, tmp_path: Path) -> None:
    path = journal(tmp_path)
    path.parent.mkdir()
    path.write_text('{"event": "ti', encoding="utf-8")
    with shown_on(screen) as active:
        keep(active, path)
    cut, first = path.read_text(encoding="utf-8").splitlines()
    assert cut == '{"event": "ti' and first.startswith("===== Démarrage : ")


def test_a_file_that_cannot_be_opened_is_an_error_before_anything_starts(screen: io.StringIO, tmp_path: Path) -> None:
    (tmp_path / "journaux").write_text("un fichier, pas un dossier", encoding="utf-8")
    with shown_on(screen) as active, pytest.raises(OSError):
        keep(active, journal(tmp_path))


# --- avant de connaître la session, puis après la fin -----------------------------------------------------------------


def test_a_message_without_a_file_still_reaches_the_screen(screen: io.StringIO) -> None:
    with shown_on(screen):
        typer.echo("Refus : session inconnue", err=True)
    assert screen.getvalue() == "Refus : session inconnue\n"


def test_a_message_without_a_file_never_hangs_the_exit(stuck: StuckScreen) -> None:
    began = time.monotonic()
    with pytest.raises(SystemExit) as left, shown_on(stuck):
        typer.echo("Refus : session inconnue", err=True)
        raise SystemExit(1)
    assert left.value.code == 1 and time.monotonic() - began < SOON


def test_the_real_streams_come_back_at_the_end(screen: io.StringIO, tmp_path: Path) -> None:
    with redirect_stdout(screen), redirect_stderr(screen):
        with unblocked_console() as active:
            keep(active, journal(tmp_path))
            assert sys.stdout is not screen and sys.stderr is not screen
        assert sys.stdout is screen and sys.stderr is screen
    get_logger("essai").info("late")  # une ligne tardive n'échoue pas
    assert '"event": "late"' in screen.getvalue()


# --- secrets ----------------------------------------------------------------------------------------------------------


def test_the_filter_covers_the_file_and_the_screen(screen: io.StringIO, tmp_path: Path) -> None:
    token = "ghp_" + "a1B2" * 9
    with shown_on(screen) as active:
        keep(active, journal(tmp_path))
        active.scrubber.register(SecretValue(SECRET))
        typer.echo(f"message simple avec {SECRET} et {token}")
        sys.stderr.write(f"écriture directe : {SECRET}\n")
        get_logger("essai").error("broker said", reply=f"mot {SECRET}", password="clair")
    for text in (journal(tmp_path).read_text(encoding="utf-8"), screen.getvalue()):
        assert SECRET not in text and token not in text and "clair" not in text
        assert text.count("[REDACTED:registered]") == 3 and "[REDACTED:github-token]" in text


def test_a_secret_written_in_two_pieces_is_still_filtered(screen: io.StringIO, tmp_path: Path) -> None:
    with shown_on(screen) as active:
        keep(active, journal(tmp_path))
        active.scrubber.register(SecretValue(SECRET))
        sys.stdout.write(f"début {SECRET[:7]}")
        sys.stdout.write(f"{SECRET[7:]} fin\n")
    for text in (journal(tmp_path).read_text(encoding="utf-8"), screen.getvalue()):
        assert SECRET not in text and "début [REDACTED:registered] fin" in text


# --- une erreur qui remonte -------------------------------------------------------------------------------------------


class KnownError(Exception):
    pass


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        pytest.param(KnownError("session absente"), "Arrêt : KnownError, session absente.", id="known"),
        pytest.param(ValueError("127.0.0.1"), "Arrêt : ValueError, imprévue, à test_console", id="other"),
        pytest.param(KeyboardInterrupt(), "Arrêt : Ctrl+C.", id="ctrl-c"),
    ],
)
def test_an_error_is_told_in_one_line_and_python_adds_no_trace(
    screen: io.StringIO,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
    shown: str,
) -> None:
    before: list[BaseException] = []
    monkeypatch.setattr(sys, "excepthook", lambda kind, found, trace: before.append(found))
    with (
        pytest.raises(type(error)),
        redirect_stdout(screen),
        redirect_stderr(screen),
        unblocked_console(told=(KnownError,)) as active,
    ):
        keep(active, journal(tmp_path))
        raise error
    for text in (journal(tmp_path).read_text(encoding="utf-8"), screen.getvalue()):
        assert shown in text and "Traceback" not in text
        assert "127.0.0.1" not in text
    other = RuntimeError("une autre erreur")
    sys.excepthook(type(error), error, None)
    sys.excepthook(RuntimeError, other, None)
    assert before == [other]  # seule la trace déjà dite est retenue
