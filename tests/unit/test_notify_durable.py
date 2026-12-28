"""Voie d'alerte durable : jamais perdue, jamais abandonnée, secours par courriel, lecture de ``exit_alert.*``.

Aucun réseau, aucun coffre, aucune base : canaux factices et dossiers temporaires."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin, ServiceState
from traderia.core.ports import FixedClock
from traderia.notify.delivery import DeliveryOutcome, DeliveryStatus, FailureReason
from traderia.notify.exit_alert_reader import ExitAlertReader
from traderia.notify.incidents import (
    AlertJournal,
    AlreadyWatchedError,
    Dispatcher,
    DurableNotifier,
    Nature,
    retry_delay_seconds,
)
from traderia.notify.messages import state_changed, trading_stopped

pytestmark = pytest.mark.unit

START = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
REF = "sim-s99"
SENT = DeliveryOutcome(DeliveryStatus.SENT, 1, None)
FAILED = DeliveryOutcome(DeliveryStatus.FAILED, 0, FailureReason.TRANSPORT)


class Ticks:
    """Horloge monotone de test, indépendante de l'heure du poste."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Channel:
    def __init__(self, *outcomes: DeliveryOutcome) -> None:
        self._outcomes = list(outcomes) or [SENT]
        self.texts: list[str] = []
        self.at: list[float] = []
        self.keys: list[str] = []

    def send(self, text: str, *, at: float, key: str) -> DeliveryOutcome:
        self.texts.append(text)
        self.at.append(at)
        self.keys.append(key)
        return self._outcomes[min(len(self.texts), len(self._outcomes)) - 1]


class Post:
    """Un poste : le journal survit à l'arrêt du programme, la mémoire non."""

    def __init__(self, folder: Path, telegram: Channel, email: Channel | None = None) -> None:
        self.folder, self.telegram, self.email = folder, telegram, email
        self.clock, self.ticks = FixedClock(START), Ticks()
        self.start()

    def start(self) -> None:
        self.journal = AlertJournal(self.folder / "alertes.jsonl")
        self.notifier = DurableNotifier(self.journal, self.clock)
        self.dispatcher = Dispatcher(
            self.journal, telegram=self.telegram, email=self.email, clock=self.clock, monotonic=self.ticks
        )

    def wait(self, seconds: float) -> None:
        self.clock.advance(seconds)
        self.ticks.now += seconds
        self.dispatcher.run_once()


def stop_notice(post: Post) -> DeliveryOutcome:
    return post.notifier.send(trading_stopped(KillSwitchOrigin.OWNER_CLI, post.clock.now()))


def service(post: Post, state: ServiceState) -> None:
    post.notifier.send(state_changed("tia_control", state, post.clock.now()))


# --- A1 : jamais abandonnée, essais espacés ---------------------------------------------------------------------------


def test_the_delay_grows_then_stays_at_ten_minutes() -> None:
    assert [retry_delay_seconds(n) for n in range(1, 8)] == [30, 60, 120, 300, 600, 600, 600]


def test_two_hundred_failures_never_drop_an_alert(tmp_path: Path) -> None:
    post = Post(tmp_path, Channel(FAILED))
    stop_notice(post)
    for _ in range(200):
        post.wait(600)
    waiting = post.journal.waiting()
    assert [item.nature for item in waiting] == [Nature.KILL_SWITCH]
    assert waiting[0].attempts == len(post.telegram.texts) == 200


def test_taking_charge_never_claims_a_delivery(tmp_path: Path) -> None:
    post = Post(tmp_path, Channel(FAILED))
    assert stop_notice(post).status is DeliveryStatus.ACCEPTED
    assert post.telegram.texts == []


# --- A2, A3 : redémarrage ---------------------------------------------------------------------------------------------


def test_an_alert_written_but_not_sent_leaves_after_a_restart(tmp_path: Path) -> None:
    post = Post(tmp_path, Channel(SENT))
    stop_notice(post)
    post.start()  # programme coupé avant tout envoi
    post.wait(1)
    assert len(post.telegram.texts) == 1 and post.journal.waiting() == ()


def test_the_number_of_attempts_survives_a_restart(tmp_path: Path) -> None:
    post = Post(tmp_path, Channel(FAILED))
    stop_notice(post)
    for _ in range(4):
        post.wait(600)
    post.start()
    assert post.journal.waiting()[0].attempts == 4


def test_a_cut_between_the_send_and_its_record_sends_again_at_most_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    post = Post(tmp_path, Channel(SENT))
    stop_notice(post)

    def cut(*_: object, **__: object) -> None:
        raise SystemExit

    monkeypatch.setattr(post.journal, "sent", cut)
    with pytest.raises(SystemExit):
        post.wait(1)
    monkeypatch.undo()
    post.start()
    post.wait(1)
    post.wait(1)
    assert len(post.telegram.texts) == 2


# --- A4, A5 : deux arrêts, et un arrêt fini avant d'être dit ----------------------------------------------------------


def test_a_second_stop_within_fifteen_minutes_is_told(tmp_path: Path) -> None:
    post = Post(tmp_path, Channel(SENT))
    for state in (ServiceState.STOPPED, ServiceState.OK, ServiceState.STOPPED):
        service(post, state)
        post.wait(300)
    assert len(post.telegram.texts) == 3
    assert "arrêté" in post.telegram.texts[0] and "arrêté" in post.telegram.texts[2]


def test_a_stop_already_over_is_still_told(tmp_path: Path) -> None:
    post = Post(tmp_path, Channel(FAILED, FAILED, SENT))
    service(post, ServiceState.STOPPED)
    post.wait(1)
    service(post, ServiceState.OK)
    post.wait(600)
    post.wait(600)
    told = post.telegram.texts[-1]
    assert "09:00" in told and "arrêté" in told and "reparti" in told
    assert post.journal.waiting() == ()


# --- A6, A7 : le journal lui-même est en panne ------------------------------------------------------------------------


def test_a_full_disk_never_holds_an_alert_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    post = Post(tmp_path, Channel(SENT))

    def full(*_: object, **__: object) -> None:
        raise OSError(28, "disque plein")

    monkeypatch.setattr(post.journal, "_append", full)
    stop_notice(post)
    post.wait(1)
    assert len(post.telegram.texts) == 1
    assert post.journal.kept is False  # l'écran le dit


def test_a_damaged_journal_is_kept_aside_and_told(tmp_path: Path) -> None:
    post = Post(tmp_path, Channel(SENT))
    stop_notice(post)
    path = tmp_path / "alertes.jsonl"
    path.write_bytes(path.read_bytes().replace(b"KILL_SWITCH", b"KILL_SWITCX"))
    damaged = path.read_bytes()
    post.start()
    assert path.read_bytes() == damaged  # jamais réécrit, jamais effacé
    assert Nature.ALERT_MEMORY_LOST in {item.nature for item in post.journal.waiting()}


# --- A8, A9 : secours et attente demandée -----------------------------------------------------------------------------


def test_email_takes_over_after_three_refusals_and_telegram_goes_on(tmp_path: Path) -> None:
    email = Channel(SENT)
    post = Post(tmp_path, Channel(FAILED), email)
    stop_notice(post)
    for seconds in (1, 30, 60):  # les vrais délais : trois refus en moins de deux minutes
        assert email.texts == []
        post.wait(seconds)
    assert len(email.texts) == 1
    post.wait(600)
    assert len(post.telegram.texts) == 4 and len(email.texts) == 1


def test_a_requested_wait_is_respected(tmp_path: Path) -> None:
    asked = DeliveryOutcome(DeliveryStatus.FAILED, 0, FailureReason.HTTP_STATUS, retry_after_seconds=300)
    post = Post(tmp_path, Channel(asked, SENT))
    stop_notice(post)
    post.wait(1)
    post.wait(299)
    assert len(post.telegram.texts) == 1
    post.wait(1)
    assert len(post.telegram.texts) == 2


def test_a_retry_keeps_its_key_and_another_alert_has_its_own(tmp_path: Path) -> None:
    email = Channel(FAILED, SENT)
    post = Post(tmp_path, Channel(FAILED), email)
    stop_notice(post)
    for _ in range(4):
        post.wait(600)
    stop_notice(post)
    for _ in range(3):
        post.wait(600)
    first, again, other = email.keys
    assert first == again != other


# --- A10, A15 ---------------------------------------------------------------------------------------------------------


def test_a_second_watchdog_is_refused(tmp_path: Path) -> None:
    with AlertJournal(tmp_path / "alertes.jsonl").held(), pytest.raises(AlreadyWatchedError):
        AlertJournal(tmp_path / "alertes.jsonl").held().__enter__()


def test_a_clock_set_back_one_hour_does_not_delay_a_retry(tmp_path: Path) -> None:
    post = Post(tmp_path, Channel(FAILED, SENT))
    stop_notice(post)
    post.wait(1)
    post.clock.advance(-3600)
    post.wait(30)
    assert len(post.telegram.texts) == 2


# --- A11 : lecture du journal du service ------------------------------------------------------------------------------


class ServiceLog:
    def __init__(self, folder: Path) -> None:
        self.path = folder / f"{REF}-service.log"
        self.path.write_bytes(b"")
        self.ticks = Ticks()
        self.reader = ExitAlertReader(self.path, account_ref=REF, monotonic=self.ticks)

    def line(self, event: str, **fields: object) -> None:
        body = json.dumps({"event": f"exit_alert.{event}", "account_ref": REF, **fields})
        with self.path.open("ab") as handle:
            handle.write(body.encode() + b"\n")

    def watching(self, *, overdue: int = 0, book: bool = True, decided: bool = True) -> None:
        self.line("watching", overdue_count=overdue, book_read=book, exits_decided=decided)

    def natures(self) -> set[Nature]:
        self.reader.read()
        return {item.nature for item in self.reader.open()}


def overdue(log: ServiceLog, event: str = "overdue") -> None:
    log.line(event, position_ticket=7, due_since="2026-12-28T09:00:00+00:00", waited_seconds=60, cause="BASE_SLOW")


def test_a_waiting_close_ends_only_on_its_proof(tmp_path: Path) -> None:
    log = ServiceLog(tmp_path)
    log.watching()
    assert log.natures() == set()
    overdue(log)
    assert log.natures() == {Nature.EXIT_WAITING}
    overdue(log, "sent")
    assert log.natures() == {Nature.EXIT_WAITING}  # partie n'est pas exécutée
    overdue(log, "cleared")
    assert log.natures() == set()


def test_nothing_decided_is_told_at_once_and_an_unread_book_at_the_second_line(tmp_path: Path) -> None:
    log = ServiceLog(tmp_path)
    log.watching(decided=False)
    assert log.natures() == {Nature.EXITS_NOT_DECIDED}
    log.watching(book=False)
    assert log.natures() == {Nature.EXITS_NOT_DECIDED}  # rien n'est fermé sur un carnet illisible
    log.watching(book=False)
    assert log.natures() == {Nature.EXITS_NOT_DECIDED, Nature.BOOK_UNREAD}
    log.watching()
    assert log.natures() == set()


def test_three_silent_minutes_are_an_alert_unless_the_stop_was_written(tmp_path: Path) -> None:
    log = ServiceLog(tmp_path)
    log.watching()
    log.natures()
    log.ticks.now = 179
    assert log.natures() == set()
    log.ticks.now = 180
    assert log.natures() == {Nature.SERVICE_SILENT}


def test_a_half_written_line_waits_and_a_plain_message_is_ignored(tmp_path: Path) -> None:
    log = ServiceLog(tmp_path)
    whole = json.dumps({"event": "exit_alert.watching", "account_ref": REF, "overdue_count": 0, "book_read": True,
                        "exits_decided": False}).encode()  # fmt: skip
    with log.path.open("ab") as handle:
        handle.write("Session commencée.\n".encode() + whole[:40])
    assert log.natures() == set()
    with log.path.open("ab") as handle:
        handle.write(whole[40:] + b"\n")
    assert log.natures() == {Nature.EXITS_NOT_DECIDED}


# --- A14 : rien de sensible -------------------------------------------------------------------------------------------


def test_no_message_names_a_position(tmp_path: Path) -> None:
    log = ServiceLog(tmp_path)
    log.line("overdue", position_ticket=987654321, due_since="2026-12-28T09:00:00+00:00", waited_seconds=61,
             cause="BASE_DOWN")  # fmt: skip
    log.reader.read()
    texts = [item.text() for item in log.reader.open()]
    assert texts and all("987654321" not in text for text in texts)
    assert all("61" not in text or "au moins" in text for text in texts)


def test_the_level_enum_is_still_the_one_the_watchdog_reads() -> None:
    assert {level.value for level in KillSwitchLevel} == {"NONE", "PAUSE_ENTRIES", "CLOSE_ALL_AND_LOCK"}


# À écrire avec leurs lots : tableau complet du § 5 en paramètres, lecture sans gêne sous Windows (un vrai processus
# écrit pendant que l'autre lit), copie en base sans doublon après une coupure (PostgreSQL, CI), courriel factice.
