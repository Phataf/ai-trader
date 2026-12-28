"""Lit les lignes ``exit_alert.*`` : les fermetures dues qui attendent (conception v4, § 5).

Une fermeture en retard ne finit que sur sa preuve (``cleared``) : partie n'est pas exécutée. Un carnet illisible ne
finit rien. Le silence du service est lui-même une alerte, même après une demande d'arrêt : la boucle ferme encore
des positions à ce moment-là. Seule la ligne de fin (``xm_loop.ended``) suspend cette surveillance. Elle reprend à la
première ligne qui montre un service relancé, même s'il se fige avant son premier passage."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from .incidents import Nature
from .log_tail import LogTail

SILENT_AFTER_SECONDS: Final = 180.0
UNREAD_LINES: Final = 2
_PREFIX: Final = "exit_alert."
_ENDED: Final = "xm_loop.ended"
_FLAT: Final = "FLAT"
_POSITIONS_LEFT: Final = "POSITIONS_LEFT"
_BACK: Final = ("xm_service.starting", "xm_service.started", "xm_loop.state")
_CAUSES: Final[Mapping[str, str]] = {
    "BASE_SLOW": "la base répond lentement",
    "BASE_DOWN": "la base est coupée",
    "BROKER_DOWN": "le courtier ne répond pas",
    "MARKET_CLOSED": "le marché est fermé",
    "NO_PRICE": "aucun prix sûr",
    "QUOTA_BUSY": "le quota de requêtes est occupé",
    "PREVIOUS_UNSETTLED": "une fermeture est déjà partie, son issue reste inconnue",
}
_TEXTS: Final[Mapping[Nature, str]] = {
    Nature.EXITS_NOT_DECIDED: "Le service ne décide plus toutes les fermetures. Des fermetures peuvent attendre.",
    Nature.BOOK_UNREAD: (
        "Le carnet des fermetures ne se lit pas : aucune fermeture ni aucune annulation n'est envoyée. Regardez vos "
        "positions et vos ordres en attente."
    ),
    Nature.SERVICE_SILENT: "Le service ne donne plus de nouvelles. Aucune fermeture n'est assurée.",
    Nature.STOPPED_WITH_POSITIONS: (
        "Le service s'est arrêté comme demandé. Des positions restent ouvertes : seul leur stop chez le courtier les "
        "protège."
    ),
}


@dataclass(frozen=True, slots=True)
class ExitIncident:
    nature: Nature
    cause: str | None = None

    @property
    def urgent(self) -> bool:
        return self.nature is not Nature.STOPPED_WITH_POSITIONS  # l'arrêt était voulu

    def text(self) -> str:
        if self.nature is not Nature.EXIT_WAITING:
            return f"{'ALERTE – ' if self.urgent else ''}Trader IA – {_TEXTS[self.nature]}"
        why = _CAUSES.get(self.cause or "", "cause non précisée")
        return f"ALERTE – Trader IA – Une fermeture due attend depuis plus d'une minute : {why}. Regardez la position."


class ExitAlertReader:
    def __init__(self, path: Path, *, account_ref: str, monotonic: Callable[[], float]) -> None:
        self._ref, self._monotonic = account_ref, monotonic
        self._tail = LogTail(path)
        self._late: dict[tuple[object, object], ExitIncident] = {}
        self._others: dict[Nature, ExitIncident] = {}
        self._unread = 0
        self._heard_at: float | None = monotonic()  # ``None`` : arrêt demandé et fini, le silence est normal

    def open(self) -> tuple[ExitIncident, ...]:
        return (*self._late.values(), *self._others.values())

    def read(self) -> None:
        """Lève ``OSError`` si le journal ne se lit pas."""
        for line in self._tail.lines():
            fields = _object(line.data)
            if fields is None or fields.get("account_ref") != self._ref:
                continue
            event = fields.get("event")
            if not isinstance(event, str):
                continue
            if event == _ENDED:
                self._ended(fields.get("kind"))
            elif event in _BACK:
                self._back()
            elif event.startswith(_PREFIX):
                self._line(event.removeprefix(_PREFIX), fields)
        if self._heard_at is not None and self._monotonic() - self._heard_at >= SILENT_AFTER_SECONDS:
            self._raise(Nature.SERVICE_SILENT)

    def _ended(self, kind: object) -> None:
        """Une sorte inconnue ne suspend rien. Une fin ne ferme aucun incident : une fermeture en retard le reste."""
        if kind not in (_FLAT, _POSITIONS_LEFT):
            return
        self._heard_at = None
        if kind == _POSITIONS_LEFT:
            self._raise(Nature.STOPPED_WITH_POSITIONS)

    def _back(self) -> None:
        """Le service est relancé. Pendant qu'il tourne, ces lignes ne prouvent pas que les fermetures sont suivies."""
        self._others.pop(Nature.STOPPED_WITH_POSITIONS, None)
        if self._heard_at is None:
            self._heard_at = self._monotonic()

    def _line(self, event: str, fields: Mapping[str, Any]) -> None:
        key = (str(fields.get("position_ticket")), str(fields.get("due_since")))
        if event == "overdue":
            cause = fields.get("cause")
            self._late[key] = ExitIncident(Nature.EXIT_WAITING, cause if isinstance(cause, str) else None)
        elif event == "cleared":
            self._late.pop(key, None)
        elif event == "watching":
            self._watching(fields)

    def _watching(self, fields: Mapping[str, Any]) -> None:
        """Seul un vrai ``True`` rassure : un champ absent ou mal écrit ne prouve rien."""
        self._back()
        self._heard_at = self._monotonic()
        self._others.pop(Nature.SERVICE_SILENT, None)
        read, decided = fields.get("book_read") is True, fields.get("exits_decided") is True
        self._unread = 0 if read else self._unread + 1
        if not decided:
            self._raise(Nature.EXITS_NOT_DECIDED)
        if self._unread >= UNREAD_LINES:
            self._raise(Nature.BOOK_UNREAD)
        if read and decided and fields.get("overdue_count") == 0:
            self._others.clear()

    def _raise(self, nature: Nature) -> None:
        self._others.setdefault(nature, ExitIncident(nature))


def _object(data: bytes) -> dict[str, Any] | None:
    try:
        found = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


__all__ = ["SILENT_AFTER_SECONDS", "ExitAlertReader", "ExitIncident"]
