"""Notificateur Telegram du jalon 1.9 : sortant seulement, liste blanche, jeton jamais divulgué. Tests d'abord.

Aucun appel réel : chaque client ``httpx`` reçoit un ``MockTransport`` (et ``pytest-socket`` refuse tout réseau). Le
jeton est fabriqué au hasard à chaque test ; aucune valeur n'est écrite dans le dépôt.
"""

from __future__ import annotations

import io
import json
import logging
import re
import secrets
import string
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from traderia.core.contracts.enums import KillSwitchOrigin
from traderia.core.ports import FixedClock, InMemorySecretStore
from traderia.notify.delivery import DeliveryOutcome, DeliveryStatus, FailureReason, Notifier
from traderia.notify.messages import ServiceState, entries_paused, render, state_changed, trading_stopped
from traderia.notify.telegram import (
    BOT_TOKEN_SECRET,
    CHAT_IDS_SECRET,
    NotifierConfigurationError,
    TelegramNotifier,
    default_client,
)
from traderia.notify.throttle import Deduplicator, RateLimiter
from traderia.observability.logging import SecretScrubber, configure_logging

pytestmark = pytest.mark.unit

START = datetime(2026, 12, 16, 13, 0, tzinfo=UTC)
ALNUM = string.ascii_letters + string.digits


def fake_token() -> str:
    return f"{secrets.randbelow(9 * 10**9) + 10**9}:" + "".join(secrets.choice(ALNUM + "_-") for _ in range(35))


Handler = Callable[[httpx.Request], httpx.Response]


class Recorder:
    def __init__(self, handler: Handler | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self._handler = handler or (lambda _r: httpx.Response(200, json={"ok": True, "result": {"message_id": 1}}))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._handler(request)

    def bodies(self) -> list[dict[str, object]]:
        return [json.loads(r.content) for r in self.requests]


def build(
    recorder: Recorder,
    *,
    token: str | None = None,
    chats: str = "111111,-100222222",
    clock: FixedClock | None = None,
    limiter: RateLimiter | None = None,
    scrubber: SecretScrubber | None = None,
) -> tuple[TelegramNotifier, str, FixedClock]:
    token = token if token is not None else fake_token()
    clock = clock or FixedClock(START)
    store = InMemorySecretStore({BOT_TOKEN_SECRET: token, CHAT_IDS_SECRET: chats})
    client = httpx.Client(transport=httpx.MockTransport(recorder))
    notifier = TelegramNotifier(
        store,
        client,
        clock,
        dedup=Deduplicator(clock, window_seconds=900),
        limiter=limiter or RateLimiter(clock, max_messages=10, per_seconds=60),
        scrubber=scrubber,
    )
    return notifier, token, clock


def test_secret_names_are_valid_vault_names() -> None:
    assert BOT_TOKEN_SECRET == "notify.telegram.bot-token"
    assert CHAT_IDS_SECRET == "notify.telegram.chat-ids"


def test_sends_plain_text_to_each_allowed_chat() -> None:
    rec = Recorder()
    notifier, token, _ = build(rec)
    n = state_changed("connector-a", ServiceState.STOPPED, START)
    outcome = notifier.send(n)
    assert outcome == DeliveryOutcome(status=DeliveryStatus.SENT, delivered_chats=2, reason=None)
    assert [r.method for r in rec.requests] == ["POST", "POST"]
    assert {r.url.path for r in rec.requests} == {f"/bot{token}/sendMessage"}
    assert {r.url.host for r in rec.requests} == {"api.telegram.org"}
    bodies = rec.bodies()
    assert [b["chat_id"] for b in bodies] == [111111, -100222222]
    assert all(b["text"] == render(n) for b in bodies)
    assert all(b["disable_web_page_preview"] is True and "parse_mode" not in b for b in bodies)
    assert all(set(b) == {"chat_id", "text", "disable_web_page_preview"} for b in bodies)


def test_duplicate_within_window_is_not_sent_again() -> None:
    rec = Recorder()
    notifier, _, clock = build(rec)
    n = entries_paused(KillSwitchOrigin.OWNER_CLI, START)
    assert notifier.send(n).status is DeliveryStatus.SENT
    clock.advance(60)
    assert notifier.send(entries_paused(KillSwitchOrigin.OWNER_CLI, clock.now())).status is DeliveryStatus.DUPLICATE
    assert len(rec.requests) == 2  # deux salons, un seul envoi
    clock.advance(900)
    assert notifier.send(entries_paused(KillSwitchOrigin.OWNER_CLI, clock.now())).status is DeliveryStatus.SENT


def test_failed_delivery_is_retried_on_next_send() -> None:
    calls = {"n": 0}

    def flaky(_r: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(502) if calls["n"] == 1 else httpx.Response(200, json={"ok": True})

    rec = Recorder(flaky)
    notifier, _, _ = build(rec, chats="111111")
    n = trading_stopped(KillSwitchOrigin.WATCHDOG, START)
    assert notifier.send(n) == DeliveryOutcome(DeliveryStatus.FAILED, 0, FailureReason.HTTP_STATUS)
    assert notifier.send(n).status is DeliveryStatus.SENT


def test_rate_limit_drops_extra_messages() -> None:
    rec = Recorder()
    clock = FixedClock(START)
    notifier, _, _ = build(rec, chats="111111", clock=clock, limiter=RateLimiter(clock, max_messages=2, per_seconds=60))
    states = [ServiceState.OK, ServiceState.DEGRADED, ServiceState.STOPPED]
    outcomes = [notifier.send(state_changed("api", s, START)).status for s in states]
    assert outcomes == [DeliveryStatus.SENT, DeliveryStatus.SENT, DeliveryStatus.RATE_LIMITED]
    assert len(rec.requests) == 2


@pytest.mark.parametrize(
    ("handler", "reason"),
    [
        (lambda r: httpx.Response(401, json={"ok": False}), FailureReason.HTTP_STATUS),
        (lambda r: httpx.Response(200, json={"ok": False, "description": "bad"}), FailureReason.REJECTED),
        (lambda r: httpx.Response(200, content=b"<html>"), FailureReason.MALFORMED_RESPONSE),
        (lambda r: httpx.Response(200, json=[1, 2]), FailureReason.MALFORMED_RESPONSE),
    ],
)
def test_http_failures_are_classified(handler: Handler, reason: FailureReason) -> None:
    notifier, _, _ = build(Recorder(handler), chats="111111")
    assert notifier.send(state_changed("api", ServiceState.OK, START)) == DeliveryOutcome(
        DeliveryStatus.FAILED, 0, reason
    )


def _raise(exc_type: type[httpx.TransportError]) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc_type(f"échec vers {request.url}", request=request)

    return handler


@pytest.mark.parametrize(
    ("exc_type", "reason"),
    [
        (httpx.ConnectError, FailureReason.TRANSPORT),
        (httpx.ReadTimeout, FailureReason.TIMEOUT),
        (httpx.ConnectTimeout, FailureReason.TIMEOUT),
        (httpx.RemoteProtocolError, FailureReason.TRANSPORT),
    ],
)
def test_transport_failures_are_classified_without_raising(
    exc_type: type[httpx.TransportError], reason: FailureReason
) -> None:
    notifier, token, _ = build(Recorder(_raise(exc_type)), chats="111111")
    outcome = notifier.send(state_changed("api", ServiceState.OK, START))
    assert outcome == DeliveryOutcome(DeliveryStatus.FAILED, 0, reason)
    assert token not in repr(outcome) and token not in str(outcome)


def test_partial_delivery_stops_at_first_failure() -> None:
    def second_fails(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return httpx.Response(200, json={"ok": True}) if body["chat_id"] == 111111 else httpx.Response(500)

    rec = Recorder(second_fails)
    notifier, _, _ = build(rec, chats="111111,333333,444444")
    outcome = notifier.send(state_changed("api", ServiceState.OK, START))
    assert outcome == DeliveryOutcome(DeliveryStatus.FAILED, 1, FailureReason.HTTP_STATUS)
    assert len(rec.requests) == 2


def test_token_never_reaches_logs_on_success_or_failure(caplog: pytest.LogCaptureFixture) -> None:
    stream = io.StringIO()
    configure_logging(stream=stream, level="DEBUG", service="test")
    caplog.set_level(logging.DEBUG)
    ok, token_ok, _ = build(Recorder(), chats="111111")
    bad, token_bad, _ = build(Recorder(_raise(httpx.ConnectError)), chats="111111")
    ok.send(state_changed("api", ServiceState.OK, START))
    bad.send(state_changed("api", ServiceState.OK, START))
    everything = stream.getvalue() + caplog.text + "".join(r.getMessage() for r in caplog.records)
    assert "api.telegram.org" in caplog.text  # httpx journalise bien la requête…
    assert token_ok not in everything and token_bad not in everything  # … mais jamais le jeton
    assert '"notify.telegram"' in stream.getvalue() or "notify.telegram" in stream.getvalue()


def test_token_is_registered_with_the_scrubber() -> None:
    scrubber = SecretScrubber()
    _, token, _ = build(Recorder(), scrubber=scrubber)
    assert token not in scrubber.scrub(f"url https://api.telegram.org/bot{token}/sendMessage")


def test_telegram_notifier_satisfies_the_notifier_port() -> None:
    notifier, _, _ = build(Recorder())
    assert isinstance(notifier, Notifier)


def test_repr_of_notifier_hides_token_and_chat_ids() -> None:
    notifier, token, _ = build(Recorder())
    text = repr(notifier) + str(notifier)
    assert token not in text and "111111" not in text and "222222" not in text


@pytest.mark.parametrize(
    ("values", "match"),
    [
        ({}, "notify.telegram.bot-token"),
        ({BOT_TOKEN_SECRET: "x"}, "notify.telegram.chat-ids"),
    ],
)
def test_missing_secret_is_a_configuration_error(values: dict[str, str], match: str) -> None:
    filled: dict[str, str | bytes] = {k: (fake_token() if k == BOT_TOKEN_SECRET else v) for k, v in values.items()}
    client = httpx.Client(transport=httpx.MockTransport(Recorder()))
    with pytest.raises(NotifierConfigurationError, match=re.escape(match)):
        TelegramNotifier(InMemorySecretStore(filled), client, FixedClock(START))


@pytest.mark.parametrize("bad_token", ["not-a-token-value", "12345:short", "abc:" + "A" * 35, "1234567890:" + "é" * 35])
def test_malformed_token_is_refused_without_echoing_it(bad_token: str) -> None:
    store = InMemorySecretStore({BOT_TOKEN_SECRET: bad_token, CHAT_IDS_SECRET: "111111"})
    client = httpx.Client(transport=httpx.MockTransport(Recorder()))
    with pytest.raises(NotifierConfigurationError) as info:
        TelegramNotifier(store, client, FixedClock(START))
    assert bad_token not in str(info.value) and bad_token not in repr(info.value)
    assert info.value.__cause__ is None and info.value.__suppress_context__


@pytest.mark.parametrize("chats", ["", " ", "abc", "1,,2", "111111,111111", "1.5", ",".join(str(i) for i in range(11))])
def test_malformed_chat_list_is_refused(chats: str) -> None:
    store = InMemorySecretStore({BOT_TOKEN_SECRET: fake_token(), CHAT_IDS_SECRET: chats})
    client = httpx.Client(transport=httpx.MockTransport(Recorder()))
    with pytest.raises(NotifierConfigurationError, match=re.escape(CHAT_IDS_SECRET)):
        TelegramNotifier(store, client, FixedClock(START))


def test_default_client_never_follows_redirects_nor_reads_proxy_env() -> None:
    client = default_client()
    try:
        assert client.follow_redirects is False
        assert client.trust_env is False
        assert client.timeout.connect is not None and client.timeout.read is not None
    finally:
        client.close()
