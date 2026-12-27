"""La preuve que les alertes marchent, lue hors de la boucle d'un compte XM (``runtime.xm_alerts``, ADR 0058).

Le fil est le vrai ; chaque lecture attend que l'essai la fasse finir. Aucun essai ne dort."""

from __future__ import annotations

import queue
import subprocess
import sys
import threading
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from traderia.control_service.xm_alerts_watch import AlertsPathError
from traderia.core.contracts.enums import DataOrigin
from traderia.notify.alerts_file import AlertsFile, AlertsUnread, write_alerts_file
from traderia.runtime import xm_alerts
from traderia.runtime.xm_alerts import XmAlerts, local_file

pytestmark = pytest.mark.unit

REF = "sim-s01"
T0 = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)
PATIENCE = 20.0  # secondes ; jamais atteinte quand le code est juste

GOOD = AlertsFile(
    account_ref=REF,
    data_origin=DataOrigin.SIMULATED,
    checked_at=T0,
    remote_accepted_at=T0 - timedelta(hours=1),
    remote_failing_since=None,
)


class Time:
    """Les deux horloges avancent ensemble."""

    def __init__(self) -> None:
        self.elapsed = 0.0

    def now(self) -> datetime:
        return T0 + timedelta(seconds=self.elapsed)

    def monotonic(self) -> float:
        return 100.0 + self.elapsed


class SlowDisk:
    """Une lecture ne finit que sur ordre."""

    def __init__(self) -> None:
        self.begun = threading.Semaphore(0)
        self.answers: queue.Queue[AlertsFile | AlertsUnread | BaseException] = queue.Queue()
        self.reads = 0

    def __call__(self, path: Path) -> AlertsFile | AlertsUnread:
        self.reads += 1
        self.begun.release()
        answer = self.answers.get()
        if isinstance(answer, BaseException):
            raise answer
        return answer


class Desk:
    def __init__(self, tmp_path: Path) -> None:
        self.time = Time()
        self.disk = SlowDisk()
        self.alerts = XmAlerts(
            tmp_path / "alertes.json",
            account_ref=REF,
            data_origin=DataOrigin.SIMULATED,
            clock=self.time,
            monotonic=self.time.monotonic,
            read=self.disk,
        )

    def start(self) -> None:
        self.alerts.start()
        self.reading()

    def reading(self) -> None:
        """Rend la main quand une nouvelle lecture a commencé : la précédente est donc publiée."""
        assert self.disk.begun.acquire(timeout=PATIENCE)

    def finish(self, answer: AlertsFile | AlertsUnread) -> None:
        self.disk.answers.put(answer)
        self.reading()


def readers() -> list[threading.Thread]:
    return [one for one in threading.enumerate() if one.name == xm_alerts.THREAD_NAME]


def reader() -> threading.Thread:
    (found,) = readers()
    return found


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Desk]:
    monkeypatch.setattr(xm_alerts, "READING_PERIOD_SECONDS", 0.0)
    made = Desk(tmp_path)
    yield made
    made.alerts.stop()
    made.disk.answers.put(AlertsUnread.MISSING)  # rend la main à la lecture en suspens
    for thread in readers():  # sinon l'essai suivant pourrait encore le voir
        thread.join(PATIENCE)
        assert not thread.is_alive()


# --- ce qui ferme les entrées ---


def test_a_good_file_leaves_the_entries_alone(desk: Desk) -> None:
    desk.start()
    desk.finish(GOOD)
    assert desk.alerts.doubts() == ()


def test_closed_before_the_first_reading_ends(desk: Desk) -> None:
    assert desk.alerts.doubts() == ("ALERTS_FILE_UNREADABLE",)
    desk.start()
    assert desk.alerts.doubts() == ("ALERTS_FILE_UNREADABLE",)


@pytest.mark.parametrize(
    ("found", "reason"),
    [
        (AlertsUnread.MISSING, "ALERTS_FILE_MISSING"),
        (AlertsUnread.UNREADABLE, "ALERTS_FILE_UNREADABLE"),
        (replace(GOOD, account_ref="sim-s02"), "ALERTS_OTHER_ACCOUNT"),
        (replace(GOOD, data_origin=DataOrigin.EXTERNAL_HISTORICAL), "ALERTS_OTHER_ACCOUNT"),
        (replace(GOOD, checked_at=T0 - timedelta(minutes=2)), "ALERTS_WATCH_STALE"),
        (replace(GOOD, remote_accepted_at=None), "ALERTS_NEVER_ACCEPTED"),
        (replace(GOOD, remote_accepted_at=T0 - timedelta(hours=13)), "ALERTS_REMOTE_STALE"),
        (replace(GOOD, remote_failing_since=T0 - timedelta(minutes=10)), "ALERTS_REMOTE_FAILING"),
    ],
)
def test_every_field_reaches_the_judgement(desk: Desk, found: AlertsFile | AlertsUnread, reason: str) -> None:
    desk.start()
    desk.finish(found)
    assert desk.alerts.doubts() == (reason,)


def test_good_at_the_judgement_then_bad_at_the_send(desk: Desk) -> None:
    desk.start()
    desk.finish(GOOD)
    assert desk.alerts.doubts() == ()
    desk.finish(AlertsUnread.MISSING)
    assert desk.alerts.doubts() == ("ALERTS_FILE_MISSING",)


def test_the_age_is_the_one_of_the_call_not_of_the_reading(desk: Desk) -> None:
    desk.start()
    desk.finish(replace(GOOD, checked_at=T0 - timedelta(seconds=118)))
    assert desk.alerts.doubts() == ()
    desk.time.elapsed = 2.0  # aucune lecture finie entre-temps
    assert desk.alerts.doubts() == ("ALERTS_WATCH_STALE",)


def test_a_clock_going_back_is_remembered_between_two_calls(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.start()
    desk.finish(GOOD)
    assert desk.alerts.doubts() == ()
    monkeypatch.setattr(desk.time, "now", lambda: T0 - timedelta(seconds=30))
    assert "ALERTS_CLOCK" in desk.alerts.doubts()


def test_the_entries_open_again_by_themselves(desk: Desk) -> None:
    desk.start()
    desk.finish(AlertsUnread.MISSING)
    assert desk.alerts.doubts() != ()
    desk.finish(GOOD)
    assert desk.alerts.doubts() == ()


# --- une lecture bloquée, un fil mort ---


def test_a_reading_that_never_ends_closes_the_entries_in_five_seconds(desk: Desk) -> None:
    desk.start()  # commencée à 0
    desk.time.elapsed = 1.0
    desk.finish(GOOD)  # la lecture commencée à 0 finit, la suivante ne finira jamais
    desk.time.elapsed = 4.9
    assert desk.alerts.doubts() == ()
    desk.time.elapsed = 5.0
    assert desk.alerts.doubts() == ("ALERTS_FILE_UNREADABLE",)


def test_only_one_reading_is_ever_pending(desk: Desk) -> None:
    desk.start()
    for second in range(60):
        desk.time.elapsed = float(second)
        assert desk.alerts.doubts() == ("ALERTS_FILE_UNREADABLE",)  # rend la main à chaque fois
    assert desk.disk.reads == 1


def test_a_late_reading_does_not_count(desk: Desk) -> None:
    """Commencée il y a sept secondes : ce qu'elle rend peut dater de là."""
    desk.start()
    desk.time.elapsed = 7.0
    desk.finish(GOOD)
    assert desk.alerts.doubts() == ("ALERTS_FILE_UNREADABLE",)
    desk.finish(GOOD)
    assert desk.alerts.doubts() == ()


def dies(desk: Desk, error: BaseException) -> threading.Thread:
    """Une lecture finit bien, la suivante lève ``error`` : le fil finit."""
    desk.start()
    desk.finish(GOOD)
    thread = reader()
    desk.disk.answers.put(error)
    thread.join(PATIENCE)
    assert not thread.is_alive()
    return thread


def test_a_dead_reader_closes_the_entries_in_five_seconds(desk: Desk) -> None:
    dies(desk, RuntimeError())
    desk.time.elapsed = 4.9
    assert desk.alerts.doubts() == ()  # la dernière lecture finie est encore neuve
    desk.time.elapsed = 5.0
    assert desk.alerts.doubts() == ("ALERTS_FILE_UNREADABLE",)


def test_a_dead_reader_is_never_started_again(desk: Desk) -> None:
    dies(desk, RuntimeError())
    reads = desk.disk.reads
    for second in range(60):
        desk.time.elapsed = float(second)
        desk.alerts.doubts()
    assert readers() == []
    assert desk.disk.reads == reads


def test_a_dead_reader_is_told_again_every_five_minutes(desk: Desk) -> None:
    """Rien ne la finit. Elle suffit : ``still_closed`` ne dirait rien de plus."""
    dies(desk, RuntimeError())
    assert critical(desk, 0, 900) == [(second, "xm_alerts.reader_dead") for second in (0, 300, 600, 900)]


def test_a_reader_not_started_yet_is_not_dead(desk: Desk) -> None:
    assert critical(desk, 0, 1) == []


def test_only_the_type_of_the_error_is_told(desk: Desk, capfd: pytest.CaptureFixture[str]) -> None:
    dies(desk, RuntimeError("chemin-du-fichier"))
    with capture_logs() as logs:
        desk.alerts.doubts()
    assert [one["error_type"] for one in logs if one["event"] == "xm_alerts.reader_dead"] == ["RuntimeError"]
    assert "chemin-du-fichier" not in str(logs)
    written = capfd.readouterr()
    assert (written.out, written.err) == ("", "")  # Python non plus n'écrit rien


def test_a_request_to_exit_is_not_caught(desk: Desk) -> None:
    """``Exception``, jamais ``BaseException`` : le fil finit quand même, sans type retenu."""
    dies(desk, SystemExit())
    with capture_logs() as logs:
        desk.alerts.doubts()
    assert [one["error_type"] for one in logs if one["event"] == "xm_alerts.reader_dead"] == [None]


# --- l'arrêt ---


def test_the_stop_does_not_wait_for_a_blocked_reading(desk: Desk) -> None:
    desk.start()
    thread = reader()
    desk.alerts.stop()  # rend la main alors que la lecture est en suspens
    assert thread.is_alive()
    desk.disk.answers.put(GOOD)
    thread.join(PATIENCE)
    assert not thread.is_alive()
    assert desk.disk.reads == 1  # aucune lecture après la demande


def test_a_requested_stop_is_not_a_dead_reader(desk: Desk) -> None:
    """Le fil a fini parce qu'on le lui a demandé : aucune alerte critique à chaque arrêt normal."""
    desk.start()
    thread = reader()
    desk.alerts.stop()
    desk.disk.answers.put(GOOD)
    thread.join(PATIENCE)
    assert not thread.is_alive()
    assert critical(desk, 0, 1) == []


BLOCKED = """
import faulthandler, threading
from pathlib import Path
from traderia.core.ports import SystemClock
from traderia.core.contracts.enums import DataOrigin
from traderia.runtime.xm_alerts import XmAlerts

faulthandler.dump_traceback_later(30, exit=True)  # limite de temps propre au programme
begun = threading.Event()

def never(path):
    begun.set()
    threading.Event().wait()

alerts = XmAlerts(
    Path.cwd() / "absent.json", account_ref="sim-s01", data_origin=DataOrigin.SIMULATED, clock=SystemClock(),
    monotonic=lambda: 0.0, read=never,
)
alerts.start()
assert begun.wait(20)
print("fin")
"""


def test_the_program_ends_while_a_reading_is_blocked() -> None:
    """Sous Windows, arrêter l'interpréteur d'un environnement virtuel peut laisser vivre le vrai : le petit programme
    porte donc aussi sa propre limite de temps."""
    done = subprocess.run(  # noqa: S603 - interpréteur du test, code constant, limite de temps
        [sys.executable, "-c", BLOCKED],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert (done.returncode, done.stdout.strip()) == (0, "fin")


def test_one_second_passes_between_two_readings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """La vraie durée, que les autres essais remplacent. Une lecture ne vaut que cinq secondes : plus rares, elles
    laisseraient les entrées fermées entre deux."""
    waits: list[float] = []

    class Noted(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            if timeout is not None:
                waits.append(timeout)
                self.set()  # sans attendre : le fil finit après cette lecture
            return super().wait(timeout)

    monkeypatch.setattr(threading, "Event", Noted)
    time = Time()
    alerts = XmAlerts(
        tmp_path / "alertes.json",
        account_ref=REF,
        data_origin=DataOrigin.SIMULATED,
        clock=time,
        monotonic=time.monotonic,
        read=lambda path: AlertsUnread.MISSING,
    )
    alerts.start()
    for thread in readers():
        thread.join(PATIENCE)
    assert waits == [1.0]


# --- ce que dit le journal ---


def test_each_change_is_told_once(desk: Desk) -> None:
    desk.start()
    with capture_logs() as logs:
        for found in (AlertsUnread.MISSING, AlertsUnread.MISSING, GOOD, GOOD, AlertsUnread.UNREADABLE):
            desk.finish(found)
            desk.alerts.doubts()
    assert [(one["event"], one.get("reasons")) for one in logs] == [
        ("xm_alerts.entries_closed", ["ALERTS_FILE_MISSING"]),
        ("xm_alerts.proven", None),
        ("xm_alerts.entries_closed", ["ALERTS_FILE_UNREADABLE"]),
    ]


def critical(desk: Desk, first: int, last: int) -> list[tuple[int, str]]:
    """Les lignes critiques et leur seconde, un appel par seconde, bornes comprises."""
    said: list[tuple[int, str]] = []
    for second in range(first, last + 1):
        desk.time.elapsed = float(second)
        with capture_logs() as logs:
            desk.alerts.doubts()
        said += [(second, one["event"]) for one in logs if one["log_level"] == "critical"]
    return said


def test_entries_closed_for_ten_minutes_are_told_again_until_the_proof(desk: Desk) -> None:
    """Ici, la première lecture ne finit pas : les entrées sont fermées dès le démarrage."""
    desk.start()
    assert critical(desk, 0, 899) == [(600, "xm_alerts.still_closed")]
    assert critical(desk, 900, 900) == [(900, "xm_alerts.still_closed")]
    desk.finish(AlertsUnread.MISSING)  # lecture trop vieille ; la suivante commence à 900
    desk.finish(replace(GOOD, checked_at=desk.time.now()))
    with capture_logs() as logs:
        assert desk.alerts.doubts() == ()
    assert [one["event"] for one in logs] == ["xm_alerts.proven"]
    desk.finish(AlertsUnread.MISSING)
    assert critical(desk, 901, 1499) == []  # le compte repart


# --- le chemin ---


def test_a_missing_file_does_not_stop_the_service_from_starting(tmp_path: Path) -> None:
    assert local_file(tmp_path / "absent.json") == (tmp_path / "absent.json").resolve()


def test_a_relative_path_is_refused() -> None:
    with pytest.raises(AlertsPathError):
        local_file(Path("alertes.json"))


@pytest.mark.parametrize("kind", [0, 1, 2, 4, 5, 6])
def test_only_a_fixed_drive_is_accepted(tmp_path: Path, kind: int) -> None:
    """4 : un partage sous une lettre de lecteur. 2 : une clé, qui peut se figer aussi."""
    with pytest.raises(AlertsPathError):
        local_file(tmp_path / "alertes.json", lambda root: kind)


@pytest.mark.skipif(sys.platform != "win32", reason="noms de partage Windows")
@pytest.mark.parametrize("name", [r"\\poste\partage\alertes.json", r"\\?\UNC\poste\partage\alertes.json"])
def test_a_share_is_refused_before_any_access(name: str) -> None:
    def never(root: str) -> int:
        raise AssertionError("aucune question à Windows sur un nom de partage")

    with pytest.raises(AlertsPathError):
        local_file(Path(name), never)


def test_no_link_is_followed_before_the_first_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Suivre un lien touche au disque : sur un partage en panne, le démarrage ne rendrait jamais la main."""

    def never(self: Path, strict: bool = False) -> Path:
        raise AssertionError("aucun lien à suivre sur un lecteur refusé")

    monkeypatch.setattr(Path, "resolve", never)
    with pytest.raises(AlertsPathError):
        local_file(tmp_path / "alertes.json", lambda root: 4)


def test_a_link_towards_a_share_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Le chemin donné est sur un disque fixe ; sa cible, non."""
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: tmp_path / "ailleurs" / "alertes.json")
    kinds = iter((3, 4))
    with pytest.raises(AlertsPathError):
        local_file(tmp_path / "alertes.json", lambda root: next(kinds))


def test_a_link_towards_another_drive_is_judged_on_its_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "ailleurs" / "alertes.json"
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: target)
    seen: list[str] = []

    def fixed(root: str) -> int:
        seen.append(root)
        return 3

    assert local_file(tmp_path / "alertes.json", fixed) == target
    assert len(seen) == 2


def test_the_real_reading_goes_through_the_real_thread(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "alertes.json"
    write_alerts_file(path, GOOD)
    monkeypatch.setattr(xm_alerts, "READING_PERIOD_SECONDS", 0.01)
    time = Time()
    alerts = XmAlerts(path, account_ref=REF, data_origin=DataOrigin.SIMULATED, clock=time, monotonic=time.monotonic)
    alerts.start()
    thread = reader()
    try:
        for _ in range(2_000):
            if alerts.doubts() == ():
                break
            thread.join(0.01)
        assert alerts.doubts() == ()
    finally:
        alerts.stop()
        thread.join(PATIENCE)
