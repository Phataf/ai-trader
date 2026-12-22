"""Boucle d'un compte **simulé** (ADR 0044) : ``traderia.control_service.loop``. Un passage, dans un ordre fixe, sur un
seul fil. Elle refuse toute base d'un autre type : chez un vrai courtier, une sortie part toujours.

Règles tenues ici, avec des doubles pour chaque étape :

- **les sorties d'abord** : l'intégrité, le registre et les intentions, qui ne servent qu'aux entrées, viennent après ;
- **sans prix à jour, une fermeture due ne part pas et reste due** : le courtier factice l'exécuterait à un vieux prix.
  La source dit son état, et une cotation plus vieille que l'âge réglé est un échec même si la source la dit à jour. Son
  âge se relit au moment de chaque fermeture et de chaque intention : un passage lent ne vieillit jamais un prix en
  silence. Une annulation part : elle ne lit aucun prix ;
- une sortie retenue garde l'instant où elle est devenue due : le compte rendu dit depuis combien de temps elle attend ;
- un balayage en échec rend le journal incertain : reconstruction au même passage, avant toute sortie ;
- une sortie en échec n'arrête pas les autres ;
- **un défaut sur une sortie n'empêche jamais d'inscrire celles que le mandat exige** : il est mis de côté, le mandat
  est lu, les nouvelles sorties partent, puis le compte s'arrête sur le premier défaut ;
- **une sortie encore due après l'étape des sorties se dit** : le passage n'est pas sain et le compte rendu la nomme, à
  part des étapes en échec. Elle ne ferme pas les entrées par cette voie : la règle « sortie due » les refuse déjà ;
- **une sortie déjà due n'attend jamais le mandat** : elle part avant que les nouvelles décisions ne le lisent ;
- une étape rend ``False`` pour un échec connu ; une **exception** est un défaut : le compte s'arrête visiblement, sans
  battement, et l'alerte nomme les tickets et les commandes, jamais un montant ;
- un passage dont les entrées sont fermées, ou dont une étape a échoué, ne se dit jamais sain ;
- **une file injoignable n'est pas une file vide** : le passage se dit dégradé.

Rien ici ne prouve la passerelle, PostgreSQL ni un courtier : le branchement réel a ses propres tests.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from traderia.control_service import loop as loop_module
from traderia.control_service.loop import (
    DueExit,
    HoldReason,
    Intake,
    LoopBusyError,
    LoopEnvironmentError,
    LoopSettings,
    LoopStoppedError,
    PassHealth,
    PassReport,
    QuoteReading,
    Quotes,
    SimulatedAccountLoop,
    Step,
)
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind

pytestmark = pytest.mark.unit

A = "xm-demo-a"
UNSETTLED = UUID("0197f000-0000-7000-8000-000000000001")
SETTINGS = LoopSettings(
    quote_max_age=timedelta(seconds=10),
    rebuild_retry=timedelta(seconds=5),
    set_aside_retry=timedelta(seconds=60),
    sweep_period=timedelta(seconds=10),
    integrity_period=timedelta(seconds=600),
    max_intents_per_pass=1,
)
DUE = NOW - timedelta(seconds=30)
CLOSE = DueExit(position_ticket=7, order_ticket=None, due_since=DUE)
OTHER_CLOSE = DueExit(position_ticket=8, order_ticket=None, due_since=DUE)
CANCEL = DueExit(position_ticket=None, order_ticket=9, due_since=DUE)
SENTENCE = "texte-interne-d-une-erreur"


class Steps:
    """Chaque étape note son passage. ``fail`` : elle rend un échec connu. ``crash`` : elle lève."""

    def __init__(self, clock: FixedClock) -> None:
        self.clock = clock
        self.calls: list[str] = []
        self.fail: set[str] = set()
        self.crash: set[str] = set()
        self.quotes = Quotes.CURRENT
        self.quoted_at: Callable[[], datetime | None] = clock.now  # instant de la dernière cotation
        self.exits_are_open = False  # la passerelle démarre fermée
        self.entries_are_open = False
        self.opens_entries = True  # une reconstruction réussie ouvre aussi aux entrées
        self.due: tuple[DueExit, ...] | None = ()
        self.decided: tuple[DueExit, ...] = ()  # sorties que le mandat rend dues à ce passage
        self.stays: set[DueExit] = set()  # réussies, mais encore dues ensuite : attente, réconciliation, refus
        self.waiting = 0  # intentions dans la file
        self.beats: list[bool] = []
        self.during: dict[str, Callable[[], None]] = {}

    def _done(self, name: str) -> bool:
        self.calls.append(name)
        self.during.get(name, lambda: None)()
        if name in self.crash:
            raise RuntimeError(SENTENCE)
        return name not in self.fail

    def push_quotes(self) -> QuoteReading:
        state = self.quotes if self._done("quotes") else Quotes.FAILED
        return QuoteReading(state=state, last_quote_at=self.quoted_at())

    def rebuild(self) -> bool:
        self.exits_are_open = self._done("rebuild")
        self.entries_are_open = self.exits_are_open and self.opens_entries
        return self.exits_are_open

    def sweep(self) -> bool:
        return self._done("sweep")

    def read_positions(self) -> bool:
        return self._done("positions")

    def due_exits(self) -> tuple[DueExit, ...] | None:
        return self.due if self._done("due") else None

    def decide_exits(self) -> bool:
        done = self._done("decide")
        if done and self.decided:
            self.due = (*(self.due or ()), *self.decided)
            self.decided = ()
        return done

    def act_on_exit(self, due: DueExit) -> bool:
        done = self._done(f"exit:{due.position_ticket or due.order_ticket}")
        if done and self.due is not None and due not in self.stays:
            self.due = tuple(item for item in self.due if item != due)
        return done

    def settle_unknown(self) -> bool:
        return self._done("settle")

    def exits_open(self) -> bool:
        return self.exits_are_open

    def entries_open(self) -> bool:
        return self.entries_are_open

    def check_integrity(self) -> bool:
        return self._done("integrity")

    def refresh_register(self) -> bool:
        return self._done("register")

    def take_intent(self) -> Intake:
        if not self._done("intent"):
            return Intake.FAILED
        if not self.waiting:
            return Intake.EMPTY
        self.waiting -= 1
        return Intake.TAKEN

    def write_snapshot(self) -> bool:
        return self._done("snapshot")

    def beat(self, *, healthy: bool) -> bool:
        self.beats.append(healthy)
        return self._done("beat")

    def unsettled_commands(self) -> tuple[UUID, ...] | None:
        return (UNSETTLED,) if self._done("unsettled") else None


class Bench:
    def __init__(
        self, settings: LoopSettings = SETTINGS, *, environment: EnvironmentKind = EnvironmentKind.SIMULATION
    ) -> None:
        self.clock = FixedClock(NOW)
        self.steps = Steps(self.clock)
        self.seconds = 0.0
        self.loop = SimulatedAccountLoop(
            self.steps,
            environment=environment,
            account_ref=A,
            settings=settings,
            clock=self.clock,
            monotonic=lambda: self.seconds,
        )

    def started(self) -> Bench:
        """Un premier passage sans rien à faire ; les appels suivants se comptent depuis zéro."""
        assert self.loop.run_once().health is PassHealth.HEALTHY
        self.again()
        return self

    def again(self) -> None:
        self.steps.calls.clear()
        self.steps.beats.clear()

    def order(self, *names: str) -> list[int]:
        return [self.steps.calls.index(name) for name in names]


@pytest.fixture
def bench() -> Bench:
    return Bench()


def held(report: PassReport) -> dict[DueExit, HoldReason]:
    return {waiting.due: waiting.why for waiting in report.held_exits}


# --- ordre ------------------------------------------------------------------------------------------------------------


def test_a_first_pass_runs_every_step_in_order(bench: Bench) -> None:
    """La passerelle est fermée au démarrage : le premier passage la reconstruit, ce qui vaut balayage."""
    bench.steps.due, bench.steps.waiting = (CLOSE, CANCEL), 1
    report = bench.loop.run_once()
    assert bench.steps.calls == [
        "quotes",
        "rebuild",
        "positions",
        "due",
        "exit:7",
        "exit:9",
        "decide",
        "due",
        "due",
        "settle",
        "integrity",
        "register",
        "intent",
        "snapshot",
        "beat",
    ]
    assert (report.health, report.failed, report.held_exits, report.intents) == (PassHealth.HEALTHY, (), (), 1)


def test_a_later_pass_sweeps_when_its_period_is_over(bench: Bench) -> None:
    bench.started()
    bench.clock.advance(9)
    bench.loop.run_once()
    assert "sweep" not in bench.steps.calls
    bench.again()
    bench.clock.advance(1)
    bench.loop.run_once()
    assert bench.steps.calls.count("sweep") == 1
    assert bench.order("quotes", "sweep", "positions") == sorted(bench.order("quotes", "sweep", "positions"))
    assert "rebuild" not in bench.steps.calls
    bench.again()
    bench.clock.advance(9)
    bench.loop.run_once()
    assert "sweep" not in bench.steps.calls


def test_an_open_gateway_is_never_rebuilt_for_nothing(bench: Bench) -> None:
    """Une reconstruction ferme la passerelle si elle échoue : elle n'a lieu que si quelque chose est retenu."""
    bench.started()
    bench.clock.advance(3600)
    assert bench.loop.run_once().health is PassHealth.HEALTHY
    assert "rebuild" not in bench.steps.calls


def test_the_integrity_check_waits_for_its_period_and_never_precedes_an_exit(bench: Bench) -> None:
    bench.steps.due = (CLOSE,)
    bench.loop.run_once()
    assert bench.order("exit:7", "integrity") == sorted(bench.order("exit:7", "integrity"))
    bench.again()
    bench.clock.advance(599)
    bench.loop.run_once()
    assert "integrity" not in bench.steps.calls
    bench.clock.advance(1)
    bench.loop.run_once()
    assert bench.steps.calls.count("integrity") == 1


def test_a_slow_integrity_check_is_measured_and_delays_no_exit(bench: Bench) -> None:
    left: list[float] = []

    def slow() -> None:
        bench.seconds += 40.0

    bench.steps.due = (CLOSE,)
    bench.steps.during = {"integrity": slow, "exit:7": lambda: left.append(bench.seconds)}
    report = bench.loop.run_once()
    assert left == [0.0]
    assert report.integrity_seconds == 40.0
    bench.again()
    assert bench.loop.run_once().integrity_seconds is None


# --- étapes en échec --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "step"),
    [
        ("settle", Step.SETTLEMENT),
        ("integrity", Step.INTEGRITY),
        ("register", Step.REGISTER),
        ("snapshot", Step.SNAPSHOT),
    ],
)
def test_a_known_failure_after_the_exits_degrades_the_pass_and_stops_nothing(
    bench: Bench, name: str, step: Step
) -> None:
    bench.steps.due, bench.steps.fail = (CLOSE,), {name}
    with capture_logs() as logs:
        report = bench.loop.run_once()
    assert (report.health, report.failed) == (PassHealth.DEGRADED, (step,))
    assert "exit:7" in bench.steps.calls and bench.steps.beats == [False]
    assert [(e["event"], e["step"]) for e in logs if e["event"] == "loop.step_failed"] == [
        ("loop.step_failed", step.value)
    ]


def test_an_unwritten_heartbeat_is_told(bench: Bench) -> None:
    bench.steps.fail = {"beat"}
    with capture_logs() as logs:
        report = bench.loop.run_once()
    assert (report.health, report.failed) == (PassHealth.DEGRADED, (Step.HEARTBEAT,))
    assert [e["step"] for e in logs if e["event"] == "loop.step_failed"] == [Step.HEARTBEAT.value]


def test_a_failed_sweep_rebuilds_in_the_same_pass_before_any_exit(bench: Bench) -> None:
    bench.started()
    bench.clock.advance(10)
    bench.steps.due, bench.steps.fail = (CLOSE,), {"sweep"}
    report = bench.loop.run_once()
    assert bench.steps.calls[:4] == ["quotes", "sweep", "rebuild", "positions"]
    assert "exit:7" in bench.steps.calls
    assert (report.health, report.failed) == (PassHealth.DEGRADED, (Step.SWEEP,))


def test_nothing_leaves_when_the_rebuild_after_a_failed_sweep_fails_too(bench: Bench) -> None:
    bench.started()
    bench.clock.advance(10)
    bench.steps.due, bench.steps.waiting, bench.steps.fail = (CLOSE, CANCEL), 1, {"sweep", "rebuild"}
    report = bench.loop.run_once()
    assert not [c for c in bench.steps.calls if c.startswith("exit:") or c == "intent"]
    assert report.failed == (Step.SWEEP, Step.REBUILD)
    assert held(report) == dict.fromkeys((CLOSE, CANCEL), HoldReason.GATEWAY_CLOSED)


def test_a_closed_gateway_is_rebuilt_again_only_after_its_delay_and_told_each_time(bench: Bench) -> None:
    bench.steps.fail = {"rebuild"}
    with capture_logs() as logs:
        for _ in range(6):  # de 0 à 5 s : un essai au début, un second à l'échéance exacte
            assert bench.loop.run_once().health is PassHealth.DEGRADED
            bench.clock.advance(1)
    assert bench.steps.calls.count("rebuild") == 2
    assert len([e for e in logs if e["event"] == "loop.step_failed" and e["step"] == Step.REBUILD.value]) == 2
    assert bench.steps.beats == [False] * 6


def test_a_command_set_aside_is_tried_again_without_a_restart_after_the_exits(bench: Bench) -> None:
    """La passerelle laisse passer les sorties mais retient les entrées : une nouvelle reconstruction, après les
    sorties du passage, réessaie la commande mise de côté."""
    bench.steps.opens_entries = False
    bench.loop.run_once()
    bench.again()
    bench.steps.due = (CLOSE,)
    bench.clock.advance(59)
    assert bench.loop.run_once().health is PassHealth.DEGRADED
    assert "rebuild" not in bench.steps.calls
    bench.clock.advance(1)
    bench.steps.due, bench.steps.opens_entries, bench.steps.waiting = (CLOSE,), True, 1
    bench.again()
    report = bench.loop.run_once()
    assert bench.order("exit:7", "settle", "rebuild", "intent") == sorted(
        bench.order("exit:7", "settle", "rebuild", "intent")
    )
    assert (report.health, report.intents) == (PassHealth.HEALTHY, 1)


def test_unread_positions_hold_closes_and_entries_but_not_a_cancellation(bench: Bench) -> None:
    bench.steps.due, bench.steps.waiting, bench.steps.fail = (CLOSE, CANCEL), 1, {"positions"}
    report = bench.loop.run_once()
    assert "exit:7" not in bench.steps.calls and "exit:9" in bench.steps.calls
    assert "intent" not in bench.steps.calls
    assert (report.failed, held(report)) == ((Step.POSITIONS,), {CLOSE: HoldReason.POSITIONS_UNREAD})


def test_unreadable_duties_degrade_the_pass_and_hold_the_entries(bench: Bench) -> None:
    bench.steps.due, bench.steps.waiting = None, 1
    report = bench.loop.run_once()
    assert report.failed == (Step.EXITS,)
    assert "intent" not in bench.steps.calls


# --- sorties ----------------------------------------------------------------------------------------------------------


def test_a_failed_exit_does_not_stop_the_others(bench: Bench) -> None:
    bench.steps.due, bench.steps.fail, bench.steps.waiting = (CLOSE, OTHER_CLOSE), {"exit:7"}, 1
    report = bench.loop.run_once()
    assert [c for c in bench.steps.calls if c.startswith("exit:")] == ["exit:7", "exit:8"]
    assert (report.health, report.failed, report.intents) == (PassHealth.DEGRADED, (Step.EXITS,), 0)


def test_a_gateway_closed_by_one_exit_holds_the_next(bench: Bench) -> None:
    def close_the_gateway() -> None:
        bench.steps.exits_are_open = bench.steps.entries_are_open = False

    bench.steps.due, bench.steps.fail = (CLOSE, OTHER_CLOSE), {"exit:7"}
    bench.steps.during = {"exit:7": close_the_gateway}
    report = bench.loop.run_once()
    assert "exit:8" not in bench.steps.calls and "settle" not in bench.steps.calls
    assert held(report) == {OTHER_CLOSE: HoldReason.GATEWAY_CLOSED}


def test_an_exit_already_due_leaves_before_the_mandate_is_read_and_the_new_one_after(bench: Bench) -> None:
    bench.steps.due, bench.steps.decided, bench.steps.stays = (CLOSE,), (OTHER_CLOSE,), {CLOSE}
    report = bench.loop.run_once()
    assert bench.order("exit:7", "decide", "exit:8") == sorted(bench.order("exit:7", "decide", "exit:8"))
    assert bench.steps.calls.count("exit:7") == 1  # encore due, elle ne repart pas au même passage
    assert (report.health, report.held_exits, report.still_due) == (PassHealth.DEGRADED, (), (CLOSE,))


def test_a_mandate_that_cannot_be_read_holds_only_the_new_decisions(bench: Bench) -> None:
    bench.steps.due, bench.steps.decided, bench.steps.waiting = (CLOSE,), (OTHER_CLOSE,), 1
    bench.steps.fail = {"decide"}
    report = bench.loop.run_once()
    assert "exit:7" in bench.steps.calls and "exit:8" not in bench.steps.calls
    assert (report.health, report.failed, report.intents) == (PassHealth.DEGRADED, (Step.DECISIONS,), 0)
    bench.again()
    bench.steps.fail = set()
    assert bench.loop.run_once().health is PassHealth.HEALTHY
    assert "exit:8" in bench.steps.calls


def test_an_exception_while_deciding_stops_the_account_after_the_exits_already_due(bench: Bench) -> None:
    bench.steps.due, bench.steps.crash = (CLOSE, CANCEL), {"decide"}
    assert bench.loop.run_once().health is PassHealth.STOPPED
    assert {"exit:7", "exit:9"} <= set(bench.steps.calls)


def test_a_slow_mandate_reading_holds_only_the_new_close_until_the_next_pass(bench: Bench) -> None:
    bench.steps.due, bench.steps.decided = (CLOSE,), (OTHER_CLOSE,)
    slow(bench, "decide")
    with capture_logs() as logs:
        report = bench.loop.run_once()
    assert "exit:7" in bench.steps.calls and "exit:8" not in bench.steps.calls
    assert held(report) == {OTHER_CLOSE: HoldReason.NO_CURRENT_PRICE}
    assert [e["position_tickets"] for e in logs if e["event"] == "loop.exits_held"] == [[8]]
    bench.again()
    slow(bench)
    assert bench.loop.run_once().held_exits == ()
    assert "exit:8" in bench.steps.calls


def test_a_held_exit_is_told_once_per_pass(bench: Bench) -> None:
    bench.steps.due, bench.steps.decided, bench.steps.quotes = (CLOSE,), (OTHER_CLOSE,), Quotes.FAILED
    with capture_logs() as logs:
        report = bench.loop.run_once()
    assert held(report) == dict.fromkeys((CLOSE, OTHER_CLOSE), HoldReason.NO_CURRENT_PRICE)
    assert [e["position_tickets"] for e in logs if e["event"] == "loop.exits_held"] == [[7, 8]]


def test_duties_that_become_unreadable_after_the_decisions_degrade_the_pass(bench: Bench) -> None:
    def hide() -> None:
        bench.steps.due = None

    bench.steps.due, bench.steps.waiting, bench.steps.during = (CLOSE,), 1, {"decide": hide}
    report = bench.loop.run_once()
    assert "exit:7" in bench.steps.calls
    assert (report.failed, report.intents) == ((Step.EXITS,), 0)


def test_nothing_is_decided_on_positions_that_were_not_read(bench: Bench) -> None:
    bench.steps.fail = {"positions"}
    bench.loop.run_once()
    assert "decide" not in bench.steps.calls


def test_a_decision_is_written_even_while_the_gateway_is_closed(bench: Bench) -> None:
    bench.steps.decided, bench.steps.fail = (CLOSE,), {"rebuild"}
    report = bench.loop.run_once()
    assert "decide" in bench.steps.calls and "exit:7" not in bench.steps.calls
    assert held(report) == {CLOSE: HoldReason.GATEWAY_CLOSED}


@pytest.mark.parametrize("quotes", [Quotes.FAILED, Quotes.CLOSED])
def test_without_a_current_price_a_close_stays_due_and_leaves_at_the_next_pass(bench: Bench, quotes: Quotes) -> None:
    bench.steps.due, bench.steps.waiting, bench.steps.quotes = (CLOSE, CANCEL), 1, quotes
    with capture_logs() as logs:
        report = bench.loop.run_once()
    assert "exit:7" not in bench.steps.calls and "exit:9" in bench.steps.calls
    assert "intent" not in bench.steps.calls
    assert held(report) == {CLOSE: HoldReason.NO_CURRENT_PRICE}
    assert report.health is PassHealth.DEGRADED
    told = [e for e in logs if e["event"] == "loop.exits_held"]
    assert [(e["position_tickets"], e["order_tickets"], e["log_level"]) for e in told] == [([7], [], "error")]
    assert (told[0]["why"], told[0]["longest_wait_seconds"]) == ([HoldReason.NO_CURRENT_PRICE.value], 30)
    bench.again()
    bench.steps.quotes = Quotes.CURRENT
    assert bench.loop.run_once().held_exits == ()
    assert "exit:7" in bench.steps.calls


def test_a_held_exit_keeps_the_instant_it_became_due(bench: Bench) -> None:
    """Le compte rendu compte depuis l'échéance, jamais depuis la première retenue ni le dernier passage."""
    bench.steps.due, bench.steps.quotes = (CLOSE,), Quotes.FAILED
    waits = []
    for _ in range(3):
        (waiting,) = bench.loop.run_once().held_exits
        assert waiting.due.due_since == DUE
        waits.append(waiting.waited.total_seconds())
        bench.clock.advance(20)
    assert waits == [30, 50, 70]


def test_the_alert_tells_the_longest_wait(bench: Bench) -> None:
    later = replace(OTHER_CLOSE, due_since=NOW - timedelta(seconds=5))
    bench.steps.due, bench.steps.quotes = (later, CLOSE), Quotes.FAILED
    with capture_logs() as logs:
        bench.loop.run_once()
    (told,) = [e for e in logs if e["event"] == "loop.exits_held"]
    assert (told["position_tickets"], told["longest_wait_seconds"]) == ([8, 7], 30)


@pytest.mark.parametrize(
    ("age", "failed"),
    [(0, False), (10, False), (10.001, True), (-0.001, True), (None, True)],
    ids=["now", "at-the-limit", "too-old", "from-the-future", "never-quoted"],
)
def test_a_quote_said_current_is_checked_against_the_configured_age(
    bench: Bench, age: float | None, failed: bool
) -> None:
    bench.steps.quoted_at = lambda: None if age is None else bench.clock.now() - timedelta(seconds=age)
    bench.steps.due, bench.steps.waiting = (CLOSE,), 1
    report = bench.loop.run_once()
    assert report.failed == ((Step.QUOTES,) if failed else ())
    assert held(report) == ({CLOSE: HoldReason.NO_CURRENT_PRICE} if failed else {})
    assert report.intents == (0 if failed else 1)


def slow(bench: Bench, *names: str) -> None:
    """Ces étapes durent 11 s : la cotation de l'étape 1 dépasse alors son âge réglé, 10 s."""
    bench.steps.during = dict.fromkeys(names, lambda: bench.clock.advance(11))


def test_a_slow_rebuild_holds_the_next_close(bench: Bench) -> None:
    bench.steps.due, bench.steps.waiting = (CLOSE, CANCEL), 1
    slow(bench, "rebuild")
    report = bench.loop.run_once()
    assert held(report) == {CLOSE: HoldReason.NO_CURRENT_PRICE}
    assert "exit:9" in bench.steps.calls and "intent" not in bench.steps.calls
    assert report.health is PassHealth.DEGRADED
    bench.again()
    slow(bench)
    assert bench.loop.run_once().held_exits == ()
    assert "exit:7" in bench.steps.calls


def test_a_slow_first_exit_holds_the_next_close(bench: Bench) -> None:
    bench.steps.due = (CLOSE, OTHER_CLOSE)
    slow(bench, "exit:7")
    report = bench.loop.run_once()
    assert "exit:7" in bench.steps.calls and "exit:8" not in bench.steps.calls
    assert held(report) == {OTHER_CLOSE: HoldReason.NO_CURRENT_PRICE}


def test_a_slow_step_before_the_intents_holds_them_and_says_so(bench: Bench) -> None:
    bench.steps.waiting = 1
    slow(bench, "register")
    report = bench.loop.run_once()
    assert (report.intents, bench.steps.waiting) == (0, 1)
    assert (report.health, report.failed) == (PassHealth.DEGRADED, (Step.QUOTES,))


def test_a_slow_intent_holds_the_next_one() -> None:
    bench = Bench(replace(SETTINGS, max_intents_per_pass=3))
    bench.steps.waiting = 3
    slow(bench, "intent")
    report = bench.loop.run_once()
    assert (report.intents, bench.steps.waiting, report.failed) == (1, 2, (Step.QUOTES,))


def test_a_quote_from_the_future_stays_refused_for_the_whole_pass(bench: Bench) -> None:
    """L'horloge la rattrape pendant le passage ; elle n'en devient pas sûre."""
    bench.steps.quoted_at = lambda: bench.clock.now() + timedelta(seconds=5)
    bench.steps.due, bench.steps.waiting = (CLOSE,), 1
    slow(bench, "rebuild")
    report = bench.loop.run_once()
    assert held(report) == {CLOSE: HoldReason.NO_CURRENT_PRICE}
    assert (report.intents, report.failed) == (0, (Step.QUOTES,))


def test_the_last_quote_of_a_closed_market_is_never_too_old(bench: Bench) -> None:
    bench.steps.quotes, bench.steps.quoted_at = Quotes.CLOSED, lambda: NOW - timedelta(days=2)
    assert bench.loop.run_once().failed == ()


def test_a_closed_market_is_not_a_failure(bench: Bench) -> None:
    """Rien à fermer, tout a réussi : le service est sain, même s'il ne réclame aucune intention."""
    bench.steps.quotes, bench.steps.waiting = Quotes.CLOSED, 1
    report = bench.loop.run_once()
    assert (report.health, report.failed) == (PassHealth.HEALTHY, ())
    assert "intent" not in bench.steps.calls


def test_failed_quotes_are_a_failure(bench: Bench) -> None:
    bench.steps.fail = {"quotes"}
    report = bench.loop.run_once()
    assert (report.health, report.failed) == (PassHealth.DEGRADED, (Step.QUOTES,))


# --- sorties encore dues ----------------------------------------------------------------------------------------------


def test_an_exit_still_due_after_its_step_is_named_and_the_pass_is_not_healthy(bench: Bench) -> None:
    bench.steps.due, bench.steps.stays, bench.steps.waiting = (CLOSE, CANCEL), {CLOSE}, 1
    with capture_logs() as logs:
        report = bench.loop.run_once()
    assert (report.health, report.still_due, report.held_exits) == (PassHealth.DEGRADED, (CLOSE,), ())
    assert bench.steps.beats == [False]
    assert (report.failed, report.intents) == ((), 1)  # la règle « sortie due » refuse l'entrée, pas la boucle
    told = [e for e in logs if e["event"] == "loop.exits_still_due"]
    assert [(e["position_tickets"], e["order_tickets"], e["log_level"]) for e in told] == [([7], [], "warning")]


def test_the_pass_is_healthy_again_once_nothing_is_due(bench: Bench) -> None:
    bench.steps.due, bench.steps.stays = (CLOSE,), {CLOSE}
    assert bench.loop.run_once().health is PassHealth.DEGRADED
    bench.steps.stays = set()
    bench.again()
    report = bench.loop.run_once()
    assert (report.health, report.still_due, bench.steps.beats) == (PassHealth.HEALTHY, (), [True])


def test_an_exit_decided_in_this_pass_and_still_due_is_named_too(bench: Bench) -> None:
    bench.steps.decided, bench.steps.stays = (OTHER_CLOSE,), {OTHER_CLOSE}
    report = bench.loop.run_once()
    assert (report.health, report.still_due) == (PassHealth.DEGRADED, (OTHER_CLOSE,))


def test_a_held_exit_is_not_named_twice(bench: Bench) -> None:
    bench.steps.due, bench.steps.stays, bench.steps.quotes = (CLOSE, CANCEL), {CANCEL}, Quotes.CLOSED
    report = bench.loop.run_once()
    assert (held(report), report.still_due) == ({CLOSE: HoldReason.NO_CURRENT_PRICE}, (CANCEL,))


def test_a_failed_exit_is_a_failed_step_and_still_due(bench: Bench) -> None:
    bench.steps.due, bench.steps.fail = (CLOSE,), {"exit:7"}
    report = bench.loop.run_once()
    assert (report.failed, report.still_due) == ((Step.EXITS,), (CLOSE,))


def test_a_book_that_becomes_unreadable_after_the_exits_is_never_nothing_due(bench: Bench) -> None:
    def hide() -> None:
        bench.steps.due = None

    bench.steps.due, bench.steps.decided, bench.steps.waiting = (CLOSE,), (OTHER_CLOSE,), 1
    bench.steps.during = {"exit:8": hide}
    report = bench.loop.run_once()
    assert (report.health, report.failed, report.still_due) == (PassHealth.DEGRADED, (Step.EXITS,), ())
    assert report.intents == 0


# --- intentions -------------------------------------------------------------------------------------------------------


def test_no_intent_is_claimed_while_entries_are_closed(bench: Bench) -> None:
    bench.steps.opens_entries, bench.steps.waiting = False, 1
    report = bench.loop.run_once()
    assert "intent" not in bench.steps.calls and bench.steps.waiting == 1
    assert report.health is PassHealth.DEGRADED and bench.steps.beats == [False]


@pytest.mark.parametrize(("limit", "waiting", "taken"), [(1, 3, 1), (2, 3, 2), (5, 3, 3)])
def test_a_pass_takes_at_most_the_configured_number_of_intents(limit: int, waiting: int, taken: int) -> None:
    bench = Bench(replace(SETTINGS, max_intents_per_pass=limit))
    bench.steps.waiting = waiting
    assert bench.loop.run_once().intents == taken
    assert bench.steps.waiting == waiting - taken


def test_an_empty_queue_is_not_a_failure(bench: Bench) -> None:
    report = bench.loop.run_once()
    assert "intent" in bench.steps.calls
    assert (report.health, report.failed, report.intents) == (PassHealth.HEALTHY, (), 0)


def test_a_queue_that_cannot_be_read_is_never_an_empty_one() -> None:
    """Un essai par passage : la file se retente au suivant, et l'écran dit que le service est dégradé."""
    bench = Bench(replace(SETTINGS, max_intents_per_pass=3))
    bench.steps.waiting, bench.steps.fail = 3, {"intent"}
    with capture_logs() as logs:
        report = bench.loop.run_once()
    assert (report.health, report.failed, report.intents) == (PassHealth.DEGRADED, (Step.INTENTS,), 0)
    assert bench.steps.calls.count("intent") == 1 and "snapshot" in bench.steps.calls
    assert bench.steps.beats == [False]
    assert [e["step"] for e in logs if e["event"] == "loop.step_failed"] == [Step.INTENTS.value]
    bench.steps.fail = set()
    report = bench.loop.run_once()
    assert (report.health, report.intents) == (PassHealth.HEALTHY, 3)


def test_an_intent_that_closes_the_entries_is_the_last_of_the_pass() -> None:
    bench = Bench(replace(SETTINGS, max_intents_per_pass=3))

    def close_the_entries() -> None:
        bench.steps.entries_are_open = False

    bench.steps.waiting, bench.steps.during = 3, {"intent": close_the_entries}
    report = bench.loop.run_once()
    assert (report.intents, report.health) == (1, PassHealth.DEGRADED)


def test_a_requested_stop_finishes_the_pass_and_claims_no_new_intent(bench: Bench) -> None:
    bench.steps.due, bench.steps.waiting = (CLOSE,), 1
    bench.loop.request_stop()
    report = bench.loop.run_once()
    assert "exit:7" in bench.steps.calls and "intent" not in bench.steps.calls
    assert bench.steps.calls[-1] == "beat" and report.health is PassHealth.HEALTHY


# --- défauts ----------------------------------------------------------------------------------------------------------

EVERY_STEP = (
    "quotes",
    "rebuild",
    "positions",
    "due",
    "decide",
    "settle",
    "integrity",
    "register",
    "intent",
    "snapshot",
    "beat",
)


@pytest.mark.parametrize("name", EVERY_STEP)
def test_an_exception_is_a_defect_that_stops_the_account_in_plain_sight(bench: Bench, name: str) -> None:
    bench.steps.crash = {name}
    with capture_logs() as logs:
        report = bench.loop.run_once()
    assert report.health is PassHealth.STOPPED
    assert bench.steps.beats == ([True] if name == "beat" else [])
    stopped = [e for e in logs if e["event"] == "loop.account_stopped"]
    assert [(e["log_level"], e["account_ref"], e["error"]) for e in stopped] == [("critical", A, "RuntimeError")]
    assert SENTENCE not in str(logs)
    bench.again()
    with pytest.raises(LoopStoppedError):
        bench.loop.run_once()
    assert bench.steps.calls == []


def test_a_defect_names_the_exits_and_the_commands_left_without_an_amount(bench: Bench) -> None:
    bench.steps.due, bench.steps.crash = (CLOSE, CANCEL), {"positions"}
    with capture_logs() as logs:
        bench.loop.run_once()
    assert not [c for c in bench.steps.calls if c.startswith("exit:")]
    stopped = next(e for e in logs if e["event"] == "loop.account_stopped")
    assert (stopped["position_tickets"], stopped["order_tickets"]) == ([7], [9])
    assert stopped["unsettled_commands"] == [str(UNSETTLED)]
    assert set(stopped) == {
        "event",
        "log_level",
        "account_ref",
        "error",
        "position_tickets",
        "order_tickets",
        "unsettled_commands",
    }


def test_a_defect_that_hides_the_duties_says_so(bench: Bench) -> None:
    """Le défaut peut aussi empêcher de lire ce qui reste dû : l'arrêt a lieu quand même, et l'inconnu s'écrit."""
    bench.steps.crash = {"due", "unsettled"}
    with capture_logs() as logs:
        assert bench.loop.run_once().health is PassHealth.STOPPED
    stopped = next(e for e in logs if e["event"] == "loop.account_stopped")
    assert (stopped["position_tickets"], stopped["order_tickets"], stopped["unsettled_commands"]) == (None, None, None)


def test_a_defect_in_one_exit_lets_the_others_leave_then_stops(bench: Bench) -> None:
    bench.steps.due, bench.steps.crash = (CLOSE, OTHER_CLOSE), {"exit:7"}
    assert bench.loop.run_once().health is PassHealth.STOPPED
    assert "exit:8" in bench.steps.calls
    assert not {"settle", "integrity", "register", "intent", "snapshot", "beat"} & set(bench.steps.calls)


def raising(error: Exception) -> Callable[[], None]:
    def defect() -> None:
        raise error

    return defect


def stop_error(bench: Bench) -> str:
    """Arrête le compte et rend le type du défaut que l'alerte nomme."""
    with capture_logs() as logs:
        assert bench.loop.run_once().health is PassHealth.STOPPED
    (told,) = [e for e in logs if e["event"] == "loop.account_stopped"]
    return str(told["error"])


def test_a_defect_in_one_exit_still_lets_the_mandate_be_read_and_its_exits_leave(bench: Bench) -> None:
    bench.steps.due, bench.steps.decided, bench.steps.crash = (CLOSE,), (OTHER_CLOSE,), {"exit:7"}
    assert bench.loop.run_once().health is PassHealth.STOPPED
    assert bench.order("exit:7", "decide", "exit:8") == sorted(bench.order("exit:7", "decide", "exit:8"))
    assert not {"settle", "integrity", "register", "intent", "snapshot", "beat"} & set(bench.steps.calls)


@pytest.mark.parametrize("later", ["decide", "exit:8"])
def test_the_first_defect_is_the_one_reported(bench: Bench, later: str) -> None:
    bench.steps.due, bench.steps.decided = (CLOSE,), (OTHER_CLOSE,)
    bench.steps.during = {"exit:7": raising(LookupError(SENTENCE)), later: raising(ValueError(SENTENCE))}
    assert stop_error(bench) == "LookupError"
    assert later in bench.steps.calls


def test_a_book_that_raises_after_a_defect_does_not_hide_it(bench: Bench) -> None:
    def break_the_book() -> None:
        bench.steps.crash = {"due"}

    bench.steps.due = (CLOSE,)
    bench.steps.during = {"exit:7": raising(LookupError(SENTENCE)), "decide": break_the_book}
    assert stop_error(bench) == "LookupError"


def test_exits_written_before_the_decision_raised_leave_too(bench: Bench) -> None:
    """La règle écrit position par position : ce qui est au carnet part, même si la suite a levé."""

    def write_then_raise() -> None:
        bench.steps.due = (OTHER_CLOSE,)
        raise ValueError(SENTENCE)

    bench.steps.during = {"decide": write_then_raise}
    assert stop_error(bench) == "ValueError"
    assert "exit:8" in bench.steps.calls


def test_a_defect_on_unread_positions_decides_nothing(bench: Bench) -> None:
    bench.steps.due, bench.steps.crash, bench.steps.fail = (CANCEL,), {"exit:9"}, {"positions"}
    assert bench.loop.run_once().health is PassHealth.STOPPED
    assert "decide" not in bench.steps.calls


def test_a_brutal_stop_is_never_caught(bench: Bench) -> None:
    def interrupt() -> None:
        raise KeyboardInterrupt

    bench.steps.during = {"register": interrupt}
    with pytest.raises(KeyboardInterrupt):
        bench.loop.run_once()
    assert bench.steps.beats == []


def test_a_pass_never_starts_inside_another(bench: Bench) -> None:
    """Un envoi bloqué ne peut donc ni reconstruire, ni pousser une cotation, ni écrire une issue inconnue."""
    seen: list[type[Exception]] = []

    def again() -> None:
        bench.clock.advance(3600)
        before = list(bench.steps.calls)
        try:
            bench.loop.run_once()
        except LoopBusyError as error:
            seen.append(type(error))
        assert bench.steps.calls == before

    bench.steps.due, bench.steps.during = (CLOSE,), {"exit:7": again}
    report = bench.loop.run_once()
    assert seen == [LoopBusyError]
    assert report.failed == (Step.QUOTES,)  # une heure bloquée : le passage finit, sans prix à jour pour une entrée


# --- simulation seulement ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("environment", [kind for kind in EnvironmentKind if kind is not EnvironmentKind.SIMULATION])
def test_the_loop_refuses_any_base_that_is_not_a_simulation(environment: EnvironmentKind) -> None:
    """« Sans prix, pas de fermeture » n'a de sens qu'avec un courtier factice."""
    with pytest.raises(LoopEnvironmentError, match="SIMULATION"):
        Bench(environment=environment)


# --- réglages et forme ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "wrong",
    [
        {"quote_max_age": timedelta(0)},
        {"rebuild_retry": timedelta(0)},
        {"set_aside_retry": timedelta(seconds=4)},
        {"sweep_period": timedelta(0)},
        {"integrity_period": timedelta(0)},
        {"max_intents_per_pass": 0},
    ],
)
def test_settings_out_of_range_are_refused(wrong: dict[str, Any]) -> None:
    assert replace(SETTINGS, set_aside_retry=SETTINGS.rebuild_retry)
    with pytest.raises(ValueError, match="réglage"):
        replace(SETTINGS, **wrong)


@pytest.mark.parametrize(("position", "order"), [(None, None), (7, 9)])
def test_a_due_exit_names_one_target(position: int | None, order: int | None) -> None:
    with pytest.raises(ValueError, match="cible"):
        DueExit(position_ticket=position, order_ticket=order, due_since=DUE)


def test_the_loop_never_sleeps_nor_reads_a_clock_of_its_own() -> None:
    source = Path(loop_module.__file__).read_text(encoding="utf-8")
    imported = {
        name.split(".")[0]
        for node in ast.walk(ast.parse(source))
        for name in (
            [alias.name for alias in node.names]
            if isinstance(node, ast.Import)
            else [node.module or ""]
            if isinstance(node, ast.ImportFrom)
            else []
        )
    }
    assert not imported & {"time", "threading", "asyncio", "random"}
    assert "now()" in source and "datetime.now" not in source and "sleep" not in source
