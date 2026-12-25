"""Une fermeture due depuis plus de 60 secondes se dit au propriétaire (``control_service.exit_alerts``).

- Le temps se compte depuis le moment où elle est devenue due, jamais depuis le dernier essai ni le démarrage.
- L'alerte se répète, dit la cause du moment, dit quand la fermeture part enfin, puis quand la position a disparu.
- Base coupée : les fermetures connues restent en retard ; « illisible » n'est jamais « rien n'attend ».
- Rien n'attend : une ligne par minute le dit quand même, et dit si les sorties se décident encore.
"""

from __future__ import annotations

import json
from collections.abc import MutableMapping
from dataclasses import replace
from datetime import datetime, timedelta
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.exc import DBAPIError, OperationalError
from structlog.testing import capture_logs

from tests.factories import NOW
from tests.simulated_service_support import Bench as ServiceBench
from tests.simulation_support import SESSION
from tests.stop_move_release_support import entered
from tests.unit.test_control_service_loop import CANCEL, CLOSE, OTHER_CLOSE, SETTINGS, A, Steps
from tests.unit.test_runtime_exit_sending import DUE_SINCE, HELD, Bench
from traderia.control.exit_book import (
    ExitEvent,
    ExitOpened,
    ExitStoreError,
    MemoryExitDutyStore,
    ReasonAdded,
)
from traderia.control.exit_issuance import ExitRefusal, ExitRefusedError
from traderia.control.position_origin import SignedEntry
from traderia.control_service.exit_alerts import DueSince, ExitAlerts, WaitCause
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.loop import DueExit, PassHealth, Quotes, SimulatedAccountLoop
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus, ManagementReason
from traderia.core.ports import BrokerDisconnectedError, FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.observability.logging import configure_logging
from traderia.runtime.exit_sending import SignedExitSender
from traderia.runtime.simulated_stores import SimulatedStores
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

FIRST: DueSince = (7, NOW)


class Watch:
    """L'alerte seule, avec une horloge murale et une horloge monotone que l'essai fait avancer."""

    def __init__(self) -> None:
        self.clock = FixedClock(NOW)
        self.monotonic = 0.0
        self.unconfirmed: list[ExitEvent] = []
        self.alerts = self.restarted()

    def restarted(self) -> ExitAlerts:
        self.alerts = ExitAlerts(
            A, unconfirmed=lambda: self.unconfirmed, clock=self.clock, monotonic=lambda: self.monotonic
        )
        return self.alerts

    def wait(self, seconds: float) -> None:
        self.clock.advance(seconds)
        self.monotonic += seconds


@pytest.fixture
def watch() -> Watch:
    return Watch()


def told(logs: list[MutableMapping[str, Any]], name: str) -> list[MutableMapping[str, Any]]:
    return [log for log in logs if log["event"] == f"exit_alert.{name}"]


def test_it_speaks_at_sixty_seconds_then_every_five_minutes(watch: Watch) -> None:
    spoken: list[int] = []
    for second in range(0, 721):
        with capture_logs() as logs:
            watch.alerts.look([FIRST])
        spoken += [second for _ in told(logs, "overdue")]
        watch.wait(1)
    assert spoken == [60, 360, 660]


def test_one_line_names_the_position_the_wait_and_the_cause(watch: Watch) -> None:
    watch.wait(75)
    watch.alerts.held_back(FIRST, WaitCause.BASE_SLOW)
    with capture_logs() as logs:
        watch.alerts.look([FIRST])
    [line] = told(logs, "overdue")
    assert line == {
        "event": "exit_alert.overdue",
        "log_level": "critical",
        "account_ref": A,
        "position_ticket": 7,
        "due_since": NOW.isoformat(),
        "waited_seconds": 75,
        "cause": "BASE_SLOW",
    }


def test_two_positions_have_two_lines(watch: Watch) -> None:
    watch.wait(61)
    with capture_logs() as logs:
        watch.alerts.look([(8, NOW), FIRST])
    assert [line["position_ticket"] for line in told(logs, "overdue")] == [7, 8]


def test_a_restart_never_resets_the_wait_and_tells_it_again(watch: Watch) -> None:
    watch.wait(61)
    watch.alerts.look([FIRST])
    watch.wait(5)
    with capture_logs() as logs:
        watch.restarted().look([FIRST])
    assert [line["waited_seconds"] for line in told(logs, "overdue")] == [66]


def test_a_clock_moved_back_does_not_silence_it(watch: Watch) -> None:
    watch.alerts.look([FIRST])
    watch.monotonic += 60
    watch.clock.advance(-3600)
    with capture_logs() as logs:
        watch.alerts.look([FIRST])
    assert [line["waited_seconds"] for line in told(logs, "overdue")] == [60]


def test_it_says_when_the_close_leaves_and_stays_open_until_the_position_is_gone(watch: Watch) -> None:
    watch.wait(70)
    with capture_logs() as logs:
        watch.alerts.look([FIRST])
        watch.wait(5)
        watch.alerts.left(FIRST)
        watch.alerts.look([FIRST])
        watch.wait(295)
        watch.alerts.look([FIRST])  # partie, mais toujours due : l'alerte se répète
        watch.wait(1)
        watch.alerts.look([])
        watch.alerts.look([])
    lines = [(log["event"], log["waited_seconds"], log["cause"]) for log in logs if "waited_seconds" in log]
    assert lines == [
        ("exit_alert.overdue", 70, "OTHER"),
        ("exit_alert.sent", 75, "PREVIOUS_UNSETTLED"),
        ("exit_alert.overdue", 370, "PREVIOUS_UNSETTLED"),
        ("exit_alert.cleared", 371, "PREVIOUS_UNSETTLED"),
    ]
    assert told(logs, "cleared")[0]["outcome"] == "POSITION_GONE"


def test_an_ordinary_close_says_nothing(watch: Watch) -> None:
    with capture_logs() as logs:
        watch.alerts.left(FIRST)
        watch.alerts.look([FIRST])
        watch.wait(59.9)
        watch.alerts.look([FIRST])
        watch.alerts.look([])
    assert {log["event"] for log in logs} == {"exit_alert.watching"}


def test_a_close_that_leaves_just_after_a_restart_is_told(watch: Watch) -> None:
    """L'ancien processus a alerté ; le nouveau envoie dès son premier passage, avant d'avoir rien dit."""
    watch.wait(90)
    with capture_logs() as logs:
        watch.restarted().left(FIRST)
    assert [line["waited_seconds"] for line in told(logs, "sent")] == [90]


def test_an_unreadable_book_never_means_nothing_waits(watch: Watch) -> None:
    watch.alerts.look([FIRST])
    watch.wait(60)
    with capture_logs() as logs:
        watch.alerts.look(None)
        watch.wait(300)
        watch.alerts.look(None)
    assert [line["waited_seconds"] for line in told(logs, "overdue")] == [60, 360]
    assert told(logs, "cleared") == []
    assert [(line["overdue_count"], line["book_read"]) for line in told(logs, "watching")] == [(1, False), (1, False)]


def test_a_restart_without_the_book_says_that_it_knows_nothing(watch: Watch) -> None:
    watch.wait(90)
    with capture_logs() as logs:
        watch.restarted().look(None)
    assert [(line["event"], line["overdue_count"], line["book_read"]) for line in logs] == [
        ("exit_alert.watching", 0, False)
    ]


def opened(at: datetime = NOW, ticket: int = 7) -> ExitOpened:
    return ExitOpened(account_ref=A, position_ticket=ticket, reason=ManagementReason.HOLDING_RULE, at=at)


@pytest.mark.parametrize("book", [[], None], ids=["carnet-lu", "carnet-illisible"])
def test_a_close_the_base_has_not_confirmed_waits_too(watch: Watch, book: list[DueSince] | None) -> None:
    """Décidée base coupée : le carnet ne la montre pas encore. Elle garde la même clé une fois confirmée."""
    watch.unconfirmed = [opened()]
    watch.alerts.held_back(FIRST, WaitCause.BROKER_DOWN)  # la lecture échoue aussi, à cause de la base
    with capture_logs() as logs:
        watch.alerts.look(book)
        watch.wait(60)
        watch.alerts.look(book)
        watch.unconfirmed = []
        watch.wait(10)
        watch.alerts.look([FIRST])
        watch.wait(10)
        watch.alerts.look([])
    lines = [(log["event"], log["waited_seconds"]) for log in logs if "waited_seconds" in log]
    assert lines == [("exit_alert.overdue", 60), ("exit_alert.cleared", 80)]
    assert told(logs, "overdue")[0]["cause"] == "BASE_DOWN"
    assert [line["overdue_count"] for line in told(logs, "watching")] == [0, 1]


def test_only_an_unconfirmed_opening_is_a_close_that_waits(watch: Watch) -> None:
    watch.unconfirmed = [ReasonAdded(account_ref=A, position_ticket=9, reason=ManagementReason.KILL_SWITCH, at=NOW)]
    watch.wait(90)
    with capture_logs() as logs:
        watch.alerts.look([])
    assert told(logs, "overdue") == []


def test_it_says_when_no_exit_could_be_decided_for_a_minute(watch: Watch) -> None:
    """Une fermeture peut être due sans que personne le constate : la surveillance ne dit pas que tout va bien."""
    with capture_logs() as logs:
        watch.alerts.look([])  # aucune décision depuis le démarrage
        watch.wait(1)
        watch.alerts.decided()
        watch.wait(59)
        watch.alerts.look([])  # la dernière a 59 secondes
        watch.wait(60)
        watch.alerts.look([])
        watch.wait(60)
        watch.alerts.decided()
        watch.alerts.look([])
    assert [line["exits_decided"] for line in told(logs, "watching")] == [False, True, False, True]


def test_it_says_every_minute_that_it_watches(watch: Watch) -> None:
    with capture_logs() as logs:
        for _ in range(181):
            watch.alerts.look([])
            watch.wait(1)
    lines = told(logs, "watching")
    assert [(line["account_ref"], line["overdue_count"], line["book_read"]) for line in lines] == [(A, 0, True)] * 4


def test_the_same_position_due_again_is_another_alert(watch: Watch) -> None:
    watch.wait(61)
    again: DueSince = (7, NOW + timedelta(seconds=61))
    with capture_logs() as logs:
        watch.alerts.look([FIRST])
        watch.alerts.look([again])
        watch.wait(60)
        watch.alerts.look([again])
    assert [line["due_since"] for line in told(logs, "overdue")] == [NOW.isoformat(), again[1].isoformat()]
    assert [line["due_since"] for line in told(logs, "cleared")] == [NOW.isoformat()]


# --- dans la boucle


class Looped:
    def __init__(self, *due: DueExit) -> None:
        self.clock = FixedClock(NOW)
        self.steps = Steps(self.clock)
        self.steps.due = due
        self.steps.stays = set(due)
        self.loop = SimulatedAccountLoop(
            self.steps,
            environment=EnvironmentKind.SIMULATION,
            account_ref=A,
            settings=SETTINGS,
            clock=self.clock,
            monotonic=self.seconds,
            alerts=ExitAlerts(A, unconfirmed=tuple, clock=self.clock, monotonic=self.seconds),
        )

    def seconds(self) -> float:
        return (self.clock.now() - NOW).total_seconds()

    def later(self, seconds: float) -> list[MutableMapping[str, Any]]:
        self.clock.advance(seconds)
        with capture_logs() as logs:
            self.loop.run_once()
        return told(logs, "overdue")


@pytest.mark.parametrize(
    ("trouble", "cause"),
    [("rebuild", "BASE_DOWN"), ("positions", "BROKER_DOWN"), ("quotes", "BROKER_DOWN"), ("closed", "MARKET_CLOSED")],
)
def test_the_loop_tells_why_a_held_close_waits(trouble: str, cause: str) -> None:
    looped = Looped(CLOSE)  # due depuis 30 secondes
    if trouble == "closed":
        looped.steps.quotes = Quotes.CLOSED
    else:
        looped.steps.fail = {trouble}
    assert looped.later(29) == []
    assert [(line["cause"], line["waited_seconds"]) for line in looped.later(1)] == [(cause, 60)]


@pytest.mark.parametrize("trouble", ["positions", "decide"])
def test_the_loop_says_that_exits_are_no_longer_decided(trouble: str) -> None:
    looped = Looped()
    spoken = []
    with capture_logs() as logs:
        for failing in (set(), {trouble}, {trouble}, set()):
            looped.steps.fail = failing
            looped.loop.run_once()
            spoken = [line["exits_decided"] for line in told(logs, "watching")]
            looped.clock.advance(60)
    assert spoken == [True, False, False, True]


def test_the_loop_measures_even_when_the_book_becomes_unreadable() -> None:
    looped = Looped(CLOSE, OTHER_CLOSE)
    looped.later(0)
    looped.steps.fail = {"due"}
    assert [line["position_ticket"] for line in looped.later(30)] == [7, 8]


def test_the_loop_tells_the_waits_before_it_stops_on_a_defect() -> None:
    looped = Looped(CLOSE)
    looped.steps.crash = {"exit:7"}
    looped.clock.advance(30)
    with capture_logs() as logs:
        assert looped.loop.run_once().health is PassHealth.STOPPED
    assert [line["position_ticket"] for line in told(logs, "overdue")] == [7]


def test_a_cancellation_is_not_a_position_left_open() -> None:
    assert Looped(CANCEL).later(3600) == []


# --- pourquoi l'essai n'a rien envoyé


class Noted(ExitAlerts):
    def __init__(self, clock: FixedClock) -> None:
        super().__init__(A, unconfirmed=tuple, clock=clock, monotonic=lambda: 0.0)
        self.causes: list[WaitCause | None] = []

    def held_back(self, due: DueSince, cause: WaitCause) -> None:
        assert due == (HELD, DUE_SINCE)
        self.causes.append(cause)

    def left(self, due: DueSince) -> None:
        assert due == (HELD, DUE_SINCE)
        self.causes.append(None)


def tried(bench: Bench, status: CommandStatus | None = CommandStatus.SENT) -> WaitCause | None:
    """Un essai de sortie ; rend sa cause, ou ``None`` si la fermeture est partie."""

    def send(command: ManagementCommand) -> object:
        bench.send(command)
        return status

    alerts = Noted(bench.clock)
    SignedExitSender(
        account_ref=A,
        recovery=bench.recovery,
        broker=bench.broker,
        spec=bench.spec,
        issuer=bench.issuer,
        send=send,
        read=bench.read,
        clock=bench.clock,
        alerts=alerts,
    ).act(DueExit(position_ticket=HELD, order_ticket=None, due_since=DUE_SINCE))
    [cause] = alerts.causes
    return cause


class RefusedError(Exception):
    def __init__(self, sqlstate: str | None) -> None:
        super().__init__("base")
        self.sqlstate = sqlstate


def base(sqlstate: str | None) -> DBAPIError:
    return OperationalError("SELECT 1", {}, RefusedError(sqlstate))


@pytest.mark.parametrize(
    ("status", "cause"),
    [
        (CommandStatus.SENT, None),
        (CommandStatus.FILLED, None),
        (CommandStatus.PARTIALLY_FILLED, None),
        (CommandStatus.UNKNOWN, None),  # a pu partir
        (CommandStatus.REJECTED, WaitCause.OTHER),
        (CommandStatus.EXPIRED, WaitCause.OTHER),
        (None, WaitCause.BASE_DOWN),  # journal des commandes en échec pendant l'envoi
    ],
)
def test_only_a_close_that_left_is_told_as_sent(status: CommandStatus | None, cause: WaitCause | None) -> None:
    assert tried(Bench(), status) is cause


@pytest.mark.parametrize(
    ("error", "cause"),
    [
        (ExitRefusedError(ExitRefusal.PREVIOUS_UNSETTLED), WaitCause.PREVIOUS_UNSETTLED),
        (ExitRefusedError(ExitRefusal.SPEC_MISSING), WaitCause.OTHER),
        (base("57014"), WaitCause.BASE_SLOW),
        (base("55P03"), WaitCause.BASE_SLOW),
        (base(None), WaitCause.BASE_DOWN),
    ],
    ids=["issue-inconnue", "autre-refus", "requete-trop-longue", "verrou-trop-long", "base-coupee"],
)
def test_a_close_that_is_not_signed_says_why(error: Exception, cause: WaitCause) -> None:
    bench = Bench()
    bench.issuer.error = error
    assert tried(bench) is cause


@pytest.mark.parametrize(("sqlstate", "cause"), [("57014", WaitCause.BASE_SLOW), (None, WaitCause.BASE_DOWN)])
def test_an_unreadable_previous_close_blames_the_base(sqlstate: str | None, cause: WaitCause) -> None:
    bench = Bench(last=CommandStatus.UNKNOWN)
    bench.read_error = CommandJournalError("lecture impossible")
    bench.read_error.__cause__ = base(sqlstate)
    assert tried(bench) is cause


def test_the_other_waits_are_named() -> None:
    broken = Bench()
    broken.broker.positions_error = BrokerDisconnectedError("coupé")
    assert tried(broken) is WaitCause.BROKER_DOWN
    assert tried(Bench(last=CommandStatus.UNKNOWN)) is WaitCause.PREVIOUS_UNSETTLED
    assert tried(Bench(rebuilt=False)) is WaitCause.BASE_DOWN


def test_a_position_that_may_be_another_one_is_a_doubt() -> None:
    """Une autre sortie est due, sa position n'est plus lue : la position lue est peut-être la même, rouverte."""
    bench = Bench()
    bench.recovery.exit_decided(A, 40, ManagementReason.HOLDING_RULE)
    bench.issuer.error = ExitRefusedError(ExitRefusal.PREVIOUS_UNSETTLED)
    assert tried(bench) is WaitCause.POSITION_DOUBT


def test_the_service_watches_its_loop_and_its_exits(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Une sortie due pour une position qui n'est plus lue, pendant qu'une position inconnue est ouverte : un doute, dit
    avec sa cause. Une fois l'entrée signée connue, la sortie finit et l'alerte se ferme."""
    signed: list[SignedEntry] = [entered(999)]

    class Service(ServiceBench):
        def stores(self) -> SimulatedStores:
            return replace(super().stores(), entries=lambda _: signed)

    bench = Service(monkeypatch, tmp_path)
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.publish(SESSION)
    bench.run(running, 4)
    (held,) = running.account.broker.positions()
    running.account.steps._parts.recovery.exit_decided(SESSION, 999, ManagementReason.HOLDING_RULE)
    with capture_logs() as waiting:
        bench.run(running, 40)
    signed.append(entered(held.identifier))
    with capture_logs() as finished:
        bench.run(running, 12)
    running.close()
    [late] = told(waiting, "overdue")
    assert (late["account_ref"], late["position_ticket"], late["cause"]) == (SESSION, 999, "POSITION_DOUBT")
    assert told(waiting, "watching") and all(line["book_read"] for line in told(waiting, "watching"))
    [gone] = told(finished, "cleared")
    assert (gone["position_ticket"], gone["due_since"]) == (999, late["due_since"])


def test_the_written_line_keeps_its_fields(watch: Watch) -> None:
    """Le filtre de rédaction du journal ne retire aucun champ que la notification lit."""
    stream = StringIO()
    configure_logging(stream=stream, service="test-alerte")
    watch.wait(61)
    watch.alerts.held_back(FIRST, WaitCause.POSITION_DOUBT)
    watch.alerts.look([FIRST])
    [late, _] = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert (late["position_ticket"], late["waited_seconds"], late["cause"]) == (7, 61, "POSITION_DOUBT")
    assert (late["account_ref"], late["due_since"]) == (A, NOW.isoformat())


class CutExits(MemoryExitDutyStore):
    cut = False

    def append(self, event: ExitEvent) -> int:
        if self.cut:
            raise ExitStoreError("base coupée")
        return super().append(event)


def test_a_close_decided_before_the_journal_is_read_is_known_too() -> None:
    """Redémarrage sur une base coupée, puis une fermeture se décide : elle a un nom avant que le carnet soit relu."""
    exits = CutExits()
    exits.cut = True
    recovery = ExitRecovery(exits, FixedClock(NOW), accounts=frozenset({A, SESSION}))
    recovery.exit_decided(A, 7, ManagementReason.HOLDING_RULE)
    before = recovery.unconfirmed(A)
    assert [(event.position_ticket, event.at) for event in before] == [FIRST]
    assert recovery.unconfirmed(SESSION) == ()
    exits.cut = False
    assert recovery.rebuild()
    assert recovery.unconfirmed(A) == before  # reprise telle quelle par le carnet


def test_the_service_tells_a_close_decided_while_the_base_is_cut(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """La base ne prend plus l'écriture des sorties, puis une fermeture se décide. Elle se dit à 60 secondes, avec la
    base pour cause. La base revient : la fermeture part, et l'alerte se ferme sous la même clé."""
    exits = CutExits()

    class Service(ServiceBench):
        def stores(self) -> SimulatedStores:
            return replace(super().stores(), exits=exits)

    bench = Service(monkeypatch, tmp_path)
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.publish(SESSION)
    bench.run(running, 4)
    (held,) = running.account.broker.positions()
    exits.cut = True
    running.account.steps._parts.recovery.exit_decided(SESSION, held.ticket, ManagementReason.HOLDING_RULE)
    with capture_logs() as cut:
        bench.run(running, 70)
    assert running.account.broker.positions() == (held,)
    exits.cut = False
    with capture_logs() as back:
        bench.run(running, 12)
    assert running.account.broker.positions() == ()
    running.close()
    [late] = told(cut, "overdue")
    assert (late["position_ticket"], late["cause"]) == (held.ticket, "BASE_DOWN")
    assert (told(cut, "watching")[-1]["overdue_count"], told(cut, "watching")[-1]["exits_decided"]) == (1, False)
    [sent], [gone] = told(back, "sent"), told(back, "cleared")
    assert sent["due_since"] == gone["due_since"] == late["due_since"]


def test_the_alert_never_changes_the_answer() -> None:
    """Avec ou sans alerte, le même essai rend la même chose et envoie la même commande."""
    plain, watched = Bench(), Bench()
    assert plain.act() is True
    assert tried(watched) is None
    assert len(plain.sent) == len(watched.sent) == 1
