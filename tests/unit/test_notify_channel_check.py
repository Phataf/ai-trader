"""Telegram en panne se voit même quand il n'y a rien à dire ; le courriel dit la panne et sa fin.

Canaux factices, journal dans un dossier temporaire. Aucun réseau, aucun coffre, aucune base."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from tests.unit.test_notify_durable import FAILED, REF, SENT, Channel, Post, stop_notice
from traderia.control.alerts_gate import FAILING_LIMIT, AlertsFacts, AlertsMemory, AlertsReason, alerts_step
from traderia.core.contracts.enums import DataOrigin
from traderia.notify.channel_check import CALL_EVERY, EMAIL_EVERY, EXTRA_EVERY, TELEGRAM_EVERY, ChannelWatch
from traderia.notify.channel_texts import (
    CHECK_TEXT,
    EMAIL_BACK,
    EMAIL_DOWN,
    ENTRIES_CLOSE_AFTER,
    KEPT_AGAIN,
    NOT_KEPT,
)
from traderia.notify.delivery import DeliveryOutcome, DeliveryStatus, FailureReason
from traderia.notify.grouping import Notice
from traderia.notify.incidents import AlertJournal, ChannelName, Event
from traderia.notify.telegram import TelegramChannel

pytestmark = pytest.mark.unit

MINUTE, HOUR = 60.0, 3600.0
STEP = 30.0  # un tour de l'envoi
BAD = "Refusée pour sa forme."
LATE = DeliveryOutcome(DeliveryStatus.FAILED, 0, FailureReason.TIMEOUT)


class Line(Channel):
    """Un canal que l'on coupe et que l'on rétablit : les messages, l'appel léger, ou les deux."""

    def __init__(self, failure: DeliveryOutcome = FAILED) -> None:
        super().__init__()
        self.failure = failure
        self.down = self.deaf = False
        self.refused = ""  # le texte toujours refusé
        self.busy = False  # notre propre limite retient les essais
        self.through: TelegramChannel | None = None  # le vrai canal, devant un serveur factice
        self.calls: list[float] = []
        self.taken: list[str] = []

    def send(self, text: str, *, at: float, key: str) -> DeliveryOutcome:
        super().send(text, at=at, key=key)
        if self.through is not None:
            return self.through.send(text, at=at, key=key)
        if self.busy and text == CHECK_TEXT:
            return DeliveryOutcome(DeliveryStatus.RATE_LIMITED, 0, None)
        if self.down or (self.refused and self.refused in text):
            return self.failure
        self.taken.append(text)
        return SENT

    def call(self, *, at: float) -> DeliveryOutcome:
        self.calls.append(at)
        if self.through is not None:
            return self.through.call(at=at)
        return FAILED if self.deaf else SENT

    def cut(self) -> None:
        self.down = self.deaf = True

    def back(self) -> None:
        self.down = self.deaf = False


class Desk(Post):
    """Le veilleur et le contrôle d'entrée, au même rythme. ``closed`` : les instants, en secondes, sans entrée."""

    def __init__(self, folder: Path, *, with_mail: bool = True, failure: DeliveryOutcome = FAILED) -> None:
        self.phone, self.mail = Line(failure), Line()
        self.with_mail = with_mail
        self.closed: list[float] = []
        self.reasons: set[AlertsReason] = set()
        super().__init__(folder, self.phone, self.mail if with_mail else None)
        self.gate = AlertsMemory()

    def start(self) -> None:
        super().start()
        self.watch = ChannelWatch(
            self.journal, telegram=self.phone, with_email=self.with_mail, clock=self.clock, monotonic=self.ticks
        )

    def wait(self, seconds: float) -> None:
        self.clock.advance(seconds)
        self.ticks.now += seconds
        self.watch.run_once()
        self.dispatcher.run_once()
        step = alerts_step(
            AlertsFacts(
                account_ref=REF,
                data_origin=DataOrigin.SIMULATED,
                checked_at=self.clock.now(),
                remote_accepted_at=self.journal.accepted_at(ChannelName.TELEGRAM),
                remote_failing_since=self.journal.remote_failing_since,
            ),
            self.gate,
            account_ref=REF,
            data_origin=DataOrigin.SIMULATED,
            now=self.clock.now(),
            monotonic=self.ticks.now,
        )
        self.gate = step.memory
        if step.reasons:
            self.closed.append(self.ticks.now)
            self.reasons.update(step.reasons)

    def last(self, seconds: float) -> None:
        for _ in range(round(seconds / STEP)):
            self.wait(STEP)

    def works(self, seconds: float = HOUR) -> float:
        """Tout marche, puis l'instant où l'essai commence."""
        self.last(seconds)
        assert self.closed == []
        return self.ticks.now


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


# --- quand tout marche ------------------------------------------------------------------------------------------------


def test_the_accepted_rhythm() -> None:
    assert timedelta(hours=4) == TELEGRAM_EVERY and timedelta(days=1) == EMAIL_EVERY
    assert timedelta(minutes=2) == CALL_EVERY and timedelta(minutes=10) == EXTRA_EVERY
    assert ENTRIES_CLOSE_AFTER == FAILING_LIMIT  # le courriel annonce la limite que le contrôle applique


def test_both_channels_are_tried_at_the_first_start(desk: Desk) -> None:
    desk.wait(STEP)
    assert desk.phone.texts == desk.mail.texts == [CHECK_TEXT] and desk.closed == []


def test_a_quiet_day_never_closes_the_entries_and_says_very_little(desk: Desk) -> None:
    desk.works(24 * HOUR)
    assert (len(desk.phone.texts), len(desk.mail.texts)) == (6, 1) and 700 <= len(desk.phone.calls) <= 720
    assert desk.journal.waiting() == ()


def test_an_accepted_message_delays_the_next_check(desk: Desk) -> None:
    desk.works(3 * HOUR)
    stop_notice(desk)
    desk.last(3.9 * HOUR)
    assert len(desk.phone.texts) == 2
    desk.last(0.2 * HOUR)
    assert desk.phone.texts.count(CHECK_TEXT) == 2


# --- la panne ---------------------------------------------------------------------------------------------------------


def test_a_dead_telegram_closes_the_entries_within_thirteen_minutes(desk: Desk) -> None:
    begun = desk.works()
    desk.phone.cut()
    desk.last(HOUR)
    assert 10 * MINUTE <= desk.closed[0] - begun <= 13 * MINUTE
    assert desk.reasons == {AlertsReason.REMOTE_FAILING}


def test_forty_eight_hours_of_mail_never_reopen_the_entries(desk: Desk) -> None:
    begun = desk.works()
    desk.phone.cut()
    for hour in range(48):
        desk.journal.open(Notice(kind=f"essai:{hour}", text=f"Incident {hour}.", urgent=True))
        desk.last(HOUR)
    first = desk.closed[0]
    assert first - begun <= 13 * MINUTE and len(desk.mail.texts) >= 40
    assert desk.closed == [first + STEP * n for n in range(len(desk.closed))] and desk.closed[-1] == desk.ticks.now


def written(desk: Desk) -> list[dict[str, Any]]:
    """Chaque ligne du journal, telle qu'elle est sur le poste."""
    return [json.loads(line)["body"] for line in (desk.folder / "alertes.jsonl").read_bytes().splitlines()]


def on_telegram(desk: Desk, event: Event) -> list[dict[str, Any]]:
    told = [{**one["delivery"], "at": datetime.fromisoformat(one["at"])} for one in written(desk) if "delivery" in one]
    return [one for one in told if one["channel"] == ChannelName.TELEGRAM and one["event"] == event]


def test_every_refusal_is_written_or_counted_until_telegram_is_back(desk: Desk) -> None:
    desk.works()
    desk.phone.cut()
    already = len(desk.phone.texts)
    desk.journal.open(Notice(kind="essai", text="Incident.", urgent=True))
    desk.last(7 * HOUR)
    refused = len(desk.phone.texts) - already
    before = len(on_telegram(desk, Event.SENT))
    desk.phone.back()
    desk.last(10 * MINUTE)
    lines, back = on_telegram(desk, Event.FAILED), on_telegram(desk, Event.SENT)[before:]
    assert back[0]["unwritten"] > 0 and all(one["unwritten"] == 0 for one in back[1:])
    assert len(lines) + sum(one["unwritten"] for one in [*lines, *back]) == refused > 200


def test_an_outage_leaves_a_line_every_hour_even_with_nothing_to_say(desk: Desk) -> None:
    """Sinon une longue panne ressemblerait à un programme arrêté."""
    desk.works()
    desk.phone.cut()
    desk.last(9 * HOUR)
    at = [one["at"] for one in on_telegram(desk, Event.FAILED)]
    assert 9 <= len(at) <= 10
    assert all(timedelta(hours=1) <= b - a <= timedelta(minutes=63) for a, b in pairwise(at))


def test_a_new_cause_is_written_at_once_and_only_once_an_hour(desk: Desk) -> None:
    desk.works()
    desk.phone.cut()
    desk.last(10 * MINUTE)
    for turn in range(12):  # une connexion qui échoue tantôt d'une façon, tantôt de l'autre
        desk.phone.failure = LATE if turn % 2 == 0 else FAILED
        desk.last(3 * MINUTE)
    assert [one["reason"] for one in on_telegram(desk, Event.FAILED)] == ["TRANSPORT", "TIMEOUT"]


def test_a_long_outage_does_not_fill_the_journal(desk: Desk) -> None:
    """Le journal se relit en entier à chaque ajout : un refus de plus, qui n'apprend rien, ne s'écrit pas."""
    desk.works()
    desk.phone.cut()
    for hour in range(12):
        desk.journal.open(Notice(kind=f"essai:{hour}", text=f"Incident {hour}.", urgent=True))
        desk.last(HOUR)
    refused = len(desk.phone.texts)
    desk.last(6 * HOUR)
    assert len(desk.phone.texts) - refused >= 150  # tous les essais partent quand même
    assert len(written(desk)) <= 12 * 10 + 18  # et une ligne par heure


def test_a_refusal_not_written_changes_nothing_after_a_restart(desk: Desk) -> None:
    desk.works()
    desk.phone.cut()
    desk.journal.open(Notice(kind="essai", text="Incident.", urgent=True))
    desk.last(5 * HOUR)
    since, waiting = desk.journal.remote_failing_since, [one.message_id for one in desk.journal.waiting()]
    desk.start()
    assert since is not None and desk.journal.remote_failing_since == since
    assert [one.message_id for one in desk.journal.waiting()] == waiting != []
    assert all(one.attempts >= 5 for one in desk.journal.waiting())  # l'attente reste à dix minutes
    closed = len(desk.closed)
    desk.last(HOUR)
    assert len(desk.closed) - closed == HOUR / STEP  # fermées à chaque tour, redémarrage compris
    already = len(desk.phone.taken)
    desk.phone.back()
    desk.last(HOUR)
    assert desk.journal.waiting() == () and any("Incident." in text for text in desk.phone.taken[already:])


def test_a_refusal_is_written_when_the_last_line_was_not(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Disque plein, puis libre : le refus suivant prouve que le journal s'écrit de nouveau."""
    desk.works()
    desk.phone.cut()
    incident = desk.journal.open(Notice(kind="essai", text="Incident.", urgent=True))
    desk.last(150 * MINUTE)  # la dernière ligne a une demi-heure : elle seule ne ferait rien écrire

    def full(*_: object, **__: object) -> None:
        raise OSError(28, "disque plein")

    monkeypatch.setattr(desk.journal, "_append", full)
    desk.journal.change([incident], Event.QUIET, None)
    assert not desk.journal.kept
    monkeypatch.undo()
    desk.last(3 * MINUTE)
    assert desk.journal.kept


def test_a_telegram_that_only_refuses_messages_closes_after_four_hours(desk: Desk) -> None:
    """L'appel léger passe : il ne prouve pas qu'un message passerait."""
    desk.wait(STEP)
    begun = desk.ticks.now
    desk.phone.down = True
    desk.last(5 * HOUR)
    assert 4 * HOUR + 10 * MINUTE <= desk.closed[0] - begun <= 4 * HOUR + 11 * MINUTE


def test_a_refused_call_alone_never_closes_the_entries(desk: Desk) -> None:
    desk.works()
    already = len(desk.phone.texts)
    desk.phone.deaf = True
    desk.last(30 * HOUR)
    assert desk.closed == [] and desk.journal.remote_failing_since is None
    assert 100 <= len(desk.phone.texts) - already <= 181  # un par dix minutes au plus


def test_an_accepted_call_never_reopens_the_entries(desk: Desk) -> None:
    desk.works()
    desk.phone.cut()
    desk.last(HOUR)
    desk.phone.deaf = False
    first = len(desk.closed)
    desk.last(HOUR)
    assert len(desk.closed) - first == HOUR / STEP


def test_the_limit_is_ten_minutes_exactly(desk: Desk) -> None:
    desk.works()
    desk.phone.cut()
    stop_notice(desk)
    desk.wait(1)
    desk.wait(599)
    assert desk.closed == []
    desk.wait(1)
    assert desk.closed == [desk.ticks.now]


def test_telegram_back_reopens_within_two_minutes_and_frees_what_waited(desk: Desk) -> None:
    desk.works()
    desk.phone.cut()
    stop_notice(desk)
    desk.last(2 * HOUR)
    desk.phone.back()
    back = desk.ticks.now
    desk.last(HOUR)
    assert desk.closed[-1] - back <= 2 * MINUTE
    assert "arrêt" in "".join(desk.phone.taken).lower()
    late = [at for at, text in zip(desk.phone.at, desk.phone.texts, strict=True) if at > back and text != CHECK_TEXT]
    assert late[0] - back <= 3 * MINUTE  # sans finir ses dix minutes d'attente


REFUSALS = [
    DeliveryOutcome(DeliveryStatus.FAILED, 0, reason)
    for reason in (
        FailureReason.TIMEOUT,
        FailureReason.HTTP_STATUS,
        FailureReason.REJECTED,
        FailureReason.MALFORMED_RESPONSE,
        FailureReason.TRANSPORT,
    )
] + [
    DeliveryOutcome(DeliveryStatus.FAILED, 1, FailureReason.REJECTED),  # un salon servi, l'autre non
    DeliveryOutcome(DeliveryStatus.FAILED, 0, FailureReason.HTTP_STATUS, 3600),  # « attendez une heure »
]


@pytest.mark.parametrize("failure", REFUSALS, ids=lambda one: f"{one.reason.value}-{one.delivered_chats}")
def test_every_unconfirmed_message_counts_as_a_refusal(tmp_path: Path, failure: DeliveryOutcome) -> None:
    desk = Desk(tmp_path, failure=failure)
    begun = desk.works()
    desk.phone.cut()
    desk.last(HOUR)
    assert desk.closed[0] - begun <= 13 * MINUTE


@pytest.mark.parametrize("status", [DeliveryStatus.RATE_LIMITED, DeliveryStatus.DUPLICATE])
def test_what_telegram_never_received_is_neither_a_refusal_nor_a_proof(tmp_path: Path, status: DeliveryStatus) -> None:
    desk = Desk(tmp_path)
    desk.works()
    accepted = desk.journal.accepted_at(ChannelName.TELEGRAM)
    desk.phone.failure = DeliveryOutcome(status, 0, None)
    desk.phone.cut()  # l'appel léger échoue : un essai part aussi, comme l'alerte
    stop_notice(desk)
    desk.last(10 * MINUTE)
    assert CHECK_TEXT in desk.phone.texts[1:]
    assert desk.journal.remote_failing_since is None and desk.journal.accepted_at(ChannelName.TELEGRAM) == accepted


def test_a_message_refused_for_ever_closes_nothing_and_is_not_an_outage(desk: Desk) -> None:
    desk.works()
    desk.phone.refused = BAD
    already = len(desk.phone.texts)
    desk.journal.open(Notice(kind="essai", text=BAD, urgent=True))
    desk.last(24 * HOUR)
    assert desk.closed == []
    assert all("Telegram" not in text for text in desk.mail.texts) and BAD in desk.mail.texts
    assert desk.phone.texts[already:].count(CHECK_TEXT) <= 160  # un par nouvel essai, toutes les dix minutes


def test_an_outage_is_told_only_once_a_check_was_refused_too(desk: Desk) -> None:
    """Un message toujours refusé, pendant que notre propre limite retient l'essai : rien ne prouve une panne."""
    desk.works()
    desk.phone.refused, desk.phone.busy = BAD, True
    desk.journal.open(Notice(kind="essai", text=BAD, urgent=True))
    desk.last(5 * MINUTE)
    assert desk.journal.remote_failing_since is not None and BAD in desk.mail.texts
    assert all("Telegram" not in text for text in desk.mail.texts)
    desk.last(6 * MINUTE)
    assert desk.closed and "n'ouvre plus de position" in outage_mails(desk)[0]  # fermées : toujours dit


# --- le courriel ------------------------------------------------------------------------------------------------------


def told_at(moment: datetime) -> str:
    return f"{moment:%Y-%m-%d %H:%M} UTC"


def begins(desk: Desk) -> datetime:
    since = desk.journal.remote_failing_since
    assert since is not None
    return since


def outage_mails(desk: Desk) -> list[str]:
    return [text for text in desk.mail.taken if "Telegram" in text]


def test_the_mail_says_the_outage_then_its_end_once_each(desk: Desk) -> None:
    desk.works()
    desk.phone.cut()
    desk.last(24 * HOUR)
    (begun,), since = outage_mails(desk), begins(desk)
    assert begun.startswith(f"ALERTE – Trader IA – Telegram refuse les messages depuis {told_at(since)}.")
    closing = told_at(since + ENTRIES_CLOSE_AFTER)
    assert f"Si cela dure, le programme n'ouvre plus de position à partir de {closing}." in begun
    desk.phone.back()
    desk.last(HOUR)
    _, ended = outage_mails(desk)
    assert "accepte de nouveau les messages depuis 2026-12-29 10:0" in ended and "n'empêche plus les entrées" in ended
    assert f"Il les refusait depuis {told_at(since)}." in ended and desk.journal.waiting() == ()


@pytest.mark.parametrize(("minutes", "told"), [(1, 0), (6, 2)])
def test_a_short_outage_is_told_only_after_two_minutes(desk: Desk, minutes: int, told: int) -> None:
    desk.works()
    desk.phone.cut()
    stop_notice(desk)
    desk.last(minutes * MINUTE)
    desk.phone.back()
    desk.last(HOUR)
    mails = [text for text in outage_mails(desk) if "messages depuis" in text]
    assert len(mails) == told and desk.closed == []
    assert not mails or "Cette panne n'a pas arrêté les entrées." in mails[-1]


def test_a_mail_that_waited_says_what_is_true_when_it_leaves(desk: Desk) -> None:
    desk.works()
    desk.phone.cut()
    desk.mail.down = True
    desk.last(3 * HOUR)
    desk.mail.down = False
    desk.last(HOUR)
    (told,) = outage_mails(desk)
    closing = told_at(begins(desk) + ENTRIES_CLOSE_AFTER)
    assert f"Depuis {closing}, et tant que cela dure, le programme n'ouvre plus de position." in told
    assert "Si cela dure" not in told and desk.closed[-1] == desk.ticks.now  # le courriel seul ne rouvre rien


def test_when_both_were_down_one_mail_tells_the_whole_outage(desk: Desk) -> None:
    desk.works()
    desk.phone.cut()
    desk.mail.down = True
    desk.last(2 * HOUR)
    desk.phone.back()
    desk.last(HOUR)
    desk.mail.down = False
    desk.last(HOUR)
    (told,) = outage_mails(desk)
    assert "ALERTE" not in told and "accepte de nouveau" in told and "Il les refusait depuis" in told


def test_a_new_outage_before_the_next_turn_closes_the_old_one(desk: Desk) -> None:
    desk.works()
    desk.phone.cut()
    desk.last(HOUR)
    desk.journal.sent((), ChannelName.TELEGRAM, desk.clock.now())
    desk.journal.failed((), ChannelName.TELEGRAM, desk.clock.now() + timedelta(seconds=1))
    desk.last(HOUR)
    assert ["ALERTE" in text for text in outage_mails(desk)] == [True, False, True]


def test_no_nothing_to_do_mail_leaves_during_an_outage(desk: Desk) -> None:
    desk.works()
    desk.phone.cut()
    already = len(desk.mail.texts)
    desk.last(60 * HOUR)
    assert all("Rien à faire" not in text for text in desk.mail.texts[already:])


def test_a_mail_check_that_was_waiting_stays_silent_during_an_outage(desk: Desk) -> None:
    desk.mail.down = True
    desk.last(5 * MINUTE)
    desk.phone.cut()
    desk.last(5 * MINUTE)
    desk.mail.down = False
    desk.last(HOUR)
    assert outage_mails(desk) and all(CHECK_TEXT not in text for text in desk.mail.taken)
    desk.phone.back()
    desk.last(HOUR)
    assert CHECK_TEXT in desk.mail.taken[-1]


def test_a_dead_mail_is_told_once_by_telegram_then_its_return(desk: Desk) -> None:
    desk.mail.down = True
    desk.last(2 * HOUR)
    assert desk.phone.texts.count(EMAIL_DOWN) == 1 and EMAIL_BACK not in desk.phone.texts
    desk.mail.down = False
    desk.last(HOUR)
    assert desk.phone.texts.count(EMAIL_BACK) == 1 and desk.closed == []
    assert all(EMAIL_DOWN not in text for text in desk.mail.texts)


def test_without_any_mail_the_entries_close_the_same_way(tmp_path: Path) -> None:
    desk = Desk(tmp_path, with_mail=False)
    begun = desk.works()
    desk.phone.cut()
    desk.last(HOUR)
    assert desk.closed[0] - begun <= 13 * MINUTE and desk.journal.waiting() == ()


# --- redémarrage ------------------------------------------------------------------------------------------------------


def test_a_restart_every_nine_minutes_never_makes_the_outage_younger(desk: Desk) -> None:
    begun = desk.works()
    desk.phone.cut()
    for _ in range(6):
        desk.last(9 * MINUTE)
        desk.start()
    assert desk.closed[0] - begun <= 13 * MINUTE and len(outage_mails(desk)) == 1


def test_a_restart_costs_one_check_then_the_four_hours_start_again(desk: Desk) -> None:
    desk.works(2 * HOUR)
    desk.start()
    desk.last(3.9 * HOUR)
    assert len(desk.phone.texts) == 2
    desk.last(0.2 * HOUR)
    assert len(desk.phone.texts) == 3


# --- le disque refuse d'écrire ----------------------------------------------------------------------------------------


def fill(monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*_: object, **__: object) -> None:
        raise OSError(28, "disque plein")

    monkeypatch.setattr(AlertJournal, "_append", full)


def told(texts: list[str], text: str) -> int:
    return sum(text in one for one in texts)


def test_a_first_start_that_cannot_write_waits_like_a_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Rien ne distingue un premier lancement d'une boucle quand le disque ne garde rien."""
    fill(monkeypatch)
    desk = Desk(tmp_path)
    for _ in range(60):
        desk.last(MINUTE)
        desk.start()
    assert desk.phone.texts == desk.mail.texts == []


def test_the_daily_mail_check_never_floods_when_the_disk_refuses(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Le courriel accepté hier n'est écrit nulle part : chaque redémarrage croit devoir l'essayer."""
    desk.works()
    fill(monkeypatch)
    desk.last(25 * HOUR)
    already = len(desk.mail.texts)
    for _ in range(60):
        desk.start()
        desk.last(MINUTE)
    assert len(desk.mail.texts) == already


def test_a_disk_that_refuses_is_told_once_then_its_end(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.works()
    with monkeypatch.context() as disk:
        fill(disk)
        desk.last(6 * HOUR)
        assert told(desk.phone.taken, NOT_KEPT) == 1 and told(desk.phone.taken, KEPT_AGAIN) == 0
    desk.last(5 * MINUTE)
    assert told(desk.phone.taken, NOT_KEPT) == told(desk.phone.taken, KEPT_AGAIN) == 1
    assert desk.journal.kept and desk.closed == [] and told(desk.mail.taken, NOT_KEPT) == 0


def test_the_mail_tells_the_disk_when_telegram_never_answered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fill(monkeypatch)
    desk = Desk(tmp_path)
    desk.phone.cut()
    desk.last(10 * MINUTE)
    assert told(desk.mail.taken, NOT_KEPT) == 1 and told(desk.mail.taken, "Telegram refuse les messages") == 1
    assert told(desk.mail.taken, CHECK_TEXT) == 0


def test_a_disk_busy_for_a_minute_says_nothing(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.works()
    with monkeypatch.context() as disk:
        fill(disk)
        assert not desk.journal.retry()
        desk.last(MINUTE)
    desk.last(HOUR)
    assert desk.journal.kept and told(desk.phone.taken, NOT_KEPT) == told(desk.phone.taken, KEPT_AGAIN) == 0


# --- l'horloge --------------------------------------------------------------------------------------------------------


def _back(desk: Desk) -> None:
    desk.clock.advance(-HOUR / 2)


def _ahead(desk: Desk) -> None:
    desk.clock.advance(HOUR / 2)


@pytest.mark.parametrize("moved", [_back, _ahead])
def test_a_moved_clock_never_delays_the_closing(desk: Desk, moved: Callable[[Desk], None]) -> None:
    begun = desk.works()
    desk.phone.cut()
    desk.last(5 * MINUTE)
    moved(desk)
    desk.last(HOUR)
    assert desk.closed[0] - begun <= 13 * MINUTE and desk.closed[-1] == desk.ticks.now


def test_the_same_check_keeps_its_key_until_it_is_accepted(desk: Desk) -> None:
    """Sinon, un salon déjà servi recevrait l'essai toutes les deux minutes pendant qu'un autre refuse."""
    desk.works()
    already = len(desk.phone.keys)
    desk.phone.cut()
    desk.last(HOUR)
    assert len(desk.phone.keys) - already > 20 and len(set(desk.phone.keys[already:])) == 1
