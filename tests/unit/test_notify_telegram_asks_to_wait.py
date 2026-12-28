"""Telegram demande d'attendre : aucune alerte n'attend avec lui, le courriel part.

Le vrai canal Telegram, devant un serveur factice ; le reste du poste vient de ``test_notify_channel_check``. Aucun
réseau, aucun coffre : le jeton est fabriqué au hasard."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from tests.unit.test_notify_channel_check import HOUR, MINUTE, STEP, Desk, outage_mails
from tests.unit.test_notify_durable import stop_notice
from tests.unit.test_notify_telegram import fake_token
from traderia.core.ports import InMemorySecretStore
from traderia.notify.channel_texts import CHECK_TEXT
from traderia.notify.delivery import DeliveryOutcome, DeliveryStatus
from traderia.notify.grouping import Notice
from traderia.notify.telegram import BOT_TOKEN_SECRET, CHAT_IDS_SECRET, TelegramChannel

pytestmark = pytest.mark.unit

BARE = "ALERTE – Une position n'a plus de stop."


class Server:
    """Répond oui, ou « attendez » à chaque message. L'appel léger suit, ou non."""

    def __init__(self) -> None:
        self.asked: int | None = None
        self.light_too = False
        self.messages: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        message = request.url.path.endswith("/sendMessage")
        if message:
            self.messages.append(request.content.decode())
        if self.asked is not None and (message or self.light_too):
            return httpx.Response(429, json={"ok": False, "parameters": {"retry_after": self.asked}})
        return httpx.Response(200, json={"ok": True})


@pytest.fixture
def server() -> Server:
    return Server()


@pytest.fixture
def desk(tmp_path: Path, server: Server) -> Desk:
    built = Desk(tmp_path)
    store = InMemorySecretStore({BOT_TOKEN_SECRET: fake_token(), CHAT_IDS_SECRET: "111111"})
    client = httpx.Client(transport=httpx.MockTransport(server))
    built.phone.through = TelegramChannel(store, client, built.clock, monotonic=built.ticks)
    return built


def urgent(desk: Desk) -> None:
    desk.journal.open(Notice(kind="essai:stop", text=BARE, urgent=True))


def mailed(desk: Desk, text: str) -> bool:
    return any(text in one for one in desk.mail.taken)


def test_an_urgent_alert_born_during_the_wait_leaves_by_mail_at_once(desk: Desk, server: Server) -> None:
    desk.works()
    server.asked = 3600
    stop_notice(desk)
    desk.last(5 * MINUTE)
    asked = len(server.messages)
    urgent(desk)
    desk.wait(STEP)
    assert mailed(desk, BARE)
    assert len(server.messages) == asked  # l'attente demandée est respectée


def test_an_urgent_alert_does_not_wait_when_the_check_was_the_refused_one(desk: Desk, server: Server) -> None:
    """Aucun message n'avait encore été refusé : seul l'essai l'a été."""
    desk.works()
    server.asked, server.light_too = 3600, True
    desk.last(5 * MINUTE)
    assert desk.journal.remote_failing_since is not None
    assert all(CHECK_TEXT in one or "essai" in one.lower() for one in server.messages)
    urgent(desk)
    desk.wait(STEP)
    assert mailed(desk, BARE)


def test_an_alert_that_is_not_urgent_leaves_by_mail_within_minutes(desk: Desk, server: Server) -> None:
    desk.works()
    server.asked = 3600
    stop_notice(desk)
    desk.last(5 * MINUTE)
    desk.journal.open(Notice(kind="essai:note", text="Une note.", urgent=False))
    desk.last(6 * MINUTE)
    assert mailed(desk, "Une note.")


def test_the_closing_and_the_reopening_are_mailed_when_an_alert_was_asked_to_wait(desk: Desk, server: Server) -> None:
    """Le délai retient aussi l'essai : la panne se dit sans lui."""
    begun = desk.works()
    server.asked = 3600
    stop_notice(desk)
    desk.last(5 * MINUTE)
    (told,) = outage_mails(desk)
    assert "Telegram refuse les messages" in told and desk.closed == []
    desk.last(10 * MINUTE)
    assert desk.closed[0] - begun <= 11 * MINUTE
    server.asked = None
    desk.last(HOUR)
    assert desk.closed[-1] - begun <= HOUR + 3 * MINUTE  # à la fin du délai demandé
    assert len(outage_mails(desk)) == 2 and "accepte de nouveau" in outage_mails(desk)[1]


def test_after_a_restart_an_old_outage_keeps_its_age(desk: Desk, server: Server) -> None:
    desk.works()
    server.asked, server.light_too = 3600, True
    desk.last(10 * MINUTE)
    desk.start()
    urgent(desk)
    desk.last(2 * STEP)
    assert mailed(desk, BARE)


def test_our_own_limit_never_holds_an_urgent_alert_longer_than_two_minutes(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    desk.works()
    desk.phone.failure, desk.phone.down = DeliveryOutcome(DeliveryStatus.RATE_LIMITED, 0, None), True
    urgent(desk)
    desk.last(MINUTE)
    assert not mailed(desk, BARE)
    desk.last(2 * MINUTE)
    assert mailed(desk, BARE) and desk.journal.remote_failing_since is None and desk.closed == []
