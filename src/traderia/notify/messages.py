"""Messages des notifications sortantes (jalon 1.9, AC1-19).

Trois sortes seulement : l'état d'un service, la pause des entrées, l'arrêt d'urgence. Chaque message est construit à
partir de champs en liste fermée (énumérations du noyau, nom court de service) et rendu par un gabarit fixe en
français : aucun texte libre venu d'ailleurs, aucune identité de compte, aucun montant, aucune commande. Le rendu est
du texte brut, sans balisage, pour qu'aucun caractère ne soit interprété par le canal.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final

from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin, ServiceState

TELEGRAM_TEXT_LIMIT: Final = 4096
"""Longueur maximale d'un message Telegram (API Bot, ``sendMessage``)."""

SERVICE_NAME_PATTERN: Final = re.compile(r"^[a-z][a-z0-9_-]{1,39}$")
"""Nom court de service : comptes de service PostgreSQL (``tia_exec``) compris.

Le souligné est sans danger parce que tout message part en **texte brut** : aucun ``parse_mode`` (Markdown ou HTML)
n'est jamais passé à l'API d'envoi, si bien qu'aucun caractère n'est interprété comme un balisage. Ajouter un
``parse_mode`` est interdit : il rendrait ces caractères actifs ; un test vérifie que l'appel d'envoi n'en passe aucun
(``tests/unit/test_notify_plain_text.py``)."""

CLOCK_UNQUALIFIED_MARK: Final = "(horloge non qualifiée)"
"""Marque fixe d'un état fondé sur l'âge d'un battement quand les horloges ne sont pas qualifiées (D3)."""


class NotificationKind(StrEnum):
    STATE = "STATE"
    PAUSE = "PAUSE"
    STOP = "STOP"


STATE_LABELS: Final[dict[ServiceState, str]] = {
    ServiceState.STARTING: "en démarrage",
    ServiceState.OK: "en fonctionnement",
    ServiceState.DEGRADED: "dégradé",
    ServiceState.STOPPED: "arrêté",
    ServiceState.UNKNOWN: "inconnu",
}

ORIGIN_LABELS: Final[dict[KillSwitchOrigin, str]] = {
    KillSwitchOrigin.OWNER_UI: "le propriétaire (interface)",
    KillSwitchOrigin.OWNER_CLI: "le propriétaire (ligne de commande)",
    KillSwitchOrigin.TELEGRAM: "le propriétaire (Telegram)",
    KillSwitchOrigin.GUARDIAN: "le gardien MQL5",
    KillSwitchOrigin.RISK_ENGINE: "le moteur de risque",
    KillSwitchOrigin.COMPLIANCE_ENGINE: "le moteur de conformité",
    KillSwitchOrigin.CONNECTOR: "le connecteur",
    KillSwitchOrigin.WATCHDOG: "le chien de garde",
}

_LEVEL_OF: Final[dict[NotificationKind, KillSwitchLevel]] = {
    NotificationKind.PAUSE: KillSwitchLevel.PAUSE_ENTRIES,
    NotificationKind.STOP: KillSwitchLevel.CLOSE_ALL_AND_LOCK,
}


@dataclass(frozen=True, slots=True)
class Notification:
    """Une notification sortante. Les champs inutiles à sa sorte restent ``None`` ; toute incohérence est refusée."""

    kind: NotificationKind
    occurred_at: datetime
    service: str | None = None
    state: ServiceState | None = None
    level: KillSwitchLevel | None = None
    origin: KillSwitchOrigin | None = None
    clock_unqualified: bool = False

    def __post_init__(self) -> None:
        offset = self.occurred_at.utcoffset()
        if offset is None or offset != timedelta(0):
            raise ValueError("notification : heure UTC à fuseau explicite obligatoire")
        if self.kind is NotificationKind.STATE:
            self._check_state()
        else:
            self._check_kill_switch()

    def _check_state(self) -> None:
        if self.service is None or self.state is None or self.level is not None or self.origin is not None:
            raise ValueError("notification STATE : service et état seulement")
        if not SERVICE_NAME_PATTERN.fullmatch(self.service):
            raise ValueError("notification STATE : nom de service invalide")

    def _check_kill_switch(self) -> None:
        expected = _LEVEL_OF[self.kind]
        if (
            self.level is not expected
            or self.origin is None
            or self.service is not None
            or self.state is not None
            or self.clock_unqualified
        ):
            raise ValueError(f"notification {self.kind.value} : niveau {expected.value} et origine seulement")

    @property
    def dedup_key(self) -> str:
        if self.kind is NotificationKind.STATE:
            return f"state:{_present(self.service)}:{_present(self.state).value}"
        return f"{self.kind.value.lower()}:{_present(self.origin).value}"


def _present[T](value: T | None) -> T:
    """Champ garanti par ``Notification.__post_init__`` pour la sorte du message."""
    if value is None:
        raise RuntimeError("notification incohérente")
    return value


def state_changed(service: str, state: ServiceState, at: datetime, *, clock_unqualified: bool = False) -> Notification:
    return Notification(
        kind=NotificationKind.STATE, occurred_at=at, service=service, state=state, clock_unqualified=clock_unqualified
    )


def entries_paused(origin: KillSwitchOrigin, at: datetime) -> Notification:
    return Notification(kind=NotificationKind.PAUSE, occurred_at=at, level=KillSwitchLevel.PAUSE_ENTRIES, origin=origin)


def trading_stopped(origin: KillSwitchOrigin, at: datetime) -> Notification:
    return Notification(
        kind=NotificationKind.STOP, occurred_at=at, level=KillSwitchLevel.CLOSE_ALL_AND_LOCK, origin=origin
    )


def _when(at: datetime) -> str:
    return at.strftime("%Y-%m-%d %H:%M") + " UTC"


def render(notification: Notification) -> str:
    """Texte brut en français, issu d'un gabarit fixe."""
    n = notification
    if n.kind is NotificationKind.STATE:
        state = STATE_LABELS[_present(n.state)]
        mark = f" {CLOCK_UNQUALIFIED_MARK}" if n.clock_unqualified else ""
        return f"Trader IA – état du service {_present(n.service)} : {state} ({_when(n.occurred_at)}){mark}."
    origin = ORIGIN_LABELS[_present(n.origin)]
    if n.kind is NotificationKind.PAUSE:
        return (
            f"Trader IA – Pause des entrées enclenchée par {origin} ({_when(n.occurred_at)}). "
            "Aucune nouvelle position ne sera ouverte. Les positions existantes ne sont pas fermées par cette pause."
        )
    # Une fermeture n'est confirmée que par la réconciliation avec le courtier, jamais par ce message.
    return (
        f"Trader IA – Arrêt d'urgence enclenché par {origin} ({_when(n.occurred_at)}) : fermeture des positions "
        "demandée, non confirmée par ce message ; verrou posé. Réarmement par document signé seulement."
    )


__all__ = [
    "CLOCK_UNQUALIFIED_MARK",
    "ORIGIN_LABELS",
    "SERVICE_NAME_PATTERN",
    "STATE_LABELS",
    "TELEGRAM_TEXT_LIMIT",
    "Notification",
    "NotificationKind",
    "ServiceState",
    "entries_paused",
    "render",
    "state_changed",
    "trading_stopped",
]
