"""Port des notificateurs et issue d'un envoi (jalon 1.9). Une issue ne porte que des valeurs en liste fermée."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable

from traderia.observability.logging import get_logger

from .messages import Notification


class DeliveryStatus(StrEnum):
    SENT = "SENT"
    DUPLICATE = "DUPLICATE"
    RATE_LIMITED = "RATE_LIMITED"
    FAILED = "FAILED"


class FailureReason(StrEnum):
    TRANSPORT = "TRANSPORT"
    TIMEOUT = "TIMEOUT"
    HTTP_STATUS = "HTTP_STATUS"
    REJECTED = "REJECTED"
    MALFORMED_RESPONSE = "MALFORMED_RESPONSE"


@dataclass(frozen=True, slots=True)
class DeliveryOutcome:
    status: DeliveryStatus
    delivered_chats: int
    reason: FailureReason | None


@runtime_checkable
class Notifier(Protocol):
    """Envoie une notification sortante. Ne lève pas pour une panne du canal : l'issue la décrit."""

    def send(self, notification: Notification) -> DeliveryOutcome: ...


class LogNotifier:
    """Notificateur par défaut du chien de garde : journalise la sorte et la clé du message, n'envoie rien au dehors."""

    def send(self, notification: Notification) -> DeliveryOutcome:
        get_logger(__name__).info(
            "notify.log",
            kind=notification.kind.value,
            dedup_key=notification.dedup_key,
            at=notification.occurred_at.isoformat(),
        )
        return DeliveryOutcome(DeliveryStatus.SENT, 0, None)
