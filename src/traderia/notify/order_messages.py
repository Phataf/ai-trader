"""Gabarits des messages d'ordre (tâche 4.11, E1 à E5) et notificateur au journal.

Chaque message est rendu en texte brut français par un gabarit fixe, à partir d'un ``OrderEvent`` du noyau dont tous
les champs sont en liste fermée : aucun montant, aucun ticket, aucune identité de compte, aucun texte du courtier. La
référence affichée est celle du commentaire posé sur l'ordre (``tia:`` et douze caractères aléatoires), ce qui permet
au propriétaire de retrouver l'ordre dans le terminal.

Pour le premier ordre, les notifications passent par le journal et l'interface seulement (arbitrage Q3) :
``LogOrderNotifier`` est la sortie au journal. Telegram demande une autorisation distincte du propriétaire.
"""

from __future__ import annotations

from datetime import datetime
from typing import Final

from traderia.core.contracts.enums import CommandStatus, DataOrigin, TradingMode
from traderia.core.order_notices import CommandKind, OrderEvent, OrderEventKind, SettledBy
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

from .throttle import Deduplicator

COMMAND_KIND_LABELS: Final[dict[CommandKind, str]] = {
    CommandKind.ORDER: "Ordre",
    CommandKind.MANAGEMENT: "Commande de gestion",
}

MODE_LABELS: Final[dict[TradingMode, str]] = {
    TradingMode.DEMO: "démo",
    TradingMode.REAL: "réel",
}

ORIGIN_LABELS: Final[dict[DataOrigin, str]] = {
    DataOrigin.XM_DEMO: "XM démo",
    DataOrigin.XM_REAL: "XM réel",
    DataOrigin.SIMULATED: "simulée",
}
"""Provenances qu'un événement d'exécution peut porter. Une provenance simulée ne porte jamais l'étiquette XM."""

OUTCOME_LABELS: Final[dict[CommandStatus, str]] = {
    CommandStatus.SENT: "transmission constatée",
    CommandStatus.FILLED: "exécution complète",
    CommandStatus.PARTIALLY_FILLED: "exécution partielle",
    CommandStatus.REJECTED: "refus",
    CommandStatus.FAILED: "échec",
    CommandStatus.CANCELLED: "annulation",
    CommandStatus.EXPIRED: "expiration",
}
"""Noms des issues, sans accord à faire avec « ordre » ou « commande »."""

_SETTLED_BY: Final[dict[SettledBy, str]] = {
    SettledBy.BROKER_READ: "issue établie par relecture",
    SettledBy.OWNER_DECISION: "issue fixée par décision du propriétaire",
}

_NO_RESEND: Final = "aucun renvoi automatique"


def _when(at: datetime) -> str:
    return at.strftime("%Y-%m-%d %H:%M") + " UTC"


def render_order_event(event: OrderEvent) -> str:
    """Texte brut en français, issu d'un gabarit fixe ; une ligne."""
    e = event
    head = f"{COMMAND_KIND_LABELS[e.command_kind]} {e.reference}"
    ctx = f"({_when(e.occurred_at)} ; mode {MODE_LABELS[e.mode]}, provenance {ORIGIN_LABELS[e.data_origin]})"
    match e.kind:
        case OrderEventKind.TRANSMITTED:
            body = f"{head} : transmission au courtier {ctx} ; exécution non confirmée par ce message."
        case OrderEventKind.FILLED | OrderEventKind.PARTIALLY_FILLED:
            label = OUTCOME_LABELS[CommandStatus(e.kind.value)]
            body = f"{head} : {label} constatée par un rapport d'exécution {ctx}."
        case OrderEventKind.NOT_EXECUTED:
            code = "" if e.broker_retcode is None else f", code de retour {e.broker_retcode}"
            body = f"{head} : {OUTCOME_LABELS[_status(e)]}{code} {ctx} ; {_NO_RESEND}."
        case OrderEventKind.OUTCOME_UNKNOWN:
            body = f"{head} : issue incertaine {ctx} ; réconciliation en cours, {_NO_RESEND}."
        case OrderEventKind.OUTCOME_STILL_UNKNOWN:
            since = e.unknown_since if e.unknown_since is not None else e.occurred_at
            body = (
                f"Rappel – {head} : issue toujours incertaine depuis {_when(since)} {ctx} ; réconciliation en cours, "
                f"{_NO_RESEND} ; seule une relecture ou une décision du propriétaire la fixera."
            )
        case OrderEventKind.OUTCOME_SETTLED:
            settled_by = e.settled_by if e.settled_by is not None else SettledBy.BROKER_READ
            body = f"{head} : {_SETTLED_BY[settled_by]} : {OUTCOME_LABELS[_status(e)]} {ctx}."
        case OrderEventKind.STOP_VERIFIED:
            body = f"{head} : stop serveur vérifié par relecture de la position {ctx}."
        case OrderEventKind.STOP_UNVERIFIED:
            body = f"ALERTE – {head} : stop serveur non vérifié {ctx} ; aucune relecture n'a montré le stop demandé."
    return f"Trader IA – {body}"


def _status(event: OrderEvent) -> CommandStatus:
    """Statut garanti par ``OrderEvent.__post_init__`` pour une non-exécution ou une issue fixée."""
    if event.status is None:
        raise RuntimeError("événement d'ordre incohérent")
    return event.status


class LogOrderNotifier:
    """Sortie au journal des événements d'ordre : champs fermés et texte du gabarit, rien envoyé au dehors.

    Une même clé n'est journalisée qu'une fois par fenêtre de déduplication (900 s par défaut) : le rappel d'une issue
    incertaine ne revient donc pas plus souvent ; la répétition est notée sans son texte."""

    def __init__(self, clock: Clock, *, window_seconds: float = 900.0) -> None:
        self._dedup = Deduplicator(clock, window_seconds=window_seconds)

    def notify(self, event: OrderEvent) -> None:
        log = get_logger(__name__)
        if self._dedup.seen(event.dedup_key):
            log.info("notify.order_duplicate", kind=event.kind.value, reference=event.reference)
            return
        log.info(
            "notify.order",
            kind=event.kind.value,
            reference=event.reference,
            status=None if event.status is None else event.status.value,
            retcode=event.broker_retcode,
            settled_by=None if event.settled_by is None else event.settled_by.value,
            mode=event.mode.value,
            data_origin=event.data_origin.value,
            at=event.occurred_at.isoformat(),
            text=render_order_event(event),
        )
        self._dedup.record(event.dedup_key)


__all__ = [
    "COMMAND_KIND_LABELS",
    "MODE_LABELS",
    "ORIGIN_LABELS",
    "OUTCOME_LABELS",
    "LogOrderNotifier",
    "render_order_event",
]
