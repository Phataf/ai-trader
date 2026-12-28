"""Combien de messages partent, et quand (voie d'alerte durable, règle v8, § 2).

- Un incident **urgent** part seul et tout de suite, jamais retenu par un regroupement.
- Les autres : les premiers partent seuls ; ensuite, un résumé par période, qui en nomme quelques-uns au plus. Une
  période sans nouvel incident, et l'on revient aux messages seuls.

**Rien ne se perd** : un incident ne sort de la file que par ``accepted``, quand un canal a pris le message.
Un message refusé garde sa place, et n'empêche pas les autres de partir.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Final

ALONE: Final = 3
"""Messages seuls avant de regrouper. Valeur proposée, à accepter par le propriétaire."""
PERIOD: Final = timedelta(minutes=10)
"""Entre deux résumés. Valeur proposée, à accepter par le propriétaire."""
NAMED: Final = 12
"""Incidents nommés par un résumé, au plus."""
TEXT_LIMIT: Final = 3800
"""Sous la limite d'un message Telegram (4 096) : un résumé trop long nomme moins d'incidents."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Notice:
    """Une phrase pour le propriétaire. ``kind`` : ce qui la distingue des autres, jamais un texte lu au journal."""

    kind: str
    text: str
    urgent: bool


@dataclass(frozen=True, slots=True)
class Message:
    kinds: tuple[str, ...]
    text: str
    urgent: bool


@dataclass(slots=True)
class _Queue:
    notices: dict[str, Notice] = field(default_factory=dict)  # dans l'ordre d'arrivée
    not_before: dict[str, float] = field(default_factory=dict)

    def due(self, now: float) -> list[Notice]:
        return [one for one in self.notices.values() if self.not_before.get(one.kind, now) <= now]

    def drop(self, kind: str) -> None:
        self.notices.pop(kind, None)
        self.not_before.pop(kind, None)


class Grouping:
    def __init__(
        self,
        *,
        monotonic: Callable[[], float],
        alone: int = ALONE,
        period: timedelta = PERIOD,
        named: int = NAMED,
    ) -> None:
        if alone < 1 or named < 1 or period <= timedelta(0):
            raise ValueError("regroupement : valeurs strictement positives attendues")
        self._monotonic = monotonic
        self._limit, self._period, self._named = alone, period.total_seconds(), named
        self._urgent, self._others = _Queue(), _Queue()
        self._alone = 0
        self._last_new: float | None = None
        self._last_sent = 0.0

    def add(self, notice: Notice) -> None:
        """Un incident déjà en attente garde sa place ; seul son texte change."""
        now = self._monotonic()
        queue, other = (self._urgent, self._others) if notice.urgent else (self._others, self._urgent)
        other.drop(notice.kind)
        if notice.kind not in queue.notices and not notice.urgent:
            if not queue.notices and self._last_new is not None and now - self._last_new >= self._period:
                self._alone = 0
            self._last_new = now
        queue.notices[notice.kind] = notice

    def next(self) -> Message | None:
        """Le prochain message qui peut partir maintenant, ou ``None``. Ne change rien : seuls ``accepted`` et
        ``refused`` disent ce qu'il est devenu."""
        now = self._monotonic()
        for one in self._urgent.due(now):
            return Message((one.kind,), _cut(one.text), urgent=True)
        waiting = self._others.due(now)
        if not waiting:
            return None
        if self._alone < self._limit:
            return Message((waiting[0].kind,), _cut(waiting[0].text), urgent=False)
        if now - self._last_sent < self._period:
            return None
        return self._summary(waiting)

    def accepted(self, message: Message) -> None:
        queue = self._urgent if message.urgent else self._others
        for kind in message.kinds:
            queue.drop(kind)
        if not message.urgent:
            self._alone += 1
            self._last_sent = self._monotonic()

    def refused(self, message: Message, wait_seconds: float) -> None:
        """Les incidents nommés attendent ; les autres peuvent partir."""
        queue = self._urgent if message.urgent else self._others
        for kind in message.kinds:
            if kind in queue.notices:
                queue.not_before[kind] = self._monotonic() + wait_seconds

    def release(self) -> None:
        """Le canal remarche : ce qui attendait après un refus peut repartir."""
        for queue in (self._urgent, self._others):
            queue.not_before.clear()

    def _summary(self, waiting: list[Notice]) -> Message:
        chosen: list[Notice] = []
        size = 0
        for one in waiting[: self._named]:
            size += len(one.text) + 3
            if chosen and size > TEXT_LIMIT - 200:
                break
            chosen.append(one)
        if len(chosen) == 1:
            return Message((chosen[0].kind,), _cut(chosen[0].text), urgent=False)
        left = len(self._others.notices) - len(chosen)
        lines = [f"Trader IA – {len(chosen)} incidents, aucun urgent :", *(f"- {one.text}" for one in chosen)]
        if left:
            lines.append(f"{left} de plus dans le prochain résumé.")
        return Message(tuple(one.kind for one in chosen), _cut("\n".join(lines)), urgent=False)


def _cut(text: str) -> str:
    return text if len(text) <= TEXT_LIMIT else text[: TEXT_LIMIT - 1] + "…"


__all__ = ["ALONE", "NAMED", "PERIOD", "TEXT_LIMIT", "Grouping", "Message", "Notice"]
