"""Notificateur Telegram, sortant seulement (jalon 1.9, AC1-19).

- Le jeton du robot et la liste blanche des salons vivent dans le coffre-fort (``notify.telegram.bot-token`` et
  ``notify.telegram.chat-ids``) ; le propriétaire les saisit lui-même. Aucune valeur n'est dans le dépôt.
- Le notificateur n'envoie que des messages rendus par ``messages.render`` (texte brut, gabarits fixes), aux seuls
  salons de la liste blanche. Il ne lit aucun message entrant et n'exécute aucune commande.
- L'URL de l'API contient le jeton : aucune exception du transport n'est propagée ni journalisée ; un filtre retire le
  jeton des journaux de ``httpx`` ; le jeton est enregistré auprès du filtre de secrets quand il est fourni.
- Client ``httpx`` injecté ; les tests utilisent ``httpx.MockTransport``. L'activation réelle demande une
  autorisation distincte du propriétaire.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

import httpx

from traderia.core.ports import Clock, SecretStore, SecretValue
from traderia.observability.logging import SecretScrubber, get_logger

from .channel_texts import CHECK_TEXT
from .delivery import DeliveryOutcome, DeliveryStatus, FailureReason
from .messages import Notification, render
from .throttle import Deduplicator, RateLimiter

TELEGRAM_API_BASE: Final = "https://api.telegram.org"
BOT_TOKEN_SECRET: Final = "notify.telegram.bot-token"  # noqa: S105 - nom d'entrée du coffre, pas une valeur
CHAT_IDS_SECRET: Final = "notify.telegram.chat-ids"  # noqa: S105 - nom d'entrée du coffre, pas une valeur
MAX_CHATS: Final = 10
REQUEST_TIMEOUT_SECONDS: Final = 10.0
MAX_ASKED_SECONDS: Final = 3600
"""Attente la plus longue suivie quand Telegram en demande une : une valeur folle ne le ferait pas taire des jours."""
SERVED_KEYS_MAX: Final = 256
"""Messages partiellement livrés dont on garde les salons servis (paramètre de conception) : borne la mémoire."""

_TOKEN_FORMAT: Final = re.compile(r"^[0-9]{5,12}:[A-Za-z0-9_-]{30,50}$")
_CHAT_ID_FORMAT: Final = re.compile(r"^-?[0-9]{1,20}$")
_TOKEN_IN_URL: Final = re.compile(r"/bot[^/\s\"']+/")


class NotifierConfigurationError(RuntimeError):
    """Secret absent ou mal formé. Le message nomme le secret, jamais sa valeur."""


class _TokenUrlFilter(logging.Filter):
    """Retire le jeton du chemin ``/bot<jeton>/`` des journaux de ``httpx`` (« HTTP Request: POST … »)."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if "/bot" in message:
            record.msg = _TOKEN_IN_URL.sub("/bot****/", message)
            record.args = None
        return True


def _install_url_filter() -> None:
    for name in ("httpx", "httpcore"):
        target = logging.getLogger(name)
        if not any(isinstance(f, _TokenUrlFilter) for f in target.filters):
            target.addFilter(_TokenUrlFilter())


def default_client() -> httpx.Client:
    """Client de production : ni redirection, ni proxy pris dans l'environnement, certificats vérifiés."""
    return httpx.Client(
        follow_redirects=False, trust_env=False, verify=True, timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS)
    )


def _read_token(secrets: SecretStore) -> SecretValue:
    if not secrets.exists(BOT_TOKEN_SECRET):
        raise NotifierConfigurationError(f"secret {BOT_TOKEN_SECRET} absent du coffre-fort")
    token = secrets.get(BOT_TOKEN_SECRET)
    raw = token.reveal()
    text = raw.decode("ascii", "replace") if isinstance(raw, bytes) else raw
    if not _TOKEN_FORMAT.fullmatch(text):
        raise NotifierConfigurationError(f"secret {BOT_TOKEN_SECRET} : format invalide") from None
    return SecretValue(text)


def _read_chats(secrets: SecretStore) -> tuple[int, ...]:
    if not secrets.exists(CHAT_IDS_SECRET):
        raise NotifierConfigurationError(f"secret {CHAT_IDS_SECRET} absent du coffre-fort")
    raw = secrets.get(CHAT_IDS_SECRET).reveal()
    text = raw.decode("ascii", "replace") if isinstance(raw, bytes) else raw
    parts = [p.strip() for p in text.split(",")]
    if not 1 <= len(parts) <= MAX_CHATS or not all(_CHAT_ID_FORMAT.fullmatch(p) for p in parts):
        raise NotifierConfigurationError(f"secret {CHAT_IDS_SECRET} : liste de 1 à {MAX_CHATS} entiers attendue")
    chats = tuple(int(p) for p in parts)
    if len(set(chats)) != len(chats):
        raise NotifierConfigurationError(f"secret {CHAT_IDS_SECRET} : salon en double")
    return chats


@dataclass(frozen=True, slots=True)
class _Refusal:
    reason: FailureReason
    asked_seconds: int | None = None  # attente demandée par Telegram


class TelegramNotifier:
    def __init__(
        self,
        secrets: SecretStore,
        client: httpx.Client,
        clock: Clock,
        *,
        dedup: Deduplicator | None = None,
        limiter: RateLimiter | None = None,
        scrubber: SecretScrubber | None = None,
        base_url: str = TELEGRAM_API_BASE,
    ) -> None:
        self._token = _read_token(secrets)
        self._chats = _read_chats(secrets)
        if scrubber is not None:
            scrubber.register(self._token)
        _install_url_filter()
        self._client = client
        self._dedup = dedup if dedup is not None else Deduplicator(clock)
        self._limiter = limiter if limiter is not None else RateLimiter(clock)
        self._served: dict[str, frozenset[int]] = {}
        self._base_url = base_url.rstrip("/")

    def __repr__(self) -> str:
        return f"TelegramNotifier(chats={len(self._chats)})"

    __str__ = __repr__

    def send(self, notification: Notification) -> DeliveryOutcome:
        key = notification.dedup_key
        if self._dedup.seen(key):
            outcome = DeliveryOutcome(DeliveryStatus.DUPLICATE, 0, None)
        elif not self._limiter.admit():
            outcome = DeliveryOutcome(DeliveryStatus.RATE_LIMITED, 0, None)
        else:
            outcome = self._deliver(key, render(notification))
            if outcome.status is DeliveryStatus.SENT:
                self._dedup.record(key)
        get_logger(__name__).info(
            "notify.telegram",
            kind=notification.kind.value,
            dedup_key=key,
            status=outcome.status.value,
            delivered_chats=outcome.delivered_chats,
            reason=outcome.reason.value if outcome.reason is not None else None,
        )
        return outcome

    def _deliver(self, key: str, text: str, *, silent: bool = False) -> DeliveryOutcome:
        """Envoie à chaque salon qui n'a pas encore reçu ce message (clé ``key``) : après un échec partiel, une
        nouvelle tentative ne renvoie rien aux salons déjà servis. ``delivered_chats`` compte tous les salons servis."""
        served = set(self._served.pop(key, frozenset()))
        for chat in self._chats:
            if chat in served:
                continue
            refusal = self._post(chat, text, silent=silent)
            if refusal is not None:
                self._remember(key, served)
                return DeliveryOutcome(DeliveryStatus.FAILED, len(served), refusal.reason, refusal.asked_seconds)
            served.add(chat)
        return DeliveryOutcome(DeliveryStatus.SENT, len(served), None)

    def _remember(self, key: str, served: set[int]) -> None:
        """Garde les salons servis d'un message partiellement livré ; mémoire bornée, la plus ancienne clé sort."""
        if not served:
            return
        self._served[key] = frozenset(served)
        while len(self._served) > SERVED_KEYS_MAX:
            del self._served[next(iter(self._served))]

    def _post(self, chat: int, text: str, *, silent: bool) -> _Refusal | None:
        body: dict[str, Any] = {"chat_id": chat, "text": text, "disable_web_page_preview": True}
        if silent:
            body["disable_notification"] = True
        return self._call("sendMessage", body)

    def _call(self, method: str, body: dict[str, Any]) -> _Refusal | None:
        """``None`` seulement si Telegram a répondu oui. Une réponse absente ou illisible est un refus."""
        url = f"{self._base_url}/bot{self._token.reveal()!s}/{method}"
        try:
            response = self._client.post(url, json=body)
        except httpx.TimeoutException:
            return _Refusal(FailureReason.TIMEOUT)
        except httpx.HTTPError:
            return _Refusal(FailureReason.TRANSPORT)
        if response.status_code != httpx.codes.OK:
            return _Refusal(FailureReason.HTTP_STATUS, _asked(response))
        payload = _payload(response)
        if payload is None:
            return _Refusal(FailureReason.MALFORMED_RESPONSE)
        return None if payload.get("ok") is True else _Refusal(FailureReason.REJECTED, _asked(response))


class TelegramChannel:
    """Telegram pour ``incidents.Dispatcher`` et ``channel_check.ChannelWatch``. Même client, même liste blanche et même
    filtre de journaux que ``TelegramNotifier`` : l'adresse de chaque appel contient le jeton. ``monotonic`` est
    l'horloge du même ``Dispatcher``."""

    def __init__(
        self,
        secrets: SecretStore,
        client: httpx.Client,
        clock: Clock,
        *,
        monotonic: Callable[[], float],
        limiter: RateLimiter | None = None,
        scrubber: SecretScrubber | None = None,
        base_url: str = TELEGRAM_API_BASE,
    ) -> None:
        self._line = TelegramNotifier(secrets, client, clock, limiter=limiter, scrubber=scrubber, base_url=base_url)
        self._quiet_until = monotonic()  # Telegram a demandé d'attendre

    def __repr__(self) -> str:
        return "TelegramChannel()"

    __str__ = __repr__

    def send(self, text: str, *, at: float, key: str) -> DeliveryOutcome:
        """``RATE_LIMITED`` : rien n'est parti, ce n'est pas un refus de plus."""
        left = math.ceil(self._quiet_until - at)
        if left > 0:
            outcome = DeliveryOutcome(DeliveryStatus.RATE_LIMITED, 0, None, left)
        elif not self._line._limiter.admit():
            outcome = DeliveryOutcome(DeliveryStatus.RATE_LIMITED, 0, None)
        else:  # le texte entre dans la clé : complété entre deux essais, il repart à chaque salon
            outcome = self._line._deliver(f"{key}\n{text}", text, silent=text == CHECK_TEXT)
            self._quiet_until = at + (outcome.retry_after_seconds or 0)
        _told("message", outcome)
        return outcome

    def call(self, *, at: float) -> DeliveryOutcome:
        """L'appel léger, à chaque salon. Il n'écrit rien ; « écrit… » peut s'afficher cinq secondes au plus. Il
        s'arrête au premier salon en échec, et ne retient jamais un message."""
        for done, chat in enumerate(self._line._chats):
            refusal = self._line._call("sendChatAction", {"chat_id": chat, "action": "typing"})
            if refusal is not None:
                outcome = DeliveryOutcome(DeliveryStatus.FAILED, done, refusal.reason, refusal.asked_seconds)
                _told("call", outcome)
                return outcome
        return DeliveryOutcome(DeliveryStatus.SENT, len(self._line._chats), None)


def _told(what: str, outcome: DeliveryOutcome) -> None:
    reason = outcome.reason.value if outcome.reason is not None else None
    get_logger(__name__).info("notify.telegram_channel", what=what, status=outcome.status.value, reason=reason)


def _payload(response: httpx.Response) -> dict[str, Any] | None:
    try:
        payload = response.json()
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _asked(response: httpx.Response) -> int | None:
    """``parameters.retry_after``, en secondes. Toute autre forme ne demande rien."""
    parameters = (_payload(response) or {}).get("parameters")
    asked = parameters.get("retry_after") if isinstance(parameters, dict) else None
    if type(asked) is not int or asked <= 0:
        return None
    return min(asked, MAX_ASKED_SECONDS)
