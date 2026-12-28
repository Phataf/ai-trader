"""Ce qui se dit des canaux eux-mêmes : l'essai régulier, une panne, sa fin (ADR 0058, question 7)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Final

ENTRIES_CLOSE_AFTER: Final = timedelta(minutes=10)
"""Comme ``traderia.control.alerts_gate.FAILING_LIMIT``, que ce paquet n'importe pas. Un essai compare les deux."""

CHECK_TEXT: Final = "Trader IA – essai de la voie d'alerte. Rien à faire."
"""Les canaux le reconnaissent : sans son dans Telegram, titré « essai » dans le courriel."""
EMAIL_DOWN: Final = (
    "Trader IA – Le courriel de secours ne prend plus les messages. Tant que sa panne dure, rien ne remplace Telegram "
    "s'il tombe à son tour."
)
EMAIL_BACK: Final = "Trader IA – Le courriel de secours prend de nouveau les messages."
NOT_KEPT: Final = (
    "ALERTE – Trader IA – Le programme d'alerte n'arrive plus à enregistrer sur le poste. Vos alertes partent encore, "
    "mais un redémarrage les oublierait. Regardez la place libre sur le disque."
)
KEPT_AGAIN: Final = "Trader IA – Le programme d'alerte enregistre de nouveau sur le poste."


def telegram_outage(since: datetime, ended: datetime | None, now: datetime) -> str:
    """La panne de Telegram telle qu'elle est **au moment où le courriel part** : il a pu attendre des heures."""
    closing = since + ENTRIES_CLOSE_AFTER
    if ended is not None:
        stopped = "n'empêche plus" if ended >= closing else "n'a pas arrêté"
        return (
            f"Trader IA – Telegram accepte de nouveau les messages depuis {_at(ended)}. Il les refusait depuis "
            f"{_at(since)}. Cette panne {stopped} les entrées."
        )
    entries = (
        f"Si cela dure, le programme n'ouvre plus de position à partir de {_at(closing)}."
        if now < closing
        else f"Depuis {_at(closing)}, et tant que cela dure, le programme n'ouvre plus de position."
    )
    return (
        f"ALERTE – Trader IA – Telegram refuse les messages depuis {_at(since)}. {entries} Cette panne ne retient ni "
        "les fermetures ni les stops. Tant que cela dure, vos alertes passent par le courriel."
    )


def _at(moment: datetime) -> str:
    return f"{moment:%Y-%m-%d %H:%M} UTC"


__all__ = [
    "CHECK_TEXT",
    "EMAIL_BACK",
    "EMAIL_DOWN",
    "ENTRIES_CLOSE_AFTER",
    "KEPT_AGAIN",
    "NOT_KEPT",
    "telegram_outage",
]
