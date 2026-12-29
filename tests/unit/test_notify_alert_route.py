"""Voie d'alerte durable : les bords que les deux premiers fichiers ne voyaient pas. Canaux factices seulement."""

from __future__ import annotations

import ast
import json
import multiprocessing
import time
from datetime import timedelta
from itertools import pairwise
from multiprocessing.sharedctypes import Synchronized
from pathlib import Path
from typing import Final

import pytest

import traderia
from tests.unit.test_notify_critical_lines import Log, Sends, kinds
from tests.unit.test_notify_durable import FAILED, REF, SENT, START, Channel, Post, ServiceLog, service, stop_notice
from traderia.core.contracts.enums import KillSwitchOrigin, MarginMode, ServiceState
from traderia.notify import off_coverage, watchdog
from traderia.notify.critical_lines import ENDS, KNOWN, CriticalLines
from traderia.notify.delivery import DeliveryOutcome, DeliveryStatus, FailureReason
from traderia.notify.grouping import TEXT_LIMIT, Grouping, Notice
from traderia.notify.incidents import AlertJournal, Event, Nature
from traderia.notify.messages import entries_paused, off_coverage_ended, off_coverage_repeated, off_coverage_started

pytestmark = pytest.mark.unit

REJECTED = DeliveryOutcome(DeliveryStatus.FAILED, 0, FailureReason.REJECTED)
OUR_LIMIT = DeliveryOutcome(DeliveryStatus.RATE_LIMITED, 0, None)


@pytest.fixture
def log(tmp_path: Path) -> Log:
    return Log(tmp_path)


# --- la prise en charge -----------------------------------------------------------------------------------------------


def test_the_two_watchers_take_an_accepted_alert_as_handed_over() -> None:
    """Sinon leur abandon après cinq essais reviendrait en silence."""
    assert DeliveryStatus.ACCEPTED in watchdog._DELIVERED and DeliveryStatus.ACCEPTED in off_coverage._DELIVERED


def test_the_same_notice_handed_over_twice_is_told_once(tmp_path: Path) -> None:
    post = Post(tmp_path, Channel(SENT))
    stop_notice(post)
    stop_notice(post)
    pause = entries_paused(KillSwitchOrigin.OWNER_CLI, START)
    post.notifier.send(pause)
    post.start()
    post.notifier.send(pause)
    post.wait(1)
    assert len(post.telegram.texts) == 2


def test_a_state_said_again_is_not_a_change(tmp_path: Path) -> None:
    post = Post(tmp_path, Channel(SENT))
    for state in (ServiceState.STOPPED, ServiceState.STOPPED, ServiceState.UNKNOWN):
        service(post, state)
        post.wait(1)
    assert len(post.telegram.texts) == 2


def test_an_account_off_coverage_is_told_reminded_and_ended(tmp_path: Path) -> None:
    post = Post(tmp_path, Channel(SENT))
    later = START + timedelta(minutes=30)
    known = {"open_positions": 1, "exits_due": 0}
    post.notifier.send(off_coverage_started(REF, MarginMode.RETAIL_NETTING, START, **known))
    post.wait(1)
    post.notifier.send(off_coverage_repeated(REF, MarginMode.RETAIL_NETTING, later, episode_started_at=START, **known))
    post.wait(1)
    post.notifier.send(off_coverage_ended(REF, later, episode_started_at=START, **known))
    post.wait(1)
    assert len(post.telegram.texts) == 3 and "Rappel" in post.telegram.texts[1] and "fin" in post.telegram.texts[2]
    assert [one.state for one in post.journal.incidents()] == [Event.CLOSED]


def test_a_flapping_service_during_a_long_cut_stays_one_short_message(tmp_path: Path) -> None:
    post = Post(tmp_path, Channel(FAILED))
    for state in (ServiceState.STOPPED, ServiceState.UNKNOWN) * 200:
        service(post, state)
    (message,) = post.journal.waiting()
    assert len(message.text()) < TEXT_LIMIT and "arrêté" in message.text().splitlines()[0]


def test_a_damaged_journal_is_told_once_not_at_each_start(tmp_path: Path) -> None:
    post = Post(tmp_path, Channel(SENT))
    stop_notice(post)
    (tmp_path / "alertes.jsonl").write_bytes(b"{}\n")
    for _ in range(3):
        post.start()
        post.wait(1)
    assert len(post.telegram.texts) == 1
    assert [one.nature for one in post.journal.incidents()] == [Nature.ALERT_MEMORY_LOST]


# --- l'envoi ----------------------------------------------------------------------------------------------------------


def test_a_message_the_channel_refuses_never_holds_the_next_one(tmp_path: Path) -> None:
    post = Post(tmp_path, Channel(REJECTED, SENT))
    stop_notice(post)
    service(post, ServiceState.STOPPED)
    post.wait(1)
    assert len(post.telegram.texts) == 2 and [one.nature for one in post.journal.waiting()] == [Nature.KILL_SWITCH]


def test_a_dead_channel_is_tried_once_per_turn_and_every_message_gets_its_turn(tmp_path: Path) -> None:
    post = Post(tmp_path, Channel(FAILED))
    stop_notice(post)
    service(post, ServiceState.STOPPED)
    post.wait(1)
    assert len(post.telegram.texts) == 1
    post.wait(1)
    assert len(set(post.telegram.texts)) == 2


def test_our_own_limit_is_not_a_refusal(tmp_path: Path) -> None:
    post = Post(tmp_path, Channel(OUR_LIMIT, SENT))
    stop_notice(post)
    post.wait(1)
    assert post.journal.waiting()[0].attempts == 0 and post.journal.remote_failing_since is None
    post.wait(30)
    assert post.journal.waiting() == ()


def test_email_leaves_after_two_minutes_when_telegram_asks_to_wait_longer(tmp_path: Path) -> None:
    asked = DeliveryOutcome(DeliveryStatus.FAILED, 0, FailureReason.HTTP_STATUS, retry_after_seconds=3600)
    email = Channel(SENT)
    post = Post(tmp_path, Channel(asked), email)
    stop_notice(post)
    post.wait(1)
    post.wait(119)
    assert email.texts == []
    post.wait(1)
    assert len(email.texts) == 1 and len(post.telegram.texts) == 1


def test_a_refused_email_is_spaced_too(tmp_path: Path) -> None:
    email = Channel(FAILED)
    post = Post(tmp_path, Channel(FAILED), email)
    stop_notice(post)
    for _ in range(600):  # dix minutes, un tour par seconde
        post.wait(1)
    assert 2 <= len(email.texts) <= 5
    assert post.journal.remote_failing_since == START + timedelta(seconds=1)  # le second échec ne la retarde pas


def test_a_failure_begins_with_telegram_even_when_the_mail_works(tmp_path: Path) -> None:
    email = Channel(SENT)
    post = Post(tmp_path, Channel(FAILED), email)
    stop_notice(post)
    since = START + timedelta(seconds=1)
    for seconds in (1, 30, 60):
        post.wait(seconds)
    assert len(email.texts) == 1 and post.journal.remote_failing_since == since
    service(post, ServiceState.STOPPED)
    for _ in range(300):
        post.wait(1)
    assert len(email.texts) == 2 and post.journal.remote_failing_since == since
    post.start()
    assert post.journal.remote_failing_since == since


def test_an_end_that_follows_an_email_is_mailed_too(tmp_path: Path) -> None:
    email = Channel(SENT)
    post = Post(tmp_path, Channel(FAILED), email)
    service(post, ServiceState.STOPPED)
    for seconds in (1, 30, 60):
        post.wait(seconds)
    service(post, ServiceState.OK)
    post.wait(1)
    assert len(email.texts) == 2 and "reparti" in email.texts[1]


def test_an_urgent_alert_passes_ahead_of_the_spacing(tmp_path: Path) -> None:
    email = Channel(SENT)
    post = Post(tmp_path, Channel(FAILED), email)
    post.journal.open(Notice(kind="a", text="Première.", urgent=True))
    for second in range(400):  # un tour par seconde
        if second == 60:
            post.journal.open(Notice(kind="c", text="Simple.", urgent=False))
            post.journal.open(Notice(kind="b", text="Urgente.", urgent=True))
        post.wait(1)
    assert email.texts == ["Première.", "Urgente.", "Simple."]
    first, ahead, later = email.at
    assert ahead - first < 120 <= later - ahead


@pytest.mark.parametrize("answers", [(SENT,), (SENT, FAILED) * 40], ids=["accepte", "refuse-une-fois-sur-deux"])
def test_urgent_emails_slow_down_after_ten_in_an_hour(tmp_path: Path, answers: tuple[DeliveryOutcome, ...]) -> None:
    """Sinon une panne qui va et vient ferait bloquer la boîte d'envoi, et plus rien ne partirait."""
    email = Channel(*answers)
    post = Post(tmp_path, Channel(FAILED), email)
    for minute in range(180):  # trois heures, une urgence neuve par minute
        post.journal.open(Notice(kind=f"essai:{minute}", text=f"Incident {minute:03d}.", urgent=True))
        post.wait(60)
    gaps = [later - sooner for sooner, later in pairwise(email.at)]
    assert gaps[:9] == [60.0] * 9 and min(gaps[9:]) >= 300


def test_an_urgent_alert_is_named_first_when_all_do_not_fit(tmp_path: Path) -> None:
    email = Channel(SENT)
    post = Post(tmp_path, Channel(FAILED), email)
    for number in range(13):  # un courriel en nomme douze
        post.journal.open(Notice(kind=f"essai:{number}", text=f"Incident {number:02d}.", urgent=False))
    post.journal.open(Notice(kind="u", text="Urgente.", urgent=True))
    for _ in range(3):
        post.wait(60)
    (text,) = email.texts
    assert text.startswith("Urgente.") and text.count("Incident") == 11


def test_a_quiet_hour_lets_urgent_alerts_pass_ahead_again(tmp_path: Path) -> None:
    email = Channel(SENT)
    post = Post(tmp_path, Channel(FAILED), email)
    for minute in range(20):
        if minute == 15:
            post.wait(3600)
        post.journal.open(Notice(kind=f"essai:{minute}", text=f"Incident {minute:02d}.", urgent=True))
        post.wait(60)
    gaps = [later - sooner for sooner, later in pairwise(email.at)]
    assert gaps[-2:] == [60.0, 60.0]


def test_a_dead_telegram_counts_for_every_waiting_alert(tmp_path: Path) -> None:
    """Un seul message est essayé par tour : les autres n'attendent pas leur propre refus pour partir par courriel."""
    email = Channel(SENT)
    post = Post(tmp_path, Channel(FAILED), email)
    for number in range(5):
        post.journal.open(Notice(kind=f"essai:{number}", text=f"Incident {number}.", urgent=True))
    for _ in range(3):
        post.wait(60)
    (text,) = email.texts
    assert [number for number in range(5) if f"Incident {number}." not in text] == []


def test_a_long_summary_stays_under_the_limit_and_loses_nobody() -> None:
    sends = Sends()
    for kind in kinds(15):
        sends.grouping.add(Notice(kind=kind, text=f"Phrase {kind}." + " x" * 400, urgent=False))
    for _ in range(12):
        message = sends.grouping.next()
        assert message is None or len(message.text) <= TEXT_LIMIT
        sends.turn(600)
    assert sorted(sends.named()) == kinds(15)


def test_ten_quiet_minutes_bring_back_the_single_messages() -> None:
    sends = Sends()
    for turn in range(3):
        for kind in kinds(3):
            sends.add(f"{turn}-{kind}")
        sends.turn()
        assert len(sends.sent) == 3 * (turn + 1)
        sends.ticks.now += 600


def test_the_values_of_the_owner_are_parameters(tmp_path: Path) -> None:
    ticks = Log(tmp_path).ticks
    grouping = Grouping(monotonic=ticks, alone=1, period=timedelta(minutes=5), named=2)
    for kind in kinds(4):
        grouping.add(Notice(kind=kind, text=kind, urgent=False))
    first = grouping.next()
    assert first is not None
    grouping.accepted(first)
    assert grouping.next() is None
    ticks.now = 300
    second = grouping.next()
    assert second is not None and second.kinds == ("k001", "k002")
    log = Log(tmp_path)
    log.lines = CriticalLines(
        log.path,
        account_ref=REF,
        monotonic=log.ticks,
        journal=AlertJournal(tmp_path / "autre.jsonl"),
        stop_asked=lambda: False,
        quiet_after=timedelta(minutes=2),
        cut_after=timedelta(seconds=10),
    )
    log.write("runtime.integrity_broken")
    log.raw(b'{"event": "coup')
    assert len(log.told()) == 1
    log.ticks.now = 10
    assert len(log.told()) == 1
    log.ticks.now = 120
    (text,) = log.told()
    assert "depuis 2 minutes" in text


# --- la lecture -------------------------------------------------------------------------------------------------------


_READ_BY_HAND: Final = {
    "stop_exits.py": {"stop_exits.missing", "stop_exits.unexplained", "stop_exits.foreign_missing", "stop_exits.wider"},
    "orders_watch.py": {"xm_reading.orders_unknown", "xm_reading.orders_unread"},
    "unproven_outcomes.py": {"unproven_outcomes.entries_held", "missing_numbers.entries_held"},
}
"""Un nom composé pendant l'exécution ne se lit pas dans le fichier : il s'écrit ici, à la main."""


def _first(call: ast.Call) -> tuple[str, ast.expr | None]:
    name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")
    return str(name), call.args[0] if call.args else None


def critical_names(tree: ast.Module) -> tuple[set[str], bool]:
    """Les noms qu'un fichier écrit en « critical », y compris par une constante ou une fonction qui les relaie. Vrai
    si l'un d'eux n'a pas pu se lire."""
    constants = {
        target.id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign | ast.AnnAssign)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name)
    }
    relays: set[str] = set()
    relayed: set[int] = set()
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef):
            continue
        parameters = {one.arg for one in (*function.args.args, *function.args.kwonlyargs)}
        for call in ast.walk(function):
            if isinstance(call, ast.Call):
                name, first = _first(call)
                if name == "critical" and isinstance(first, ast.Name) and first.id in parameters:
                    relays.add(function.name)
                    relayed.add(id(call))
    found: set[str] = set()
    unread = False
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or id(call) in relayed:
            continue
        name, first = _first(call)
        if name != "critical" and name not in relays:
            continue
        for one in (first.body, first.orelse) if isinstance(first, ast.IfExp) else (first,):
            if isinstance(one, ast.Constant):
                found |= {one.value} if isinstance(one.value, str) else set()
            elif isinstance(one, ast.Name) and one.id in constants:
                found.add(constants[one.id])
            else:
                unread = True
    return found, unread


def test_every_critical_line_of_the_programs_has_its_sentence() -> None:
    """Une ligne neuve sans phrase alerterait quand même, mais par une phrase générale, et sans son urgence."""
    named: set[str] = set()
    folder = Path(traderia.__file__).parent
    for package in ("control", "control_service", "mt5", "runtime", "storage", "notify"):
        for source in (folder / package).rglob("*.py"):
            found, unread = critical_names(ast.parse(source.read_text(encoding="utf-8")))
            assert not unread or source.name in _READ_BY_HAND, source.name
            named |= found | _READ_BY_HAND.get(source.name, set())
    assert len(named) > 30 and {one for one in named if not one.startswith("exit_alert.")} <= set(KNOWN)


def test_the_guard_reads_a_name_that_is_relayed_and_says_when_it_cannot() -> None:
    relayed = """
_LOST: Final = "piece.lost"
_LATE = "piece.late"

class Piece:
    def go(self, late: bool) -> None:
        self._tell(_LATE if late else None)
        self._tell("piece.direct", 3)
        _log.critical(_LOST)
        _log.warning("piece.quiet")

    def _tell(self, event: str | None, count: int = 0) -> None:
        _log.critical(event, count=count)
"""
    assert critical_names(ast.parse(relayed)) == ({"piece.lost", "piece.late", "piece.direct"}, False)
    built = 'def tell(fault):\n    event = f"piece.{fault}"\n    _log.critical(event)\n'
    assert critical_names(ast.parse(built)) == (set(), True)


def test_every_end_ends_a_known_fact_and_no_line_is_both() -> None:
    facts = {known.fact or event for event, known in KNOWN.items()}
    assert {fact for ended in ENDS.values() for fact in ended} <= facts and not set(ENDS) & set(KNOWN)


def test_the_incident_journal_names_no_position_and_no_symbol(log: Log) -> None:
    log.write("mandate_exits.foreign_position", position_tickets=[734512, 734513])
    log.write("xm_prices.lasting", symbol="EURNOK")
    assert len(log.told()) == 2
    log.write("mandate_exits.foreign_position", position_ticket=734514)
    assert len(log.told()) == 1
    kept = log.journal_path.read_text("utf-8")
    assert "cas)" in kept and not [one for one in ("734512", "734513", "734514", "EURNOK") if one in kept]


def test_a_missing_log_is_an_error_not_an_empty_log(log: Log) -> None:
    log.lines = CriticalLines(
        log.path.with_name("absent.log"),
        account_ref=REF,
        monotonic=log.ticks,
        journal=AlertJournal(log.journal_path),
        stop_asked=lambda: False,
    )
    with pytest.raises(FileNotFoundError):
        log.told()


def test_a_log_replaced_by_a_longer_one_is_read_from_its_beginning(log: Log) -> None:
    log.write("runtime.integrity_broken")
    log.told()
    line = json.dumps({"event": "kill_switch_copy_conflict", "level": "critical", "account_ref": REF}).encode()
    log.path.write_bytes((line + b"\n") * 10)
    assert len(log.told()) == 1 and len(log.lines.open()) == 2


def test_repeated_lines_already_read_do_not_reopen_a_quiet_incident_after_a_restart(log: Log) -> None:
    for _ in range(3):
        log.write("runtime.integrity_broken")
    log.told()
    log.ticks.now = 3600
    assert len(log.told()) == 1
    log.start()
    assert log.told() == [] and log.lines.open() == ()


def test_a_service_that_dies_while_it_is_stopping_is_told(tmp_path: Path) -> None:
    """Un arrêt demandé n'est pas un arrêt fini : la boucle ferme encore des positions."""
    log = ServiceLog(tmp_path)
    log.watching()
    body = {"event": "xm_loop.state", "account_ref": REF, "before": "OPEN", "after": "STOP_REQUESTED"}
    with log.path.open("ab") as handle:
        handle.write(json.dumps(body).encode() + b"\n")
    log.natures()
    log.ticks.now = 1_000
    assert log.natures() == {Nature.SERVICE_SILENT}


@pytest.mark.parametrize("field", ["book_read", "exits_decided"])
def test_a_watching_line_that_lacks_a_field_reassures_nobody(tmp_path: Path, field: str) -> None:
    log = ServiceLog(tmp_path)
    fields = {"overdue_count": 0, "book_read": True, "exits_decided": True}
    del fields[field]
    for _ in range(2):
        log.line("watching", **fields)
    assert log.natures() != set()


LINES, READS = 4_000, 20


def write_lines(path: str, worst: Synchronized[float], reads: Synchronized[int], written: Synchronized[int]) -> None:
    """Écrit jusqu'à ce que l'autre programme ait assez lu : sinon celui-ci peut finir avant la deuxième lecture."""
    line = json.dumps({"event": "xm_loop.pass", "level": "info", "account_ref": REF}).encode() + b"\n"
    until = time.monotonic() + 30
    with Path(path).open("ab", buffering=0) as opened:
        while (written.value < LINES or reads.value < READS) and time.monotonic() < until:
            # En avance sur le lecteur, il ralentit sans jamais s'arrêter. Sinon, là où une ligne coûte plus cher à lire
            # qu'à écrire, chaque lecture en trouve plus que la précédente, et leur nombre n'est jamais atteint.
            if written.value >= (reads.value + 1) * LINES // READS:
                time.sleep(0.001)
            begun = time.perf_counter()
            opened.write(line)
            worst.value = max(worst.value, time.perf_counter() - begun)
            written.value += 1


def test_reading_never_blocks_the_program_that_writes(log: Log) -> None:
    """Un vrai second processus écrit pendant que celui-ci lit sans arrêt. Une lecture ne compte que si une ligne s'est
    écrite pendant elle."""
    context = multiprocessing.get_context("spawn")
    worst, reads, written = context.Value("d", 0.0), context.Value("i", 0), context.Value("i", 0)
    writer = context.Process(target=write_lines, args=(str(log.path), worst, reads, written))
    writer.start()
    until = time.monotonic() + 60
    while writer.is_alive() and time.monotonic() < until:
        before = written.value
        assert log.told() == []
        reads.value += written.value > before
    writer.join(timeout=10)
    assert writer.exitcode == 0 and reads.value >= READS and written.value >= LINES
    assert log.told() == [] and log.path.read_bytes().count(b"\n") == written.value
    assert worst.value < 1.0


def test_a_grouping_refuses_empty_values() -> None:
    for alone, named, period in ((0, 1, 1), (1, 0, 1), (1, 1, 0)):
        with pytest.raises(ValueError, match="strictement positives"):
            Grouping(monotonic=lambda: 0.0, alone=alone, named=named, period=timedelta(seconds=period))
