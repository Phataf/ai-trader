"""Messages des notifications sortantes (jalon 1.9, AC1-19 ; alerte hors couverture).

Quatre sortes seulement : l'état d'un service, la pause des entrées, l'arrêt d'urgence, et l'alerte d'un compte hors
couverture (option (a) du propriétaire, accord provisoire : la session d'un tel compte est refusée en entier). Chaque
message est construit à partir de champs en liste fermée (énumérations du noyau, nom court de service, référence
interne de compte, nombres) et rendu par un gabarit fixe en français : aucun texte libre venu d'ailleurs, aucun
numéro de compte, aucun serveur, aucun montant, aucune commande. Le rendu est du texte brut, sans balisage, pour
qu'aucun caractère ne soit interprété par le canal.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final

from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin, MarginMode, ServiceState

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


ACCOUNT_REF_PATTERN: Final = re.compile(r"^[a-z0-9][a-z0-9\-]{2,39}$")
"""Référence interne d'un compte : même motif et mêmes bornes que ``AccountRef`` du noyau (3 à 40 caractères)."""

ACCOUNT_NUMBER_LIKE: Final = re.compile(r"\d{5,}")
"""Garde-fou : une référence qui contient cinq chiffres consécutifs ou plus pourrait être un numéro de compte ; elle
est refusée, pour qu'aucun numéro n'entre dans un message."""

OFF_COVERAGE_TEXT: Final = (
    "session refusée, aucun ordre, ni entrée ni sortie ; seul le stop serveur limite la perte, sans la garantir ; "
    "le gardien n'est ni chargé ni qualifié : il ne protège rien"
)
"""Texte fixe de l'alerte hors couverture, mot pour mot celui de la fonction de contrôle. Le test d'égalité avec la
constante du contrôle viendra quand ce module sera sur ``main`` ; ``notify`` ne l'importe pas."""


class NotificationKind(StrEnum):
    STATE = "STATE"
    PAUSE = "PAUSE"
    STOP = "STOP"
    OFF_COVERAGE = "OFF_COVERAGE"


class OffCoverageEpisode(StrEnum):
    """Moment d'un épisode hors couverture : début, rappel (toutes les 30 minutes), fin."""

    STARTED = "STARTED"
    REPEATED = "REPEATED"
    ENDED = "ENDED"


MARGIN_MODE_LABELS: Final[dict[MarginMode, str]] = {
    MarginMode.RETAIL_NETTING: "compensation",
    MarginMode.EXCHANGE: "bourse",
    MarginMode.RETAIL_HEDGING: "couverture",
    MarginMode.UNKNOWN: "illisible",
}
"""Libellés des modes de marge. Un mode inconnu et un mode non lu (``None``) s'affichent tous deux « illisible »."""

UNREADABLE_MODE_LABEL: Final = "illisible"
UNKNOWN_COUNT_LABEL: Final = "inconnu"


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
    account_ref: str | None = None  # référence interne du compte (alerte hors couverture), jamais son numéro
    episode: OffCoverageEpisode | None = None
    episode_started_at: datetime | None = None
    margin_mode: MarginMode | None = None  # None : mode non lu, affiché « illisible »
    open_positions: int | None = None  # None : inconnu, jamais zéro
    exits_due: int | None = None

    def __post_init__(self) -> None:
        if not _is_utc(self.occurred_at):
            raise ValueError("notification : heure UTC à fuseau explicite obligatoire")
        if self.kind is NotificationKind.OFF_COVERAGE:
            self._check_off_coverage()
            return
        if not self._no_off_coverage_field():
            raise ValueError(f"notification {self.kind.value} : aucun champ de l'alerte hors couverture")
        if self.kind is NotificationKind.STATE:
            self._check_state()
        else:
            self._check_kill_switch()

    def _no_off_coverage_field(self) -> bool:
        return (
            self.account_ref is None
            and self.episode is None
            and self.episode_started_at is None
            and self.margin_mode is None
            and self.open_positions is None
            and self.exits_due is None
        )

    def _check_off_coverage(self) -> None:
        if (
            self.service is not None
            or self.state is not None
            or self.level is not None
            or self.origin is not None
            or self.clock_unqualified
            or self.origin_unread
            or self.at_start
        ):
            raise ValueError("notification OFF_COVERAGE : champs de l'alerte hors couverture seulement")
        ref = self.account_ref
        if ref is None or not ACCOUNT_REF_PATTERN.fullmatch(ref):
            raise ValueError("notification OFF_COVERAGE : référence interne de compte invalide")
        if ACCOUNT_NUMBER_LIKE.search(ref):
            raise ValueError("notification OFF_COVERAGE : référence refusée, cinq chiffres consécutifs ou plus")
        if self.episode is None:
            raise ValueError("notification OFF_COVERAGE : moment de l'épisode obligatoire")
        hedging = self.margin_mode is MarginMode.RETAIL_HEDGING
        if self.episode is OffCoverageEpisode.ENDED and not hedging:
            raise ValueError("notification OFF_COVERAGE : la fin d'un épisode relit le mode couverture")
        if self.episode is not OffCoverageEpisode.ENDED and hedging:
            raise ValueError("notification OFF_COVERAGE : le mode couverture n'est pas hors couverture")
        for count in (self.open_positions, self.exits_due):
            if count is not None and (isinstance(count, bool) or not isinstance(count, int) or count < 0):
                raise ValueError("notification OFF_COVERAGE : nombre entier positif ou nul, ou inconnu")
        started = self.episode_started_at
        if started is None:
            raise ValueError("notification OFF_COVERAGE : début de l'épisode obligatoire")
        if not _is_utc(started):
            raise ValueError("notification OFF_COVERAGE : début de l'épisode en UTC à fuseau explicite")
        if self.episode is OffCoverageEpisode.STARTED and started != self.occurred_at:
            raise ValueError("notification OFF_COVERAGE : le début d'un épisode est son instant")
        if started > self.occurred_at:
            raise ValueError("notification OFF_COVERAGE : début de l'épisode postérieur au message")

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
        if self.kind is NotificationKind.OFF_COVERAGE:
            episode = _present(self.episode).value
            return f"off_coverage:{_present(self.account_ref)}:{episode}:{self.occurred_at.isoformat()}"
        origin = "ORIGIN_UNREAD" if self.origin_unread else _present(self.origin).value
        return f"{self.kind.value.lower()}:{origin}:{self.occurred_at.isoformat()}"


def _is_utc(at: datetime) -> bool:
    offset = at.utcoffset()
    return offset is not None and offset == timedelta(0)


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


def off_coverage_started(
    account_ref: str,
    margin_mode: MarginMode | None,
    at: datetime,
    *,
    open_positions: int | None,
    exits_due: int | None,
) -> Notification:
    return Notification(
        kind=NotificationKind.OFF_COVERAGE,
        occurred_at=at,
        account_ref=account_ref,
        episode=OffCoverageEpisode.STARTED,
        episode_started_at=at,
        margin_mode=margin_mode,
        open_positions=open_positions,
        exits_due=exits_due,
    )


def off_coverage_repeated(
    account_ref: str,
    margin_mode: MarginMode | None,
    at: datetime,
    *,
    episode_started_at: datetime,
    open_positions: int | None,
    exits_due: int | None,
) -> Notification:
    return Notification(
        kind=NotificationKind.OFF_COVERAGE,
        occurred_at=at,
        account_ref=account_ref,
        episode=OffCoverageEpisode.REPEATED,
        episode_started_at=episode_started_at,
        margin_mode=margin_mode,
        open_positions=open_positions,
        exits_due=exits_due,
    )


def off_coverage_ended(
    account_ref: str,
    at: datetime,
    *,
    episode_started_at: datetime,
    open_positions: int | None,
    exits_due: int | None,
) -> Notification:
    return Notification(
        kind=NotificationKind.OFF_COVERAGE,
        occurred_at=at,
        account_ref=account_ref,
        episode=OffCoverageEpisode.ENDED,
        episode_started_at=episode_started_at,
        margin_mode=MarginMode.RETAIL_HEDGING,
        open_positions=open_positions,
        exits_due=exits_due,
    )


def _when(at: datetime) -> str:
    return at.strftime("%Y-%m-%d %H:%M") + " UTC"


def _mode_label(mode: MarginMode | None) -> str:
    return UNREADABLE_MODE_LABEL if mode is None else MARGIN_MODE_LABELS[mode]


def _count(value: int | None) -> str:
    return UNKNOWN_COUNT_LABEL if value is None else str(value)


def _duration(delta: timedelta) -> str:
    minutes = int(delta.total_seconds()) // 60
    days, rest = divmod(minutes, 24 * 60)
    hours, mins = divmod(rest, 60)
    clock = f"{hours} h {mins:02d} min"
    return f"{days} j {clock}" if days else clock


def _render_off_coverage(n: Notification) -> str:
    """Alerte critique (« ALERTE – ») au début et à chaque rappel ; la fin porte le début et la durée de l'épisode,
    pour que le propriétaire l'apprenne en entier même si le début n'a pas été livré ; elle n'affirme rien sur la
    reprise."""
    ref = _present(n.account_ref)
    started = _present(n.episode_started_at)
    counts = f"Positions ouvertes : {_count(n.open_positions)} ; sorties dues : {_count(n.exits_due)}."
    mode = _mode_label(n.margin_mode)
    if n.episode is OffCoverageEpisode.STARTED:
        return (
            f"ALERTE – Trader IA – Compte {ref} hors couverture (mode : {mode}), constaté à {_when(n.occurred_at)} : "
            f"{OFF_COVERAGE_TEXT}. {counts}"
        )
    if n.episode is OffCoverageEpisode.REPEATED:
        return (
            f"ALERTE – Trader IA – Rappel : compte {ref} toujours hors couverture (mode : {mode}) depuis "
            f"{_when(started)} ({_when(n.occurred_at)}) : {OFF_COVERAGE_TEXT}. {counts}"
        )
    return (
        f"Trader IA – Compte {ref} : fin de l'épisode hors couverture (mode relu : couverture) à "
        f"{_when(n.occurred_at)} ; début {_when(started)}, durée {_duration(n.occurred_at - started)}. {counts}"
    )


def render(notification: Notification) -> str:
    """Texte brut en français, issu d'un gabarit fixe."""
    n = notification
    if n.kind is NotificationKind.STATE:
        state = STATE_LABELS[_present(n.state)]
        mark = f" {CLOCK_UNQUALIFIED_MARK}" if n.clock_unqualified else ""
        return f"Trader IA – état du service {_present(n.service)} : {state} ({_when(n.occurred_at)}){mark}."
    if n.kind is NotificationKind.OFF_COVERAGE:
        return _render_off_coverage(n)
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
    "ACCOUNT_NUMBER_LIKE",
    "ACCOUNT_REF_PATTERN",
    "CLOCK_UNQUALIFIED_MARK",
    "MARGIN_MODE_LABELS",
    "OFF_COVERAGE_TEXT",
    "ORIGIN_LABELS",
    "ORIGIN_UNREAD_LABEL",
    "SERVICE_NAME_PATTERN",
    "STATE_LABELS",
    "TELEGRAM_TEXT_LIMIT",
    "UNKNOWN_COUNT_LABEL",
    "UNREADABLE_MODE_LABEL",
    "Notification",
    "NotificationKind",
    "OffCoverageEpisode",
    "ServiceState",
    "entries_paused",
    "entries_paused_origin_unread",
    "off_coverage_ended",
    "off_coverage_repeated",
    "off_coverage_started",
    "render",
    "state_changed",
    "trading_stopped",
    "trading_stopped_origin_unread",
]
