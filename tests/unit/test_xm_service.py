"""Le service marche, puis s'arrête dans l'ordre : signe de vie, connexion, bail (ADR 0058, § 7 et 10)."""

from __future__ import annotations

import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import timedelta

import pytest
from structlog.testing import capture_logs

from traderia.control_service.xm_loop import Ended, EndKind, Halt, Left, LoopView, XmState
from traderia.control_service.xm_pulse import Locks, Signs
from traderia.control_service.xm_start import StartStep, Taking
from traderia.runtime.xm_service import Machine, Pacing, XmService, start

pytestmark = pytest.mark.unit

REF = "sim-s01"
FLAT = Left(positions=(), proven_flat=True, resting_orders=(), unsettled_entries=())
ONE_LEFT = Left(positions=(frozenset({7}),), proven_flat=False, resting_orders=(), unsettled_entries=())
PACING = Pacing(between_passes=timedelta(seconds=2), pulse_stop_wait=timedelta(seconds=5))
RUNNING = LoopView(state=XmState.OPEN)


def ended(kind: EndKind = EndKind.FLAT, *, halt: Halt | None = None, left: Left | None = FLAT) -> LoopView:
    return LoopView(state=XmState.STOP_REQUESTED, left=left, ended=Ended(kind=kind, halt=halt))


class NoSigns:
    def tick(self) -> tuple[str, ...]:
        return ()

    def sync(self) -> tuple[str, ...]:
        return ()


class Bench:
    """Ce que le service fait marcher, et l'ordre de tout ce qui arrive."""

    def __init__(self, *views: LoopView | BaseException) -> None:
        self.views = list(views)
        self.done: list[str] = []
        self.pulse_began = threading.Event()
        self.pulse_never_ends = threading.Event()  # posé : le fil du signe de vie reste pris dans une écriture
        self.release = threading.Event()
        self.allowed: frozenset[int] = frozenset()
        self.refuses: Exception | None = None

    # --- boucle

    def run_once(self) -> LoopView:
        self.done.append("passage")
        view = self.views.pop(0)
        if isinstance(view, BaseException):
            raise view
        return view

    def request_stop(self) -> None:
        self.done.append("arrêt demandé")

    def allow_left_open(self, tickets: frozenset[int]) -> None:
        self.allowed = tickets

    # --- signe de vie

    def run(self, stop: threading.Event, signs: Signs, locks: Locks) -> None:
        self.pulse_began.set()
        stop.wait(30)
        if self.pulse_never_ends.is_set():
            self.release.wait(30)
        self.done.append("signe de vie fini")

    # --- montage

    def machine(self) -> Machine:
        if self.refuses is not None:
            raise self.refuses
        return Machine(loop=self, pulse=self, signs=NoSigns(), locks=NoSigns(), alerts=Alerts(self.done))

    def started(self, pacing: Pacing = PACING) -> XmService:
        return start(
            [self.taking(StartStep.LEASE, "bail"), self.taking(StartStep.CONNECTION, "connexion")],
            self.machine,
            account_ref=REF,
            pacing=pacing,
            sleep=self.sleep,
        )

    def taking(self, step: StartStep, name: str) -> Taking:
        return Taking(step, self.note(f"{name} pris"), self.note(f"{name} rendu"))

    def note(self, what: str) -> Callable[[], None]:
        return lambda: self.done.append(what)

    def sleep(self, seconds: float) -> None:
        assert seconds == PACING.between_passes.total_seconds()
        self.done.append("pause")


class Alerts:
    def __init__(self, done: list[str]) -> None:
        self._done = done

    def start(self) -> None:
        self._done.append("alertes lues")

    def stop(self) -> None:
        self._done.append("alertes finies")


def said(logs: Sequence[Mapping[str, object]]) -> list[tuple[object, object]]:
    assert all(line["account_ref"] == REF for line in logs)  # sans lui, la surveillance ignore la ligne
    return [(line["event"], line["log_level"]) for line in logs]


def test_a_service_runs_until_its_loop_ends_then_gives_everything_back() -> None:
    bench = Bench(RUNNING, RUNNING, ended())
    with capture_logs() as logs:
        service = bench.started()
        assert service.run() == Ended(kind=EndKind.FLAT)
    assert bench.done[:3] == ["bail pris", "connexion pris", "alertes lues"]
    assert bench.done[3:8] == ["passage", "pause", "passage", "pause", "passage"]
    assert sorted(bench.done[8:10]) == ["alertes finies", "signe de vie fini"]
    assert bench.done[10:] == ["connexion rendu", "bail rendu"]  # le signe de vie s'est tu avant
    assert said(logs) == [
        ("xm_service.starting", "warning"),
        ("xm_service.started", "warning"),
        ("xm_service.stopped", "warning"),
    ]


def test_started_is_said_before_the_first_pass_even_if_it_never_returns() -> None:
    """La base ou le terminal peuvent figer le premier passage : la surveillance doit déjà attendre une suite."""
    seen: list[list[str]] = []
    with capture_logs() as logs:

        class Watched(Bench):
            def run_once(self) -> LoopView:
                seen.append([str(line["event"]) for line in logs])
                return super().run_once()

        Watched(ended()).started().run()
    assert seen == [["xm_service.starting", "xm_service.started"]]


def test_a_missing_piece_refuses_the_start_and_gives_everything_back() -> None:
    bench = Bench()
    bench.refuses = ValueError("contrôle d'entrée absent")
    with capture_logs() as logs, pytest.raises(ValueError, match="absent"):
        bench.started()
    assert bench.done == ["bail pris", "connexion pris", "connexion rendu", "bail rendu"]
    assert said(logs) == [("xm_service.starting", "warning"), ("xm_service.start_refused", "critical")]
    assert logs[-1]["reasons"] == ["ASSEMBLY"]


@pytest.mark.parametrize(
    ("view", "kind", "left"),
    [
        (ended(), "FLAT", 0),
        (ended(EndKind.POSITIONS_LEFT, left=ONE_LEFT), "POSITIONS_LEFT", 1),
        (ended(EndKind.HALTED, halt=Halt.OTHER_ACCOUNT, left=None), "HALTED", None),
    ],
    ids=["a-plat", "position-laissee", "tout-arrete"],
)
def test_the_last_line_says_what_is_left(view: LoopView, kind: str, left: int | None) -> None:
    """Positions non lues : ``None``, jamais « aucune »."""
    with capture_logs() as logs:
        Bench(view).started().run()
    assert (logs[-1]["event"], logs[-1]["kind"], logs[-1]["positions_left"]) == ("xm_service.stopped", kind, left)


def test_a_brutal_stop_gives_everything_back_and_never_says_stopped() -> None:
    bench = Bench(RUNNING, KeyboardInterrupt())
    with capture_logs() as logs, pytest.raises(KeyboardInterrupt):
        bench.started().run()
    assert bench.done[-2:] == ["connexion rendu", "bail rendu"]
    assert "xm_service.stopped" not in [line["event"] for line in logs]


def test_a_sign_of_life_stuck_on_the_disk_never_holds_the_lease() -> None:
    bench = Bench(ended())
    bench.pulse_never_ends.set()
    with capture_logs() as logs:
        bench.started(Pacing(between_passes=PACING.between_passes, pulse_stop_wait=timedelta(milliseconds=50))).run()
    assert bench.done[-2:] == ["connexion rendu", "bail rendu"]
    assert ("xm_service.pulse_not_ended", "error") in said(logs)
    bench.release.set()


def test_the_two_threads_never_hold_the_program() -> None:
    bench = Bench(ended())
    service = bench.started()
    assert service._pulse.daemon
    service.run()
    assert bench.pulse_began.is_set()


def test_a_stop_and_the_positions_left_go_to_the_loop() -> None:
    bench = Bench()
    service = bench.started()
    service.request_stop()
    service.allow_left_open(frozenset({7}))
    assert bench.done[-1] == "arrêt demandé" and bench.allowed == {7}


def test_a_service_runs_only_once() -> None:
    bench = Bench(ended(), ended())
    service = bench.started()
    service.run()
    with pytest.raises(RuntimeError):
        service.run()


def test_a_new_interpreter_loads_the_service_without_the_adapter() -> None:
    code = (
        "import sys, traderia.runtime.xm_service, traderia.runtime.xm_stores\n"
        "found = [name for name in sys.modules if name == 'MetaTrader5' or name == 'traderia.mt5.adapter']\n"
        "sys.exit(len(found))\n"
    )
    done = subprocess.run(  # noqa: S603 - interpréteur du test, code constant
        [sys.executable, "-c", code], check=False, timeout=60
    )
    assert done.returncode == 0
