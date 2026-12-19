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

ORIGIN_UNREAD_LABEL: Final = "origine non lue"
"""Mention fixe d'une pause ou d'un arrêt dont l'origine n'est pas lisible (tâche 4.11, E6) : ``tia_ui`` lit le niveau
et l'instant de ``tia.kill_switch_states``, jamais le motif. Le message le dit au lieu d'inventer une origine
(arbitrage de la coordination du 2026-12-17 ; un droit de lecture plus large reviendrait au propriétaire). La mention ne
nomme pas le chien de garde, pour ne pas se confondre avec l'origine ``WATCHDOG``."""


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
    origin_unread: bool = False
    at_start: bool = False  # pause ou arrêt déjà actif au démarrage du chien de garde (correction de la PR n° 94)

    def __post_init__(self) -> None:
        offset = self.occurred_at.utcoffset()
        if offset is None or offset != timedelta(0):
            raise ValueError("notification : heure UTC à fuseau explicite obligatoire")
        if self.kind is NotificationKind.STATE:
            self._check_state()
        else:
            self._check_kill_switch()

    def _check_state(self) -> None:
        if (
            self.service is None
            or self.state is None
            or self.level is not None
            or self.origin is not None
            or self.origin_unread
            or self.at_start
        ):
            raise ValueError("notification STATE : service et état seulement")
        if not SERVICE_NAME_PATTERN.fullmatch(self.service):
            raise ValueError("notification STATE : nom de service invalide")

    def _check_kill_switch(self) -> None:
        expected = _LEVEL_OF[self.kind]
        if (
            self.level is not expected
            or (self.origin is None) is not self.origin_unread  # origine connue, ou déclarée non lue : jamais les deux
            or self.service is not None
            or self.state is not None
            or self.clock_unqualified
        ):
            raise ValueError(
                f"notification {self.kind.value} : niveau {expected.value} et origine (connue ou non lue) seulement"
            )

    @property
    def dedup_key(self) -> str:
        """Clé de déduplication. Celle d'un état ignore l'instant (un état qui oscille n'inonde pas le canal) ; celle
        d'une pause ou d'un arrêt porte l'instant du niveau : le même événement n'est jamais renvoyé, et un nouvel
        événement n'est jamais avalé par la fenêtre de déduplication. La marque « au démarrage » ne change pas la
        clé."""
        if self.kind is NotificationKind.STATE:
            return f"state:{_present(self.service)}:{_present(self.state).value}"
        origin = "ORIGIN_UNREAD" if self.origin_unread else _present(self.origin).value
        return f"{self.kind.value.lower()}:{origin}:{self.occurred_at.isoformat()}"


def _present[T](value: T | None) -> T:
    """Champ garanti par ``Notification.__post_init__`` pour la sorte du message."""
    if value is None:
        raise RuntimeError("notification incohérente")
    return value


def state_changed(service: str, state: ServiceState, at: datetime, *, clock_unqualified: bool = False) -> Notification:
    return Notification(
        kind=NotificationKind.STATE, occurred_at=at, service=service, state=state, clock_unqualified=clock_unqualified
    )


def entries_paused(origin: KillSwitchOrigin, at: datetime, *, at_start: bool = False) -> Notification:
    return Notification(
        kind=NotificationKind.PAUSE,
        occurred_at=at,
        level=KillSwitchLevel.PAUSE_ENTRIES,
        origin=origin,
        at_start=at_start,
    )


def trading_stopped(origin: KillSwitchOrigin, at: datetime, *, at_start: bool = False) -> Notification:
    return Notification(
        kind=NotificationKind.STOP,
        occurred_at=at,
        level=KillSwitchLevel.CLOSE_ALL_AND_LOCK,
        origin=origin,
        at_start=at_start,
    )


def entries_paused_origin_unread(at: datetime, *, at_start: bool = False) -> Notification:
    return Notification(
        kind=NotificationKind.PAUSE,
        occurred_at=at,
        level=KillSwitchLevel.PAUSE_ENTRIES,
        origin_unread=True,
        at_start=at_start,
    )


def trading_stopped_origin_unread(at: datetime, *, at_start: bool = False) -> Notification:
    return Notification(
        kind=NotificationKind.STOP,
        occurred_at=at,
        level=KillSwitchLevel.CLOSE_ALL_AND_LOCK,
        origin_unread=True,
        at_start=at_start,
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
    when = _when(n.occurred_at)
    if n.origin_unread:
        by, unread = "", f" ; {ORIGIN_UNREAD_LABEL}"
    else:
        by, unread = f" par {ORIGIN_LABELS[_present(n.origin)]}", ""
    if n.at_start:
        return _render_at_start(n, by, when)
    if n.kind is NotificationKind.PAUSE:
        return (
            f"Trader IA – Pause des entrées enclenchée{by} ({when}){unread}. "
            "Aucune nouvelle position ne sera ouverte. Les positions existantes ne sont pas fermées par cette pause."
        )
    # Une fermeture n'est confirmée que par la réconciliation avec le courtier, jamais par ce message.
    return (
        f"Trader IA – Arrêt d'urgence enclenché{by} ({when}){unread} : fermeture des positions "
        "demandée, non confirmée par ce message ; verrou posé. Réarmement par document signé seulement."
    )


def _render_at_start(n: Notification, by: str, when: str) -> str:
    """Pause ou arrêt déjà actif au démarrage du chien de garde. L'arrêt est une alerte critique : son texte commence
    par « ALERTE – » ; la pause, qui ne ferme rien, ne porte pas ce mot."""
    unread = f" ; {ORIGIN_UNREAD_LABEL}" if n.origin_unread else ""
    if n.kind is NotificationKind.PAUSE:
        return (
            f"Trader IA – Pause des entrées active au démarrage du chien de garde{by} (depuis {when}{unread}). "
            "Aucune nouvelle position ne sera ouverte. Les positions existantes ne sont pas fermées par cette pause."
        )
    return (
        f"ALERTE – Trader IA – Arrêt d'urgence actif au démarrage du chien de garde{by} (depuis {when}{unread}) : "
        "fermeture des positions demandée, non confirmée par ce message ; verrou posé. "
        "Réarmement par document signé seulement."
    )


__all__ = [
    "CLOCK_UNQUALIFIED_MARK",
    "ORIGIN_LABELS",
    "ORIGIN_UNREAD_LABEL",
    "SERVICE_NAME_PATTERN",
    "STATE_LABELS",
    "TELEGRAM_TEXT_LIMIT",
    "Notification",
    "NotificationKind",
    "ServiceState",
    "entries_paused",
    "entries_paused_origin_unread",
    "render",
    "state_changed",
    "trading_stopped",
    "trading_stopped_origin_unread",
]
