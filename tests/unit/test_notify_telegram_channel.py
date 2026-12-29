"""Telegram pour la voie d'alerte durable : les messages, l'essai sans son et l'appel léger.

Aucun appel réel : le client ``httpx`` reçoit un ``MockTransport``. Le jeton est fabriqué au hasard."""

from __future__ import annotations

import email
import logging
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from tests.fake_smtp_support import Authority, FakeSmtp, redirect
from tests.unit.test_notify_mail import SENT as MAILED
from tests.unit.test_notify_mail import channel
from tests.unit.test_notify_mail import send as mail
from tests.unit.test_notify_telegram import START, Recorder, fake_token
from traderia.core.ports import FixedClock, InMemorySecretStore
from traderia.notify.channel_texts import CHECK_TEXT
from traderia.notify.delivery import DeliveryStatus, FailureReason
from traderia.notify.telegram import (
    BOT_TOKEN_SECRET,
    CHAT_IDS_SECRET,
    MAX_ASKED_SECONDS,
    TelegramChannel,
)
from traderia.notify.throttle import RateLimiter

pytestmark = pytest.mark.unit

ALERT = "ALERTE – essai"
Answer = Callable[[httpx.Request], httpx.Response]


def build(answer: Answer | None = None, *, limiter: RateLimiter | None = None) -> tuple[TelegramChannel, Recorder, str]:
    recorder, token = Recorder(answer), fake_token()
    store = InMemorySecretStore({BOT_TOKEN_SECRET: token, CHAT_IDS_SECRET: "111111,-100222222"})
    client = httpx.Client(transport=httpx.MockTransport(recorder))
    made = TelegramChannel(store, client, FixedClock(START), monotonic=lambda: 0.0, limiter=limiter)
    return made, recorder, token


def methods(recorder: Recorder) -> list[str]:
    return [one.url.path.rsplit("/", 1)[1] for one in recorder.requests]


def refused(status: int, body: object) -> Answer:
    return lambda _request: httpx.Response(status, json=body)


def test_an_alert_rings_and_the_regular_check_does_not() -> None:
    line, recorder, _ = build()
    assert line.send(ALERT, at=0.0, key="a").status is DeliveryStatus.SENT
    assert line.send(CHECK_TEXT, at=0.0, key="b").status is DeliveryStatus.SENT
    assert methods(recorder) == ["sendMessage"] * 4
    assert [one.get("disable_notification", False) for one in recorder.bodies()] == [False, False, True, True]


def test_the_light_call_writes_nothing_and_asks_every_chat() -> None:
    line, recorder, _ = build()
    outcome = line.call(at=0.0)
    assert outcome.status is DeliveryStatus.SENT and outcome.delivered_chats == 2
    assert methods(recorder) == ["sendChatAction"] * 2
    assert recorder.bodies() == [{"chat_id": chat, "action": "typing"} for chat in (111111, -100222222)]


def _lost(_request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("réseau coupé")


def _late(_request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("sans réponse")


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (_lost, FailureReason.TRANSPORT),
        (_late, FailureReason.TIMEOUT),
        (refused(401, {"ok": False}), FailureReason.HTTP_STATUS),
        (refused(200, {"ok": False}), FailureReason.REJECTED),
        (refused(200, ["ok"]), FailureReason.MALFORMED_RESPONSE),
        (lambda _request: httpx.Response(200, text="ok"), FailureReason.MALFORMED_RESPONSE),
    ],
)
def test_the_light_call_fails_like_a_message_and_stops_at_the_first_chat(answer: Answer, reason: FailureReason) -> None:
    line, recorder, _ = build(answer)
    called, sent = line.call(at=0.0), line.send(ALERT, at=0.0, key="a")
    assert called.status is sent.status is DeliveryStatus.FAILED and called.reason is sent.reason is reason
    assert methods(recorder) == ["sendChatAction", "sendMessage"]


def test_one_chat_that_refuses_fails_the_message_and_the_other_is_not_served_twice() -> None:
    closed = {"yes": True}

    def answer(request: httpx.Request) -> httpx.Response:
        blocked = closed["yes"] and b"-100222222" in request.content
        return httpx.Response(403 if blocked else 200, json={"ok": not blocked})

    line, recorder, _ = build(answer)
    assert [line.send(CHECK_TEXT, at=at, key="a").status for at in (0.0, 120.0)] == [DeliveryStatus.FAILED] * 2
    closed["yes"] = False
    assert line.send(CHECK_TEXT, at=240.0, key="a").status is DeliveryStatus.SENT
    assert [one["chat_id"] for one in recorder.bodies()] == [111111, -100222222, -100222222, -100222222]


def test_a_text_completed_between_two_tries_reaches_every_chat() -> None:
    line, recorder, _ = build()
    line.send(ALERT, at=0.0, key="a")
    line.send(f"{ALERT}\nFin.", at=1.0, key="a")
    assert [one["text"] for one in recorder.bodies()] == [ALERT] * 2 + [f"{ALERT}\nFin."] * 2


def test_when_telegram_asks_to_wait_no_message_leaves_before() -> None:
    line, recorder, _ = build(refused(429, {"ok": False, "parameters": {"retry_after": 300}}))
    first = line.send(ALERT, at=0.0, key="a")
    assert first.status is DeliveryStatus.FAILED and first.retry_after_seconds == 300
    held = line.send(CHECK_TEXT, at=100.0, key="b")
    assert held.status is DeliveryStatus.RATE_LIMITED and held.retry_after_seconds == 200
    assert len(recorder.requests) == 1
    assert line.send(CHECK_TEXT, at=300.0, key="b").status is DeliveryStatus.FAILED


def test_a_light_call_asked_to_wait_never_holds_a_message() -> None:
    line, recorder, _ = build(refused(429, {"ok": False, "parameters": {"retry_after": 300}}))
    assert line.call(at=0.0).retry_after_seconds == 300
    line.send(ALERT, at=1.0, key="a")
    assert methods(recorder) == ["sendChatAction", "sendMessage"]


@pytest.mark.parametrize(
    ("asked", "followed"),
    [(10**9, MAX_ASKED_SECONDS), (0, None), (-5, None), (True, None), ("60", None), (1.5, None), (None, None)],
)
def test_a_strange_wait_is_bounded_or_ignored(asked: object, followed: int | None) -> None:
    line, _, _ = build(refused(429, {"ok": False, "parameters": {"retry_after": asked}}))
    assert line.send(ALERT, at=0.0, key="a").retry_after_seconds == followed


def test_our_own_limit_counts_messages_only() -> None:
    line, recorder, _ = build(limiter=RateLimiter(FixedClock(START), max_messages=1, per_seconds=60))
    for _ in range(5):
        assert line.call(at=0.0).status is DeliveryStatus.SENT
    assert line.send(ALERT, at=0.0, key="a").status is DeliveryStatus.SENT
    assert line.send(ALERT, at=0.0, key="b").status is DeliveryStatus.RATE_LIMITED
    assert methods(recorder).count("sendMessage") == 2


def test_the_token_never_reaches_the_logs_nor_the_name(caplog: pytest.LogCaptureFixture) -> None:
    line, _, token = build()
    with caplog.at_level(logging.DEBUG):
        line.call(at=0.0)
        line.send(ALERT, at=0.0, key="a")
    assert token not in caplog.text and token not in repr(line) and "111111" not in repr(line)


def test_the_regular_check_is_not_titled_as_an_alert_in_the_mail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tls, trusted = Authority(tmp_path).contexts()
    with FakeSmtp(tls) as server:
        redirect(monkeypatch, server)
        one = channel(trusted)
        assert [mail(one), mail(one, CHECK_TEXT)] == [MAILED, MAILED]
    titles = [email.message_from_bytes(message)["Subject"] for message in server.messages]
    assert titles == ["Trader IA : alerte", "Trader IA : essai"]
