"""Lignes critiques du service et fichier des alertes : essais rouges, JAMAIS LANCÉS (texte, 2026-12-25).

Destination : tests/unit/test_notify_critical_lines.py, fichier neuf. Aucun essai existant ne change. S'ajoute à
test_notify_durable.py (premier jet du 24/12), dont il reprend les canaux factices et le poste.
Modules à écrire : traderia.notify.critical_lines (lecture), traderia.notify.grouping (nombre de messages) et
traderia.notify.alerts_state (écriture du fichier).
Aucun réseau, aucun coffre, aucune base.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from tests.unit.test_notify_durable import FAILED, REF, SENT, START, Channel, Post, Ticks, stop_notice
from traderia.core.contracts.enums import DataOrigin
from traderia.notify.alerts_file import AlertsFile, AlertsUnread, read_alerts_file
from traderia.notify.alerts_state import AlertsState
from traderia.notify.critical_lines import (
    CUT_AFTER,
    KNOWN,
    QUIET_AFTER,
    UNREADABLE,
    URGENT,
    CriticalLines,
    Notice,
)
from traderia.notify.grouping import ALONE, NAMED, PERIOD, Grouping
from traderia.notify.incidents import AlertJournal, Event

pytestmark = pytest.mark.unit


class Log:
    def __init__(self, folder: Path) -> None:
        self.path = folder / f"{REF}-service.log"
        self.path.write_bytes(b"")
        self.ticks = Ticks()
        self.journal_path = folder / "alertes.jsonl"
        self.stop = False  # un arrêt d'urgence « tout fermer » est demandé
        self.start()

    def start(self) -> None:
        """Un chien de garde neuf : la mémoire est vide, le journal des incidents est relu."""
        self.lines = CriticalLines(
            self.path,
            account_ref=REF,
            monotonic=self.ticks,
            journal=AlertJournal(self.journal_path),
            stop_asked=lambda: self.stop,
        )

    def write(self, event: str, level: str = "critical", **fields: object) -> None:
        body = json.dumps({"event": event, "level": level, "account_ref": REF, **fields})
        with self.path.open("ab") as handle:
            handle.write(body.encode() + b"\n")

    def raw(self, data: bytes) -> None:
        with self.path.open("ab") as handle:
            handle.write(data)

    def told(self) -> list[str]:
        """Les messages nouveaux depuis la dernière lecture."""
        return [notice.text for notice in self.lines.read()]


@pytest.fixture
def log(tmp_path: Path) -> Log:
    return Log(tmp_path)


# --- B1 : aucune ligne critique ne reste muette -----------------------------------------------------------------------


def test_a_critical_line_nobody_listed_is_told_all_the_same(log: Log) -> None:
    log.write("a_piece_written_next_year.broken")
    assert len(log.told()) == 1


def test_a_line_that_is_not_critical_and_not_listed_is_silent(log: Log) -> None:
    for level in ("info", "warning", "error"):
        log.write("a_piece_written_next_year.note", level)
    assert log.told() == []


@pytest.mark.parametrize("event", sorted(KNOWN))
def test_every_listed_event_has_a_sentence_of_its_own(log: Log, event: str) -> None:
    log.write(event)
    (text,) = log.told()
    assert event not in text  # une phrase pour le propriétaire, pas un nom de code


def test_a_critical_line_without_an_account_is_told_and_one_of_another_account_is_not(log: Log) -> None:
    log.write("runtime.unexpected_error", account_ref=None)
    log.write("runtime.integrity_broken", account_ref="sim-s98")
    assert len(log.told()) == 1


# --- B2 : une ligne répétée ne noie pas les autres --------------------------------------------------------------------


def test_the_same_line_every_second_is_one_message(log: Log) -> None:
    for _ in range(300):
        log.write("runtime.exit_advice_alert", position_ticket=7)
        log.ticks.now += 1
    assert len(log.told()) == 1


def test_a_second_position_is_a_second_message(log: Log) -> None:
    log.write("runtime.exit_advice_alert", position_ticket=7)
    assert len(log.told()) == 1
    log.write("runtime.exit_advice_alert", position_ticket=8)
    (text,) = log.told()
    assert "2 cas" in text and "7" not in text and "8" not in text


def test_a_burst_of_one_kind_does_not_hide_another(log: Log) -> None:
    for _ in range(300):
        log.write("runtime.exit_advice_alert", position_ticket=7)
    log.write("xm_connection.account_refused")
    assert len(log.told()) == 2


# --- B3 : une fin ne s'invente pas ------------------------------------------------------------------------------------


def test_the_end_written_by_the_service_ends_the_incident(log: Log) -> None:
    log.write("base_outage.lasting")
    log.told()
    log.write("base_outage.ended", "warning")
    (text,) = log.told()
    assert "terminé" in text and log.lines.open() == ()


def test_without_an_end_silence_is_told_as_silence(log: Log) -> None:
    log.write("runtime.integrity_broken")
    log.told()
    log.ticks.now = QUIET_AFTER.total_seconds() - 1
    assert log.told() == []
    log.ticks.now += 1
    (text,) = log.told()
    assert "ne se répète plus" in text and "terminé" not in text and "réglé" not in text


def test_an_incident_that_comes_back_is_told_again(log: Log) -> None:
    log.write("runtime.integrity_broken")
    log.told()
    log.ticks.now = QUIET_AFTER.total_seconds()
    log.told()
    log.write("runtime.integrity_broken")
    assert len(log.told()) == 1


# --- B4 : rien de sensible --------------------------------------------------------------------------------------------


def test_no_field_of_the_line_reaches_the_message(log: Log) -> None:
    hidden = "valeur-987654321"
    log.write("a_piece_written_next_year.broken", position_ticket=987654321, detail=hidden, server=hidden, price=hidden)
    log.write("a piece; " + hidden)  # un nom qui n'a pas la forme d'un événement n'est pas recopié
    texts = log.told()
    assert len(texts) == 2 and all("987654321" not in text for text in texts)


# --- B5 : le fichier que lit le contrôle d'entrée ---------------------------------------------------------------------


class Watched(Post):
    """Le poste du premier jet, qui écrit aussi le fichier des alertes."""

    def start(self) -> None:
        super().start()
        self.file = self.folder / "alertes-etat.json"
        self.state = AlertsState(
            self.file, self.journal, account_ref=REF, data_origin=DataOrigin.SIMULATED, clock=self.clock
        )

    def turn(self, seconds: float, *, log_read: bool = True) -> AlertsFile:
        self.wait(seconds)
        self.state.write(log_read=log_read)
        return self.read()

    def read(self) -> AlertsFile:
        found = read_alerts_file(self.file)
        assert not isinstance(found, AlertsUnread)
        return found


def test_the_start_of_a_failure_survives_a_restart(tmp_path: Path) -> None:
    """Sinon, un chien de garde relancé toutes les neuf minutes ne fermerait jamais les entrées."""
    post = Watched(tmp_path, Channel(FAILED))
    stop_notice(post)
    since = post.turn(1).remote_failing_since
    assert since == START + timedelta(seconds=1)
    for _ in range(3):
        post.start()
        assert post.turn(540).remote_failing_since == since


def test_one_accepted_message_ends_the_failure(tmp_path: Path) -> None:
    post = Watched(tmp_path, Channel(FAILED, SENT))
    stop_notice(post)
    post.turn(1)
    found = post.turn(600)
    assert found.remote_failing_since is None and found.remote_accepted_at == post.clock.now()


def test_the_fallback_channel_never_hides_a_telegram_failure(tmp_path: Path) -> None:
    email = Channel(SENT)
    post = Watched(tmp_path, Channel(FAILED), email)
    stop_notice(post)
    for _ in range(3):
        found = post.turn(600)
    assert email.texts and found.remote_accepted_at is None
    assert found.remote_failing_since == START + timedelta(minutes=10)


def test_a_log_that_could_not_be_read_leaves_the_file_as_it_was(tmp_path: Path) -> None:
    post = Watched(tmp_path, Channel(SENT))
    before = post.turn(1)
    assert post.turn(60, log_read=False) == before


def test_an_unwritable_file_never_stops_the_alerts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    post = Watched(tmp_path, Channel(SENT))

    def refused(*_: object) -> None:
        raise OSError(13, "refusé")

    monkeypatch.setattr("traderia.notify.alerts_state.write_alerts_file", refused)
    stop_notice(post)
    post.wait(1)
    post.state.write(log_read=True)
    assert len(post.telegram.texts) == 1 and read_alerts_file(post.file) is AlertsUnread.MISSING


# --- B6 : une ligne illisible ou coupée alerte aussi ------------------------------------------------------------------

CUT = b'{"account_ref": "sim-s99", "event": "runtime.integ'


@pytest.mark.parametrize(
    "line",
    [
        CUT
        + b'{"account_ref": "sim-s99", "event": "xm_loop.state", "level": "info"}\n',  # coupée, puis service relancé
        b'{"account_ref": "sim-s99", "event": "xm_loop.state"}\n',  # sans niveau : on ne sait pas si elle est critique
        b'{"account_ref": "sim-s99", "event": "\xff", "level": "info"}\n',
        b'2026-12-28 09:00 "level": "critical" hors format\n',
    ],
    ids=["cut", "no-level", "not-utf8", "not-an-object"],
)
def test_a_line_that_cannot_be_read_is_told(log: Log, line: bytes) -> None:
    log.raw(line)
    assert len(log.told()) == 1


def test_a_hundred_unreadable_lines_are_one_message(log: Log) -> None:
    for _ in range(100):
        log.raw(CUT + b"\n")
    assert len(log.told()) == 1


def test_an_unfinished_last_line_waits_a_minute_then_is_told(log: Log) -> None:
    """Le service a pu mourir en l'écrivant : elle n'aura jamais de fin."""
    log.raw(CUT)
    assert log.told() == []
    log.ticks.now = CUT_AFTER.total_seconds() - 1
    assert log.told() == []
    log.ticks.now += 1
    assert len(log.told()) == 1


def test_an_unfinished_line_that_ends_in_time_is_read_as_any_other(log: Log) -> None:
    log.raw(CUT)
    log.told()
    log.raw(b'rity_broken", "level": "critical"}\n')
    assert len(log.told()) == 1 and len(log.lines.open()) == 1


def test_a_plain_sentence_is_not_an_unreadable_line(log: Log) -> None:
    log.raw("Session commencée.\n".encode())
    assert log.told() == []


# --- B7 : le nombre de messages est borné, aucun incident n'est perdu -------------------------------------------------


class Sends:
    """Ce qui part, tour par tour, avec un canal qui accepte ou refuse."""

    def __init__(self) -> None:
        self.ticks = Ticks()
        self.grouping = Grouping(monotonic=self.ticks)
        self.accepts = True
        self.sent: list[tuple[str, ...]] = []  # les natures que nomme chaque message accepté

    def add(self, kind: str, *, urgent: bool = False) -> None:
        self.grouping.add(Notice(kind=kind, text=f"Phrase {kind}.", urgent=urgent))

    def turn(self, seconds: float = 0) -> None:
        self.ticks.now += seconds
        while (message := self.grouping.next()) is not None:
            assert all(f"Phrase {kind}." in message.text for kind in message.kinds)
            if not self.accepts:
                return
            self.grouping.accepted(message)
            self.sent.append(message.kinds)

    def named(self) -> list[str]:
        return [kind for kinds in self.sent for kind in kinds]


def kinds(count: int) -> list[str]:
    return [f"k{n:03}" for n in range(count)]


def test_sixty_kinds_at_once_are_a_few_messages_and_none_is_lost() -> None:
    sends = Sends()
    for kind in kinds(60):
        sends.add(kind)
    sends.turn()
    assert len(sends.sent) == ALONE
    sends.turn(PERIOD.total_seconds())
    assert len(sends.sent[-1]) == NAMED
    for _ in range(10):
        sends.turn(PERIOD.total_seconds())
    assert sorted(sends.named()) == kinds(60)  # chacun dit, une seule fois


def test_no_period_carries_more_than_the_ceiling() -> None:
    sends = Sends()
    for minute in range(240):
        sends.add(f"k{minute:03}")
        before = len(sends.sent)
        sends.turn(60)
        assert len(sends.sent) - before <= 1
    assert ALONE < len(sends.sent) <= ALONE + 240 * 60 / PERIOD.total_seconds()
    assert len(set(sends.named())) == len(sends.named()) >= 240 - NAMED  # le reste attend le résumé suivant


def test_an_urgent_incident_never_waits_for_a_summary() -> None:
    sends = Sends()
    for kind in kinds(60):
        sends.add(kind)
    sends.turn()
    sends.add("mauvais-compte", urgent=True)
    sends.turn(1)
    assert sends.sent[-1] == ("mauvais-compte",)


def test_a_refused_summary_keeps_every_incident_it_named() -> None:
    sends = Sends()
    for kind in kinds(ALONE + 5):
        sends.add(kind)
    sends.turn()
    sends.accepts = False
    sends.turn(PERIOD.total_seconds())
    sends.accepts = True
    sends.turn(PERIOD.total_seconds())
    assert sorted(sends.named()) == kinds(ALONE + 5)


NO_PROTECTION = {
    "xm_connection.unproven",
    "xm_pulse.failing",
    "xm_pulse.loop_frozen",
    "xm_pulse.broken",
    "xm_exits.not_decided",
}
"""Rien ne ferme plus, ou le gardien va compter un silence : elles ne peuvent pas attendre un résumé."""


def test_the_urgent_list_is_closed_and_known() -> None:
    assert set(KNOWN) >= URGENT and {"xm_connection.account_refused", "account_reads.account_changed"} <= URGENT
    assert NO_PROTECTION <= URGENT
    assert len(URGENT) == 27  # une urgence de plus se montre au propriétaire


def test_a_late_close_has_its_own_reader_and_is_not_told_twice(log: Log) -> None:
    """``exit_alert.*`` relève de ``ExitAlertReader``, qui suit chaque fermeture jusqu'à sa preuve."""
    log.write("exit_alert.overdue", position_ticket=7)
    assert log.told() == []


# --- B8 : un état qui dure, et un seul fait dit une seule fois --------------------------------------------------------


def test_one_fact_told_by_three_lines_is_one_message(log: Log) -> None:
    for event in ("account_reads.account_changed", "xm_connection.account_refused", "xm_loop.halted"):
        log.write(event)
    assert len(log.told()) == 1


def test_a_service_halted_for_another_reason_is_told(log: Log) -> None:
    log.write("xm_loop.halted")
    assert len(log.told()) == 1


def test_a_reminder_keeps_the_incident_open_whatever_its_level(log: Log) -> None:
    log.write("xm_loop.entries_locked")
    assert len(log.told()) == 1
    for _ in range(36):  # trois heures
        log.ticks.now += 300
        log.write("xm_loop.entries_locked", "warning")
        assert log.told() == []
    assert len(log.lines.open()) == 1


def test_a_duration_that_grows_is_not_one_more_case(log: Log) -> None:
    log.write("xm_pulse.loop_frozen", still_seconds=120)
    assert len(log.told()) == 1
    log.write("xm_pulse.loop_frozen", still_seconds=420)
    assert log.told() == []


def test_a_wrong_account_never_goes_quiet_by_itself(log: Log) -> None:
    """Le service est arrêté : son silence ne dit rien."""
    log.write("xm_connection.account_refused")
    log.told()
    log.ticks.now = 5 * QUIET_AFTER.total_seconds()
    assert log.told() == [] and len(log.lines.open()) == 1


def test_a_restarted_service_puts_its_incidents_to_be_checked_and_ends_none(log: Log) -> None:
    for event in ("runtime.integrity_broken", "xm_connection.account_refused"):
        log.write(event)
    log.told()
    log.write("xm_service.started", "info")
    (text,) = log.told()
    assert "à revérifier" in text and "terminé" not in text and len(log.lines.open()) == 2
    log.ticks.now = QUIET_AFTER.total_seconds()
    assert all("ne se répète plus" in one for one in log.told()) and log.lines.open() == ()


# --- B10 : les lignes du service XM -----------------------------------------------------------------------------------

XM_LINES = (
    ("xm_connection.unproven", "xm_connection.proven_again"),
    ("xm_prices.lasting", "xm_prices.back"),
    ("xm_pulse.loop_frozen", "xm_pulse.loop_back"),
    ("xm_pulse.broken", "xm_pulse.whole_again"),
    ("xm_pulse.failing", "xm_pulse.signs_back"),
    ("xm_snapshots.late", "xm_snapshots.written_again"),
    ("xm_alerts.still_closed", "xm_alerts.proven"),
    ("unproven_outcomes.entries_held", "unproven_outcomes.over"),
    ("missing_numbers.entries_held", "missing_numbers.over"),
    ("xm_exits.not_decided", "xm_exits.decided_again"),
    ("xm_reading.orders_unknown", "xm_reading.orders_read_again"),
    ("xm_reading.orders_unread", "xm_reading.orders_read_again"),
    ("outcome_report.not_written", "outcome_report.written_at_last"),
)


@pytest.mark.parametrize(("event", "end"), XM_LINES)
def test_each_line_of_the_xm_service_is_known_and_ended_by_its_own_end(log: Log, event: str, end: str) -> None:
    assert event in KNOWN
    log.write(event)
    log.told()
    log.write(end, "info")
    (text,) = log.told()
    assert "terminé" in text and log.lines.open() == ()


@pytest.mark.parametrize("end", [end for _, end in XM_LINES])
def test_an_end_without_an_incident_says_nothing(log: Log, end: str) -> None:
    """Le service en écrit au démarrage : ``xm_alerts.proven``, par exemple."""
    log.write(end, "info")
    assert log.told() == []


def test_a_dead_reader_has_no_end_and_goes_quiet_at_most(log: Log) -> None:
    log.write("xm_alerts.reader_dead")
    log.told()
    log.write("xm_alerts.proven", "info")
    assert log.told() == [] and len(log.lines.open()) == 1


def test_a_price_back_for_one_symbol_does_not_end_the_other(log: Log) -> None:
    for symbol in ("EURUSD", "GOLD"):
        log.write("xm_prices.lasting", symbol=symbol)
    log.told()
    log.write("xm_prices.back", "warning", symbol="EURUSD")
    assert log.told() == [] and len(log.lines.open()) == 1
    log.write("xm_prices.back", "warning", symbol="GOLD")
    (text,) = log.told()
    assert "terminé" in text and log.lines.open() == ()


def test_a_price_back_after_a_restart_of_the_watchdog_still_needs_every_symbol(log: Log) -> None:
    for symbol in ("EURUSD", "GOLD"):
        log.write("xm_prices.lasting", symbol=symbol)
    log.told()
    log.start()
    log.write("xm_prices.back", "warning", symbol="EURUSD")
    assert log.told() == [] and len(log.lines.open()) == 1


def test_an_account_picture_late_during_a_cut_is_the_same_fact(log: Log) -> None:
    log.write("xm_connection.unproven")
    log.told()
    log.write("xm_snapshots.late")
    assert log.told() == []
    log.write("xm_connection.proven_again", "warning")
    assert len(log.told()) == 1
    log.write("xm_snapshots.late")  # la liaison est revenue, et elle dure encore : c'est un autre fait
    assert len(log.told()) == 1


# --- B11 : les entrées d'un compte retenues par une issue inconnue ----------------------------------------------------


def test_entries_held_is_one_message_whatever_the_number_of_commands(log: Log) -> None:
    log.write("unproven_outcomes.entries_held", held_seconds=60, commands=1, kinds={"CLOSE": 1})
    assert len(log.told()) == 1
    log.write("unproven_outcomes.entries_held", held_seconds=360, commands=3, kinds={"CLOSE": 2, "ENTRY": 1})
    assert log.told() == [] and "unproven_outcomes.entries_held" not in URGENT


def test_a_command_nothing_can_settle_is_the_same_fact_and_has_the_same_end(log: Log) -> None:
    """``xm_settling.not_reconcilable`` ne se dit qu'une fois ; la ligne qui dure la relaie une minute après."""
    log.write("xm_settling.not_reconcilable")
    assert len(log.told()) == 1
    log.write("unproven_outcomes.entries_held")
    assert log.told() == [] and len(log.lines.open()) == 1
    log.write("unproven_outcomes.over", "info")
    (text,) = log.told()
    assert "terminé" in text and log.lines.open() == ()


def test_entries_still_held_after_a_restart_of_the_service_are_told_once_more(log: Log) -> None:
    log.write("unproven_outcomes.entries_held")
    log.told()
    log.write("xm_service.started", "info")
    log.told()
    log.write("unproven_outcomes.entries_held")
    (text,) = log.told()
    assert "toujours là" in text and len(log.lines.open()) == 1


def test_a_number_never_found_is_an_incident_of_its_own(log: Log) -> None:
    """``not_found`` ne se dit qu'une fois ; la ligne qui dure la relaie. La fin d'une cause ne finit pas l'autre."""
    log.write("missing_numbers.not_found")
    assert len(log.told()) == 1
    log.write("missing_numbers.entries_held")
    assert log.told() == [] and "missing_numbers.entries_held" not in URGENT
    log.write("unproven_outcomes.entries_held")
    assert len(log.told()) == 1 and len(log.lines.open()) == 2
    log.write("unproven_outcomes.over", "info")
    assert len(log.told()) == 1 and len(log.lines.open()) == 1
    log.write("missing_numbers.over", "info")
    (text,) = log.told()
    assert "terminé" in text and log.lines.open() == ()


# --- B9 : le chien de garde redémarre : ni doublon, ni perte ----------------------------------------------------------


def test_a_restarted_watchdog_does_not_tell_the_same_lines_twice(log: Log) -> None:
    log.write("runtime.integrity_broken")
    log.told()
    log.start()
    assert log.told() == [] and len(log.lines.open()) == 1


def test_lines_written_while_the_watchdog_was_down_are_told(log: Log) -> None:
    log.write("runtime.integrity_broken")
    log.told()
    log.write("kill_switch_copy_conflict")
    log.start()
    assert len(log.told()) == 1


def test_a_first_start_reads_the_log_from_its_beginning(log: Log) -> None:
    log.write("runtime.integrity_broken")
    log.start()
    assert len(log.told()) == 1


def test_a_restarted_watchdog_still_knows_which_positions_it_counted(log: Log) -> None:
    log.write("runtime.exit_advice_alert", position_ticket=7)
    log.told()
    log.start()
    log.write("runtime.exit_advice_alert", position_ticket=7)
    assert log.told() == []
    log.write("runtime.exit_advice_alert", position_ticket=8)
    (text,) = log.told()
    assert "2 cas" in text and "position_ticket" not in log.journal_path.read_text("utf-8")


def test_a_restart_never_shortens_the_hour_of_silence(log: Log) -> None:
    log.write("runtime.integrity_broken")
    log.told()
    log.ticks.now = QUIET_AFTER.total_seconds() - 1
    log.start()
    assert log.told() == []
    log.ticks.now += QUIET_AFTER.total_seconds() - 1
    assert log.told() == []
    log.ticks.now += 1
    assert len(log.told()) == 1


def test_a_new_service_log_is_read_from_its_beginning(log: Log) -> None:
    log.write("runtime.integrity_broken")
    log.told()
    log.path.write_bytes(b"")
    log.write("kill_switch_copy_conflict")
    log.start()
    assert len(log.told()) == 1 and len(log.lines.open()) == 2


# --- B10 : ce que garde le journal, pour l'écran ----------------------------------------------------------------------


def last_events(post: Post) -> dict[str, Event]:
    """Relu du disque, comme le ferait un programme neuf."""
    return {item.kind: item.last_event for item in AlertJournal(post.folder / "alertes.jsonl").incidents()}


def test_a_summary_marks_its_incidents_only_once_accepted(tmp_path: Path) -> None:
    post = Post(tmp_path, Channel(*[SENT] * ALONE, FAILED, SENT))
    names = kinds(ALONE + 5)
    for kind in names:
        post.journal.open(Notice(kind=kind, text=f"Phrase {kind}.", urgent=False))
    post.wait(1)
    assert set(last_events(post).values()) == {Event.SENT, Event.OPENED}
    post.wait(PERIOD.total_seconds())
    assert [last_events(post)[kind] for kind in names[ALONE:]] == [Event.FAILED] * 5
    post.wait(PERIOD.total_seconds())
    assert [last_events(post)[kind] for kind in names[ALONE:]] == [Event.GROUPED] * 5


def test_silence_and_end_are_two_events_and_the_end_wins(log: Log) -> None:
    log.write("base_outage.lasting")
    log.told()
    log.ticks.now = QUIET_AFTER.total_seconds()
    log.told()
    journal = AlertJournal(log.journal_path)
    assert [item.state for item in journal.incidents()] == [Event.QUIET]
    log.write("base_outage.ended", "warning")
    log.told()
    assert [item.state for item in AlertJournal(log.journal_path).incidents()] == [Event.CLOSED]


@pytest.mark.parametrize(
    ("event", "line"),
    [("runtime.integrity_broken", "runtime.integrity_broken"), ("a_piece_written_next_year.broken", None)],
)
def test_the_journal_names_a_known_line_and_never_copies_an_unknown_one(log: Log, event: str, line: str | None) -> None:
    log.write(event)
    log.told()
    (item,) = AlertJournal(log.journal_path).incidents()
    assert item.line == line and item.cases == 1 and "next_year" not in log.journal_path.read_text("utf-8")


def test_an_unreadable_line_has_its_own_name_in_the_journal(log: Log) -> None:
    log.raw(CUT + b"\n")
    log.told()
    (item,) = AlertJournal(log.journal_path).incidents()
    assert item.line == UNREADABLE and UNREADABLE not in KNOWN


# --- B11 : après un redémarrage, le problème revient ------------------------------------------------------------------


def states(log: Log) -> list[Event]:
    """L'état de chaque incident, relu du disque : son dernier ``OPENED``, ``QUIET``, ``TO_CHECK`` ou ``CLOSED``."""
    return [item.state for item in AlertJournal(log.journal_path).incidents()]


def test_a_line_that_comes_back_after_a_restart_reopens_the_same_incident(log: Log) -> None:
    log.write("runtime.integrity_broken")
    log.told()
    log.write("xm_service.started", "info")
    log.told()
    assert states(log) == [Event.TO_CHECK]
    log.write("runtime.integrity_broken")
    (text,) = log.told()
    assert "toujours là" in text and states(log) == [Event.OPENED]  # le même incident, pas un second
    log.write("runtime.integrity_broken")
    assert log.told() == []  # dit une fois, pas à chaque ligne


def test_a_start_ends_the_refused_one_but_never_says_the_mandate_is_right(log: Log) -> None:
    """La ligne de démarrage vient avant toute lecture du mandat : « terminé » serait faux."""
    log.write("xm_service.start_refused")
    log.write("xm_service.mandate_before_clock")
    log.told()
    log.write("xm_service.started", "info")
    over, again = log.told()
    assert "terminé" in over and "refuse de démarrer" in over and "mandat" not in over
    assert "à revérifier" in again and "mandat" in again
    log.write("xm_service.mandate_before_clock")
    (text,) = log.told()
    assert "toujours là" in text and states(log) == [Event.CLOSED, Event.OPENED]


def test_only_the_incident_whose_line_came_back_is_reopened(log: Log) -> None:
    for event in ("runtime.integrity_broken", "kill_switch_copy_conflict"):
        log.write(event)
    log.write("xm_service.started", "info")
    log.told()
    log.write("kill_switch_copy_conflict")
    log.told()
    assert states(log) == [Event.TO_CHECK, Event.OPENED]


def test_after_an_hour_of_silence_the_same_line_is_a_new_incident(log: Log) -> None:
    log.write("runtime.integrity_broken")
    log.told()
    log.ticks.now = QUIET_AFTER.total_seconds()
    log.told()
    log.write("runtime.integrity_broken")
    log.told()
    assert states(log) == [Event.QUIET, Event.OPENED]
