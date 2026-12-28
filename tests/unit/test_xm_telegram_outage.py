"""Telegram en panne ferme les entrées du service XM, jamais ses sorties (ADR 0058, question 7).

Vrais : la boucle assemblée, le jugement des alertes, le petit fichier du poste, le journal du veilleur et ses envois.
**Fictifs : Telegram, le courriel, le courtier, la base et l'heure.** Le fil qui lit le fichier est remplacé par une
lecture au même instant. Résultat ``SIMULATED``, qui ne mesure rien.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime, timedelta
from itertools import pairwise
from pathlib import Path

import pytest

from tests.simulation_support import SESSION
from tests.unit.test_notify_channel_check import Line
from tests.unit.test_xm_assembly import SLOW, Sent, Service, SessionWorld, sent, world
from traderia.control_service.xm_alerts_watch import Reading
from traderia.core.contracts.enums import DataOrigin
from traderia.notify.alerts_state import AlertsState
from traderia.notify.channel_check import ChannelWatch
from traderia.notify.channel_texts import CHECK_TEXT
from traderia.notify.grouping import Notice
from traderia.notify.incidents import AlertJournal, Dispatcher
from traderia.runtime.xm_alerts import XmAlerts, _copied

pytestmark = pytest.mark.unit

__all__ = ["sent", "world"]  # les montages de l'assemblage

HOUR = 60  # passages d'une minute


class ReadNow(XmAlerts):
    """La lecture que le fil ferait, faite quand la boucle la demande."""

    asked = 0

    def doubts(self) -> tuple[str, ...]:
        self.asked += 1
        self._last = Reading(self._monotonic(), _copied(self._read(self._path)))
        return super().doubts()


class Watcher:
    """Le veilleur : un programme à part, avec son journal et son fichier."""

    def __init__(self, world: SessionWorld, folder: Path) -> None:
        self.world, self.folder = world, folder
        self.file = folder / "alertes-etat.json"
        self.phone, self.mail = Line(), Line()
        self.start()

    def monotonic(self) -> float:
        return self.world.clock.now().timestamp()

    def start(self) -> None:
        clock, monotonic = self.world.clock, self.monotonic
        self.journal = AlertJournal(self.folder / "alertes.jsonl", clock)
        self.watch = ChannelWatch(self.journal, telegram=self.phone, with_email=True, clock=clock, monotonic=monotonic)
        self.sender = Dispatcher(self.journal, telegram=self.phone, email=self.mail, clock=clock, monotonic=monotonic)
        self.state = AlertsState(
            self.file, self.journal, account_ref=SESSION, data_origin=DataOrigin.SIMULATED, clock=clock
        )

    def turn(self) -> None:
        self.watch.run_once()
        self.sender.run_once()
        self.state.write(log_read=True)


class Both:
    """Le service et le veilleur, une minute après l'autre."""

    def __init__(self, world: SessionWorld, folder: Path) -> None:
        self.world, self.watcher = world, Watcher(world, folder)
        self.restart_service()
        self.minute = 0
        self.asked: list[int] = []  # les minutes où une entrée pouvait partir

    def restart_service(self) -> None:
        self.alerts = ReadNow(
            self.watcher.file,
            account_ref=SESSION,
            data_origin=DataOrigin.SIMULATED,
            clock=self.world.clock,
            monotonic=self.watcher.monotonic,
        )
        self.service = Service(self.world, alerts=self.alerts)

    def minutes(self, count: int) -> None:
        for _ in range(count):
            self.watcher.turn()
            before = self.service.intents.asked
            self.service.passes(1, every=SLOW)
            self.minute += 1
            if self.service.intents.asked > before:
                self.asked.append(self.minute)

    def open_between(self, first: int, last: int) -> list[int]:
        return [one for one in self.asked if first < one <= last]


@pytest.fixture
def both(world: SessionWorld, tmp_path: Path) -> Both:
    folder = tmp_path / "veilleur"
    folder.mkdir()
    return Both(world, folder)


def incidents(both: Both, hours: Iterable[int]) -> None:
    """Une alerte neuve par heure : le courriel en porte, et chacune lui donne une occasion de rouvrir."""
    for hour in hours:
        both.watcher.journal.open(Notice(kind=f"essai:{hour}", text=f"Incident {hour}.", urgent=True))
        both.minutes(HOUR)


def test_thirty_quiet_hours_never_close_the_entries(both: Both) -> None:
    both.minutes(5)
    begun = both.minute
    both.minutes(30 * HOUR)
    assert len(both.open_between(begun, both.minute)) == 30 * HOUR


def test_forty_eight_hours_without_telegram_close_the_entries_until_it_is_back(both: Both, sent: Sent) -> None:
    both.minutes(HOUR)
    cut = both.minute
    both.watcher.phone.cut()
    incidents(both, range(48))
    assert both.open_between(cut + 14, both.minute) == [] and len(both.watcher.mail.taken) >= 40
    assert both.open_between(cut, cut + 14)  # elles ne se ferment pas au premier refus
    both.watcher.phone.back()
    back = both.minute
    both.minutes(10)
    assert both.open_between(back, both.minute)[0] - back <= 4
    assert sent.requests == []


def test_the_mail_alone_never_reopens_the_entries(both: Both) -> None:
    both.minutes(HOUR)
    both.watcher.phone.cut()
    both.watcher.mail.down = True
    both.minutes(2 * HOUR)
    both.watcher.mail.down = False
    back = both.minute
    incidents(both, range(3))
    assert both.watcher.mail.taken and both.open_between(back, both.minute) == []


def test_restarts_during_the_outage_never_reopen_the_entries(both: Both) -> None:
    both.minutes(HOUR)
    both.watcher.phone.cut()
    both.minutes(20)
    closed = both.minute
    for _ in range(4):
        both.watcher.start()
        both.minutes(9)
        both.restart_service()
        both.minutes(9)
    assert both.open_between(closed, both.minute) == []


def test_the_file_the_service_reads_stays_fresh_deep_into_an_outage(both: Both) -> None:
    """Un refus qui ne s'écrit plus au journal ne ralentit pas le fichier du service, même après un redémarrage."""
    both.minutes(HOUR)
    both.watcher.phone.cut()
    incidents(both, range(5))
    closed = both.minute
    stamps: list[datetime] = []
    for minute in range(2 * HOUR):
        if minute == HOUR:
            both.watcher.start()
            both.restart_service()
        both.minutes(1)
        stamps.append(datetime.fromisoformat(json.loads(both.watcher.file.read_bytes())["checked_at"]))
    assert {b - a for a, b in pairwise(stamps)} == {timedelta(minutes=1)}
    assert both.open_between(closed, both.minute) == []


@pytest.mark.parametrize("file_too", [True, False], ids=["disque-plein", "journal-seul"])
def test_a_disk_that_keeps_nothing_never_reopens_the_entries(
    both: Both, monkeypatch: pytest.MonkeyPatch, file_too: bool
) -> None:
    """Le début de la panne n'est écrit nulle part, et les deux programmes relancés l'ont oublié. Les entrées restent
    fermées, même quand le disque revient avant Telegram : seul un message accepté les rouvre."""
    both.minutes(HOUR)
    assert both.asked

    def full(*_: object, **__: object) -> None:
        raise OSError(28, "disque plein")

    with monkeypatch.context() as disk:
        disk.setattr(AlertJournal, "_append", full)
        if file_too:
            disk.setattr("traderia.notify.alerts_state.write_alerts_file", full)
        both.watcher.phone.cut()
        cut = both.minute
        for _ in range(3):
            both.minutes(9)
            both.watcher.start()
            both.restart_service()
        both.minutes(5)
    both.minutes(9)  # le disque marche de nouveau, Telegram pas encore
    assert both.open_between(cut + 9, both.minute) == []
    both.watcher.phone.back()
    back = both.minute
    both.minutes(20)
    assert both.open_between(back, both.minute)


def test_a_quiet_restart_costs_one_silent_message(both: Both) -> None:
    both.minutes(HOUR)
    already = len(both.watcher.phone.texts)
    both.watcher.start()
    both.minutes(HOUR)
    assert both.watcher.phone.texts[already:] == [CHECK_TEXT] and both.open_between(HOUR + 1, both.minute)


@pytest.mark.parametrize(("every", "most"), [(1, 0), (4, 15)], ids=["chaque-minute", "toutes-les-quatre-minutes"])
def test_a_watcher_that_restarts_in_a_loop_never_floods_the_phone(both: Both, every: int, most: int) -> None:
    """Pendant une heure de redémarrages : jamais plus d'un message par lancement, et aucune entrée avant lui."""
    both.minutes(HOUR)
    begun, already = both.minute, len(both.watcher.phone.texts)
    for _ in range(HOUR // every):
        launched, before = both.minute, len(both.watcher.phone.texts)
        both.watcher.start()
        both.minutes(min(every, 2))
        assert len(both.watcher.phone.texts) == before and both.open_between(launched, both.minute) == []
        both.minutes(every - min(every, 2))
    assert both.watcher.phone.texts[already:] == [CHECK_TEXT] * most
    assert bool(both.open_between(begun, both.minute)) == (most > 0)
    both.minutes(10)
    assert both.open_between(both.minute - 5, both.minute)


@pytest.mark.parametrize("cut", [False, True], ids=["telegram-marche", "telegram-en-panne"])
def test_a_due_close_leaves_at_the_same_pass_with_or_without_telegram(both: Both, sent: Sent, cut: bool) -> None:
    """Une position sans stop est à fermer à la seconde lecture qui la montre ainsi : une lecture fausse ne coûte rien.
    La fermeture part à ce passage même."""
    both.minutes(HOUR)
    if cut:
        both.watcher.phone.cut()
    both.minutes(HOUR)
    assert bool(both.open_between(both.minute - 30, both.minute)) is not cut
    ticket = both.world.opens(stop_loss=None)
    asked = both.alerts.asked
    both.minutes(1)
    assert sent.requests == []
    both.minutes(1)
    assert sent.closes() == {ticket: 1} and both.alerts.asked > asked
