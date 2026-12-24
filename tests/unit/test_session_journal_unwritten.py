"""Le journal d'une session ne s'écrit plus, ou le disque est presque plein : plus aucune entrée, les sorties partent,
et cela se voit. Jamais un service qui continue en silence.

La base est en mémoire et rien ne part vers un courtier : tout est ``SIMULATED``.
"""

from __future__ import annotations

import errno
import io
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from tests.simulated_service_support import Bench
from tests.simulation_support import SESSION
from traderia.core.contracts import HoldingRules, TradeIntent
from traderia.core.contracts.enums import CommandStatus
from traderia.observability import console
from traderia.observability.console import MIN_FREE_BYTES, JournalUnavailableError, UnblockedConsole, unblocked_console
from traderia.observability.logging import configure_logging, get_logger
from traderia.runtime.journal_guard import GuardedIntents, JournalUnwrittenError
from traderia.storage.db.service_states import BeatStatus
from traderia.strategies.producer import IntentProducer
from traderia.strategy_runtime import producer

pytestmark = pytest.mark.unit

AT = datetime(2026, 12, 24, 12, 41, 3, tzinfo=UTC)


class Disk:
    """Le disque du poste : plein sur demande, avec la place restante que l'essai choisit."""

    def __init__(self) -> None:
        self.full = False
        self.free = MIN_FREE_BYTES
        self.writes = console._append

    def append(self, raw: io.FileIO, data: bytes) -> None:
        if self.full:
            raise OSError(errno.ENOSPC, "No space left on device")
        self.writes(raw, data)


@pytest.fixture
def disk(monkeypatch: pytest.MonkeyPatch) -> Disk:
    made = Disk()
    monkeypatch.setattr(console, "_append", made.append)
    monkeypatch.setattr(console, "free_bytes", lambda _: made.free)
    return made


@contextmanager
def session(folder: Path) -> Iterator[tuple[UnblockedConsole, io.StringIO]]:
    screen = io.StringIO()
    with redirect_stdout(screen), redirect_stderr(screen), unblocked_console() as active:
        active.keep_in(folder / "service.log", title="essai", at=AT)
        configure_logging(service="essai", scrubber=active.scrubber)
        yield active, screen


def written(folder: Path) -> list[str]:
    return (folder / "service.log").read_text(encoding="utf-8").splitlines()


# --- le fichier ----------------------------------------------------------------------------------------------------


def test_a_full_disk_holds_the_entries_and_is_told_then_everything_resumes(tmp_path: Path, disk: Disk) -> None:
    log = get_logger("essai")
    with session(tmp_path) as (active, screen):
        assert active.entries_held() is None
        disk.full = True
        for number in range(3):
            log.info("tick", n=number)  # aucune erreur chez celui qui écrit
        assert active.entries_held() == "JOURNAL_UNWRITTEN"
        assert active.drained(5)
        assert screen.getvalue().count("[journal] ") == 1 and "aucune nouvelle entrée" in screen.getvalue()
        assert screen.getvalue().count('"event": "tick"') == 3  # l'écran a gardé ce que le fichier n'a pas
        disk.full = False
        log.info("back")
        assert active.entries_held() is None
        assert active.drained(5) and "[journal] écrit de nouveau" in screen.getvalue()
    first, missing, back = written(tmp_path)
    assert first.startswith("===== Démarrage : essai")
    assert '"count": 3' in missing and '"event": "journal.lines_missing"' in missing
    assert '"event": "back"' in back


def test_a_line_cut_by_the_failure_never_joins_the_next_one(
    tmp_path: Path, disk: Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    def half(raw: io.FileIO, data: bytes) -> None:
        raw.write(data[: len(data) // 2])
        raise OSError(errno.ENOSPC, "No space left on device")

    with session(tmp_path):
        monkeypatch.setattr(console, "_append", half)
        get_logger("essai").info("cut")
        monkeypatch.setattr(console, "_append", disk.append)
        get_logger("essai").info("back")
    _, _, missing, back = written(tmp_path)
    assert '"event": "journal.lines_missing"' in missing and '"event": "back"' in back


def test_a_file_that_also_fails_to_close_still_holds_the_entries(
    tmp_path: Path, disk: Disk, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Unclosable(io.FileIO):
        def close(self) -> None:
            super().close()
            raise OSError(errno.EIO, "close failed")

    monkeypatch.setattr(io, "FileIO", Unclosable)
    log = get_logger("essai")
    with session(tmp_path) as (active, _):
        disk.full = True
        log.info("lost")
        assert active.entries_held() == "JOURNAL_UNWRITTEN"
        disk.full = False
        log.info("back")
        assert active.entries_held() is None
    _, missing, back = written(tmp_path)
    assert '"count": 1' in missing and '"event": "back"' in back


def test_little_space_left_holds_the_entries_while_lines_are_still_written(tmp_path: Path, disk: Disk) -> None:
    with session(tmp_path) as (active, _):
        disk.free = MIN_FREE_BYTES - 1
        assert active.entries_held() == "DISK_SPACE_LOW"
        get_logger("essai").info("tick")
        disk.free = MIN_FREE_BYTES
        assert active.entries_held() is None
    assert '"event": "tick"' in written(tmp_path)[-1]


def test_a_start_is_refused_without_enough_space(tmp_path: Path, disk: Disk) -> None:
    disk.free = MIN_FREE_BYTES - 1
    with pytest.raises(JournalUnavailableError, match="espace disque"), session(tmp_path):
        pytest.fail("démarré")


def test_a_start_is_refused_when_the_first_line_cannot_be_written(tmp_path: Path, disk: Disk) -> None:
    disk.full = True
    with pytest.raises(JournalUnavailableError, match="OSError"), session(tmp_path):
        pytest.fail("démarré")


def test_the_producer_stops_at_the_pass_that_follows(tmp_path: Path, disk: Disk) -> None:
    """S'il s'arrête, aucune intention nouvelle n'est publiée ; l'écran dit pourquoi."""
    screen = io.StringIO()
    passes: list[int] = []

    class Silent:
        def step(self) -> list[TradeIntent]:
            passes.append(len(passes))
            return []

    def wait(seconds: float) -> None:
        del seconds
        disk.full = len(passes) == 2
        sys.stdout.write("une ligne\n")

    with (
        pytest.raises(JournalUnavailableError, match="JOURNAL_UNWRITTEN"),
        redirect_stdout(screen),
        redirect_stderr(screen),
        unblocked_console(told=(JournalUnavailableError,)) as active,
    ):
        active.keep_in(tmp_path / "service.log", title="essai", at=AT)
        producer.run(cast(IntentProducer, Silent()), 1, sleep=wait)
    assert passes == [0, 1]
    assert "Arrêt : JournalUnavailableError, " in screen.getvalue()


NESTED = """
import gc, sys
from datetime import UTC, datetime
from pathlib import Path
from traderia.observability.console import unblocked_console
class Talks:
    def __init__(self):
        self.me = self
    def __del__(self):
        sys.stderr.write("ramassé\\n")
with unblocked_console() as console:
    console.keep_in(Path(sys.argv[1]), title="essai", at=datetime.now(UTC))
    gc.set_threshold(5)
    for number in range(3000):
        Talks()
        sys.stdout.write(f"ligne {number}\\n")
"""


def test_an_object_collected_in_the_middle_of_a_write_may_write_too(tmp_path: Path) -> None:
    path = tmp_path / "service.log"
    ended = subprocess.run(  # noqa: S603
        [sys.executable, "-X", "utf8", "-c", NESTED, str(path)], capture_output=True, timeout=60, check=False
    )
    assert ended.returncode == 0, ended.stderr[-400:]
    lines = path.read_text(encoding="utf-8").splitlines()
    assert [line for line in lines if line.startswith("ligne ")] == [f"ligne {n}" for n in range(3000)]
    assert lines.count("ramassé") > 2900


# --- le service ----------------------------------------------------------------------------------------------------


def last_beat(bench: Bench) -> BeatStatus:
    return bench.base.beats[-1]


@pytest.mark.parametrize("cause", ["full", "low"])
def test_the_service_takes_no_entry_and_still_closes_what_it_holds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, disk: Disk, cause: str
) -> None:
    bench = Bench(monkeypatch, tmp_path)
    with session(tmp_path) as (active, _):
        stores = bench.stores()
        guarded = replace(stores, intents=GuardedIntents(stores.intents, active.entries_held))
        monkeypatch.setattr(bench, "stores", lambda: guarded)
        bench.sign(SESSION, holding=HoldingRules(max_holding_days=0))
        running = bench.service().start(SESSION)
        bench.run(running, 2)
        bench.publish(SESSION)
        bench.run(running, 1)
        broker = running.account.broker
        assert [status for _, status in bench.statuses(SESSION)] == [CommandStatus.FILLED]
        assert len(broker.positions()) == 1 and last_beat(bench) is BeatStatus.RUNNING

        disk.full, disk.free = cause == "full", MIN_FREE_BYTES - (cause == "low")
        bench.publish(SESSION)
        bench.run(running, 3)
        assert [kind for kind, _ in bench.statuses(SESSION)] == ["order", "management"]
        assert broker.positions() == () and broker.send_count == 2  # la fermeture est partie, l'entrée non
        assert last_beat(bench) is BeatStatus.DEGRADED  # visible à l'écran « Services et intégrité »

        disk.full, disk.free = False, MIN_FREE_BYTES
        get_logger("essai").info("back")
        bench.run(running, 60)  # l'intention retenue est échue : elle est refusée, jamais envoyée en retard
        assert broker.send_count == 2 and last_beat(bench) is BeatStatus.RUNNING
        bench.publish(SESSION)
        bench.run(running, 1)
        assert broker.send_count == 3
        running.close()


def test_the_guard_changes_nothing_else(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bench = Bench(monkeypatch, tmp_path)
    held: list[str] = []
    guarded = GuardedIntents(bench.base, lambda: held[0] if held else None)
    bench.publish(SESSION)
    (message,) = guarded.claim("w")
    held.append("JOURNAL_UNWRITTEN")
    with pytest.raises(JournalUnwrittenError, match="JOURNAL_UNWRITTEN"):
        guarded.claim("w")
    guarded.ack(message)  # l'entrée déjà prise se règle
    guarded.fail(message, "essai")
    assert bench.base.acked == [message.message_id] and bench.base.failed == [(message.message_id, "essai")]


def test_nothing_is_shown_twice_by_the_real_streams(tmp_path: Path, disk: Disk) -> None:
    del disk
    with session(tmp_path) as (_, screen):
        sys.stdout.write("une ligne\n")
    assert screen.getvalue().count("une ligne\n") == 1 and written(tmp_path).count("une ligne") == 1
