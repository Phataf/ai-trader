"""Courriel de secours (ADR 0016) : sortant seulement, toujours chiffré, éteint tant que personne ne le construit.

- Deux façons d'ouvrir la liaison : port 465, chiffré d'emblée ; port 587, chiffrement exigé avant toute autre chose. Un
  serveur qui ne le propose pas ne reçoit ni mot de passe ni texte. Certificat et nom vérifiés, TLS 1.2 au moins.
- Le mot de passe vit au coffre (``notify.smtp.password``) ; le propriétaire le saisit lui-même. L'identifiant de
  connexion est l'adresse d'envoi (hypothèse **H-MAIL-LOGIN**, à vérifier au premier essai réel).
- Aucune exception du transport n'est propagée ni journalisée : elle peut porter une adresse ou la réponse du serveur.
- Le nom du poste n'est jamais donné : ``smtplib`` et ``email`` le mettraient d'eux-mêmes à la présentation et dans
  l'identifiant du message.
- Issue inconnue (coupure après l'envoi du texte) : échec, donc renvoi. Un doublon est possible, une perte non. Le même
  message garde le même identifiant ; deux alertes au même texte ont chacune le leur, sinon une messagerie pourrait
  n'en montrer qu'une.
"""

from __future__ import annotations

import base64
import hashlib
import re
import smtplib
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from email.message import EmailMessage
from email.policy import SMTP as SMTP_POLICY
from email.utils import format_datetime
from typing import Final

from traderia.core.ports import Clock, SecretStore
from traderia.observability.logging import SecretScrubber, get_logger

from .channel_texts import CHECK_TEXT
from .delivery import DeliveryOutcome, DeliveryStatus, FailureReason
from .telegram import NotifierConfigurationError

PASSWORD_SECRET: Final = "notify.smtp.password"  # noqa: S105 - nom d'entrée du coffre, pas une valeur
IMPLICIT_TLS_PORT: Final = 465
STARTTLS_PORT: Final = 587
SUBJECT: Final = "Trader IA : alerte"
CHECK_SUBJECT: Final = "Trader IA : essai"
PRESENTED_AS: Final = "[127.0.0.1]"
"""Nom donné au serveur à la place de celui du poste."""
MESSAGE_ID_DOMAIN: Final = "traderia.invalid"
EXCHANGE_SECONDS: Final = 10.0
TOTAL_SECONDS: Final = 30.0
REFUSED_PASSWORD_SECONDS: Final = 3600
"""Attente après un mot de passe refusé : des essais rapprochés feraient bloquer la boîte d'envoi."""

_ADDRESS: Final = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){1,6}")
_HOST: Final = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
_PASSWORD: Final = re.compile(r"[ -~]{6,256}")
_PERMANENT: Final = 500


@dataclass(frozen=True, slots=True, repr=False)
class MailSettings:
    """Réglage local du propriétaire. Un message d'erreur nomme le champ, jamais sa valeur."""

    host: str
    port: int
    sender: str
    recipient: str

    def __post_init__(self) -> None:
        if self.port not in {IMPLICIT_TLS_PORT, STARTTLS_PORT}:
            raise NotifierConfigurationError("courriel : port 465 ou 587 attendu")
        if not _HOST.fullmatch(self.host):
            raise NotifierConfigurationError("courriel : nom de serveur invalide")
        for name, value in (("adresse d'envoi", self.sender), ("adresse qui reçoit", self.recipient)):
            if not _ADDRESS.fullmatch(value):
                raise NotifierConfigurationError(f"courriel : {name} invalide, une seule adresse attendue")

    def __repr__(self) -> str:
        return f"MailSettings(port={self.port})"


def secure_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def _read_password(secrets: SecretStore) -> str:
    if not secrets.exists(PASSWORD_SECRET):
        raise NotifierConfigurationError(f"secret {PASSWORD_SECRET} absent du coffre-fort")
    raw = secrets.get(PASSWORD_SECRET).reveal()
    text = raw.decode("ascii", "replace") if isinstance(raw, bytes) else raw
    if not _PASSWORD.fullmatch(text):
        raise NotifierConfigurationError(f"secret {PASSWORD_SECRET} : format invalide") from None
    return text


class MailChannel:
    """Canal de ``incidents.Dispatcher``. ``monotonic`` est l'horloge du même ``Dispatcher``."""

    def __init__(
        self,
        settings: MailSettings,
        secrets: SecretStore,
        *,
        clock: Clock,
        monotonic: Callable[[], float],
        context: ssl.SSLContext | None = None,
        scrubber: SecretScrubber | None = None,
        exchange_seconds: float = EXCHANGE_SECONDS,
        total_seconds: float = TOTAL_SECONDS,
    ) -> None:
        self._settings, self._password = settings, _read_password(secrets)
        self._clock, self._monotonic = clock, monotonic
        self._context = context if context is not None else secure_context()
        self._exchange, self._total = exchange_seconds, total_seconds
        if scrubber is not None:
            plain = f"\0{settings.sender}\0{self._password}"
            for value in (self._password, *(base64.b64encode(t.encode()).decode() for t in (self._password, plain))):
                scrubber.register(value)

    def __repr__(self) -> str:
        return "MailChannel()"

    __str__ = __repr__

    def send(self, text: str, *, at: float, key: str) -> DeliveryOutcome:
        outcome = self._deliver(self._message(text, key=key), at + self._total)
        get_logger(__name__).info(
            "notify.mail", status=outcome.status.value, reason=outcome.reason.value if outcome.reason else None
        )
        return outcome

    def _message(self, text: str, *, key: str) -> EmailMessage:
        message = EmailMessage(policy=SMTP_POLICY)
        message["Subject"] = CHECK_SUBJECT if text == CHECK_TEXT else SUBJECT
        message["From"], message["To"] = self._settings.sender, self._settings.recipient
        message["Date"] = format_datetime(self._clock.now())
        identifier = hashlib.sha256(f"{key}\n{text}".encode()).hexdigest()[:32]
        message["Message-ID"] = f"<{identifier}@{MESSAGE_ID_DOMAIN}>"
        message["Auto-Submitted"] = "auto-generated"  # pas de réponse automatique d'absence
        message.set_content(text, cte="quoted-printable")
        return message

    def _deliver(self, message: EmailMessage, deadline: float) -> DeliveryOutcome:
        try:
            self._exchange_all(message, deadline)
        except smtplib.SMTPAuthenticationError as error:
            permanent = error.smtp_code >= _PERMANENT
            return _failed(FailureReason.REJECTED, REFUSED_PASSWORD_SECONDS if permanent else None)
        except smtplib.SMTPServerDisconnected as error:  # ``smtplib`` y range aussi le délai dépassé
            late = isinstance(error.__context__, TimeoutError)
            return _failed(FailureReason.TIMEOUT if late else FailureReason.TRANSPORT)
        except smtplib.SMTPException:
            return _failed(FailureReason.REJECTED)
        except TimeoutError:
            return _failed(FailureReason.TIMEOUT)
        except OSError:  # réseau, nom introuvable, certificat refusé
            return _failed(FailureReason.TRANSPORT)
        return DeliveryOutcome(DeliveryStatus.SENT, 1, None)

    def _exchange_all(self, message: EmailMessage, deadline: float) -> None:
        client = self._open(deadline)
        try:
            if self._settings.port == STARTTLS_PORT:
                self._allow(client, deadline)
                client.starttls(context=self._context)  # lève si le serveur ne le propose pas
            self._allow(client, deadline)
            client.login(self._settings.sender, self._password)
            self._allow(client, deadline)
            client.send_message(message, self._settings.sender, [self._settings.recipient])
        finally:
            client.close()

    def _open(self, deadline: float) -> smtplib.SMTP:
        host, port, seconds = self._settings.host, self._settings.port, self._left(deadline)
        if port == IMPLICIT_TLS_PORT:
            return smtplib.SMTP_SSL(host, port, PRESENTED_AS, timeout=seconds, context=self._context)
        return smtplib.SMTP(host, port, PRESENTED_AS, timeout=seconds)

    def _allow(self, client: smtplib.SMTP, deadline: float) -> None:
        if client.sock is not None:
            client.sock.settimeout(self._left(deadline))

    def _left(self, deadline: float) -> float:
        left = deadline - self._monotonic()
        if left <= 0:
            raise TimeoutError
        return min(left, self._exchange)


def _failed(reason: FailureReason, retry_after: int | None = None) -> DeliveryOutcome:
    return DeliveryOutcome(DeliveryStatus.FAILED, 0, reason, retry_after)


__all__ = ["PASSWORD_SECRET", "REFUSED_PASSWORD_SECONDS", "MailChannel", "MailSettings", "secure_context"]
