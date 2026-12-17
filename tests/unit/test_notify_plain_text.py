"""Notifications du jalon 1.9 : l'appel d'envoi Telegram ne passe jamais de ``parse_mode``. Tests d'abord.

Les noms de service peuvent contenir un souligné (``tia_exec``) ; c'est sans danger tant que le message part en texte
brut. Le corps de la requête est donc fermé : ``chat_id``, ``text`` et ``disable_web_page_preview`` seulement.
"""

from __future__ import annotations

import json
import secrets
import string
from datetime import UTC, datetime

import httpx
import pytest

from traderia.core.contracts.enums import KillSwitchOrigin
from traderia.core.ports import FixedClock, InMemorySecretStore
from traderia.notify.messages import (
    Notification,
    ServiceState,
    entries_paused,
    render,
    state_changed,
    trading_stopped,
)
from traderia.notify.telegram import BOT_TOKEN_SECRET, CHAT_IDS_SECRET, TelegramNotifier

pytestmark = pytest.mark.unit

AT = datetime(2026, 12, 16, 13, 25, tzinfo=UTC)
ALNUM = string.ascii_letters + string.digits


def fake_token() -> str:
    return f"{secrets.randbelow(9 * 10**9) + 10**9}:" + "".join(secrets.choice(ALNUM) for _ in range(35))


@pytest.mark.parametrize(
    "notification",
    [
        state_changed("tia_exec", ServiceState.DEGRADED, AT, clock_unqualified=True),
        state_changed("tia_sources", ServiceState.UNKNOWN, AT),
        entries_paused(KillSwitchOrigin.WATCHDOG, AT),
        trading_stopped(KillSwitchOrigin.OWNER_CLI, AT),
    ],
    ids=["state-marked", "state-unknown", "pause", "stop"],
)
def test_send_call_never_passes_a_parse_mode(notification: Notification) -> None:
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        assert "parse_mode" not in request.url.params
        return httpx.Response(200, json={"ok": True})

    store = InMemorySecretStore({BOT_TOKEN_SECRET: fake_token(), CHAT_IDS_SECRET: "111111"})
    notifier = TelegramNotifier(store, httpx.Client(transport=httpx.MockTransport(handler)), FixedClock(AT))
    notifier.send(notification)
    assert len(bodies) == 1
    (body,) = bodies
    assert set(body) == {"chat_id", "text", "disable_web_page_preview"}
    assert body["text"] == render(notification)
