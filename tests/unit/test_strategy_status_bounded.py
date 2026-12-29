"""L'appelant n'attend jamais la base au-delà de sa borne : fil réservé, borne par lecture et par passage."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from datetime import timedelta

import pytest

from traderia.storage.db.bounded_status import (
    THREAD_NAME,
    BoundedStrategyReads,
    ReadLimits,
    StrategyStatusUnansweredError,
)
from traderia.storage.db.strategy_status import StrategyStatusError, StrategyStatusLinkLostError

pytestmark = pytest.mark.unit

SHORT = ReadLimits(per_read=timedelta(milliseconds=500), per_pass=timedelta(seconds=5))
EASY = ReadLimits(per_read=timedelta(seconds=2), per_pass=timedelta(seconds=5))
USUAL = ReadLimits(per_read=timedelta(seconds=1), per_pass=timedelta(seconds=3))
JUST_READ = "texte lu dans la base"
ONE, OTHER = ("strategie-a", "1.0.0"), ("strategie-b", "1.0.0")


class Time:
    """Une horloge que l'essai avance lui-même."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class Base:
    """Répond « identifiant@version ». ``held`` : la réponse attend ``release``."""

    def __init__(self, clock: Time | None = None) -> None:
        self.clock = clock
        self.takes = 0.0  # secondes que prend chaque lecture, à l'horloge de l'essai
        self.held = False
        self.release = threading.Event()
        self.error: Exception | None = None
        self.asked: list[str] = []

    def read(self, strategy_id: str, version: str) -> str:
        self.asked.append(strategy_id)
        if self.held:
            self.release.wait(30)
        if self.clock is not None:
            self.clock.now += self.takes
        if self.error is not None:
            raise self.error
        return f"{strategy_id}@{version}"


@pytest.fixture
def base() -> Iterator[Base]:
    made = Base()
    yield made
    made.release.set()
    _join()


def _running() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == THREAD_NAME]


def _join() -> None:
    for thread in _running():
        thread.join(30)
        assert not thread.is_alive()


def _blocked(base: Base) -> BoundedStrategyReads[str]:
    """Une lecture partie, jamais revenue."""
    reads = BoundedStrategyReads(base.read, limits=SHORT, monotonic=time.monotonic)
    base.held = True
    with pytest.raises(StrategyStatusUnansweredError, match="pas de réponse à temps"):
        reads.read(*ONE)
    return reads


def test_an_answer_in_time_is_returned(base: Base) -> None:
    reads = BoundedStrategyReads(base.read, limits=EASY, monotonic=time.monotonic)
    assert reads.read(*ONE) == "strategie-a@1.0.0"
    assert reads.read(*OTHER) == "strategie-b@1.0.0"
    assert reads.blocked_for() is None


def test_a_frozen_reading_gives_the_hand_back_at_the_limit(base: Base) -> None:
    before = time.monotonic()
    reads = _blocked(base)
    assert time.monotonic() - before < 10  # la base, elle, attend encore
    assert reads.blocked_for() is not None


def test_while_a_reading_is_frozen_the_next_ones_are_refused_without_a_second_thread(base: Base) -> None:
    reads = _blocked(base)
    for about in (ONE, OTHER, OTHER):
        with pytest.raises(StrategyStatusUnansweredError, match="n'a pas rendu la main"):
            reads.read(*about)
    assert base.asked == ["strategie-a"]
    assert len(_running()) == 1


def test_a_late_answer_never_serves_the_next_question(base: Base) -> None:
    reads = _blocked(base)
    base.release.set()
    _join()
    assert reads.blocked_for() is None
    assert reads.read(*OTHER) == "strategie-b@1.0.0"


def test_an_answer_that_took_longer_than_the_limit_is_thrown_away() -> None:
    clock = Time()
    slow = Base(clock)
    slow.takes = 1.5
    reads = BoundedStrategyReads(slow.read, limits=USUAL, monotonic=clock)
    with pytest.raises(StrategyStatusUnansweredError, match="pas de réponse à temps"):
        reads.read(*ONE)
    slow.takes = 0.0
    assert reads.read(*OTHER) == "strategie-b@1.0.0"


def test_twenty_slow_readings_stop_at_the_limit_of_the_pass() -> None:
    clock = Time()
    slow = Base(clock)
    slow.takes = 0.9
    reads = BoundedStrategyReads(slow.read, limits=USUAL, monotonic=clock)
    refused = 0
    for _ in range(20):
        try:
            reads.read(*ONE)
        except StrategyStatusUnansweredError:
            refused += 1
    assert (refused, len(slow.asked)) == (17, 4)  # la quatrième dépasse les 0,3 s qui restent ; aucune autre ne part
    reads.begin_pass()
    assert reads.read(*ONE) == "strategie-a@1.0.0"


def test_a_new_pass_does_not_free_a_frozen_reading(base: Base) -> None:
    reads = _blocked(base)
    reads.begin_pass()
    with pytest.raises(StrategyStatusUnansweredError, match="n'a pas rendu la main"):
        reads.read(*OTHER)


def test_the_age_of_a_frozen_reading_grows_until_it_ends(base: Base) -> None:
    clock = Time()
    reads = BoundedStrategyReads(base.read, limits=SHORT, monotonic=clock)
    assert reads.blocked_for() is None
    base.held = True
    with pytest.raises(StrategyStatusUnansweredError):
        reads.read(*ONE)
    clock.now += 60
    assert reads.blocked_for() == timedelta(seconds=60)
    base.release.set()
    _join()
    assert reads.blocked_for() is None


@pytest.mark.parametrize("error", [StrategyStatusLinkLostError("liaison"), StrategyStatusError("illisible")])
def test_an_error_of_the_reading_keeps_its_type(base: Base, error: StrategyStatusError) -> None:
    base.error = error
    reads = BoundedStrategyReads(base.read, limits=EASY, monotonic=time.monotonic)
    with pytest.raises(StrategyStatusError) as raised:
        reads.read(*ONE)
    assert raised.value is error


def test_an_unforeseen_error_refuses_once_and_only_its_type_is_told(
    base: Base, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    escaped: list[object] = []
    monkeypatch.setattr(threading, "excepthook", escaped.append)
    base.error = KeyError(JUST_READ)
    reads = BoundedStrategyReads(base.read, limits=EASY, monotonic=time.monotonic)
    with pytest.raises(StrategyStatusError, match="erreur imprévue : KeyError") as raised:
        reads.read(*ONE)
    _join()
    assert JUST_READ not in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__context__ is None  # une trace ne le dirait pas non plus
    assert escaped == [] and capsys.readouterr() == ("", "")
    assert reads.late_error() is None  # déjà dite par le refus
    base.error = None
    assert reads.read(*OTHER) == "strategie-b@1.0.0"


def test_an_unforeseen_error_after_the_limit_is_told_once_by_its_type(
    base: Base, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    escaped: list[object] = []
    monkeypatch.setattr(threading, "excepthook", escaped.append)
    base.error = KeyError(JUST_READ)
    reads = _blocked(base)
    assert reads.late_error() is None  # elle n'est pas encore arrivée
    base.release.set()
    _join()
    base.error = None
    assert reads.read(*OTHER) == "strategie-b@1.0.0"  # une lecture suivante ne l'efface pas
    assert (reads.late_error(), reads.late_error()) == ("KeyError", None)
    assert escaped == [] and capsys.readouterr() == ("", "")


def test_a_late_answer_without_error_leaves_nothing_to_tell(base: Base) -> None:
    reads = _blocked(base)
    base.release.set()
    _join()
    assert reads.late_error() is None


def test_a_thread_that_cannot_start_is_a_refusal_not_a_blocked_reading(
    base: Base, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    reads = BoundedStrategyReads(base.read, limits=EASY, monotonic=time.monotonic)
    with monkeypatch.context() as patched:
        patched.setattr(threading.Thread, "start", refuse)
        with pytest.raises(StrategyStatusUnansweredError, match="non démarré"):
            reads.read(*ONE)
    assert reads.blocked_for() is None
    assert reads.read(*OTHER) == "strategie-b@1.0.0"


def test_a_frozen_reading_does_not_hold_the_end_of_the_program(base: Base) -> None:
    _blocked(base)
    assert [thread.daemon for thread in _running()] == [True]


@pytest.mark.parametrize(
    ("per_read", "per_pass"), [(0, 3), (-1, 3), (2.5, 3), (1, 0.5), (1, 6)], ids=lambda value: f"{value}s"
)
def test_limits_out_of_range_are_refused(per_read: float, per_pass: float) -> None:
    with pytest.raises(ValueError, match="per_"):
        ReadLimits(per_read=timedelta(seconds=per_read), per_pass=timedelta(seconds=per_pass))
