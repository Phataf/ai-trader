"""Un compte dont les entrées attendent une issue que rien ne prouve : le dire, le répéter, et en dire la fin.

Une commande sans issue prouvée, quelle qu'elle soit, retient toutes les entrées de son compte, parfois sans fin : par
exemple une fermeture envoyée juste après celle du gardien ou du stop (ADR 0048, amendement 2, partie B). L'alerte de la
sortie s'arrête dès que la position a disparu. Sans cette ligne, le compte resterait muet et sans entrée.

- **Une minute d'attente d'abord** : une réponse seulement en retard se prouve avant. Elle recommence après un
  redémarrage ; les commandes, elles, se relisent au journal.
- **La fin est celle du blocage**, jamais celle de la position : elle se dit quand une relecture entière ne trouve plus
  aucune commande sans issue. Une relecture en échec ne prouve rien, et ne finit rien.
- **Aucun numéro de position dans la ligne** : seulement combien de commandes, et de quelle sorte. Une commande relue
  mais encore retenue par le registre peut porter la sorte ``NOT_READ``.

La même règle sert aux entrées exécutées dont le numéro d'ordre manque : elles retiennent aussi le compte sans limite de
durée (``held`` et ``over`` donnent alors leurs propres noms de lignes).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from datetime import timedelta
from typing import Final

from traderia.observability.logging import get_logger

from .repeated_alerts import RepeatedAlerts

WAIT: Final = timedelta(minutes=1)
HELD: Final = "unproven_outcomes.entries_held"
OVER: Final = "unproven_outcomes.over"
NUMBERLESS_HELD: Final = "missing_numbers.entries_held"
NUMBERLESS_OVER: Final = "missing_numbers.over"
_EFFECT: Final = "plus aucune entrée sur ce compte ; une fermeture sans réponse retient la suivante sur sa position"

_log = get_logger(__name__)


class UnprovenOutcomes:
    """Un seul fil, un seul compte. ``monotonic`` : une horloge sans recul."""

    def __init__(self, *, account_ref: str, monotonic: Callable[[], float], held: str = HELD, over: str = OVER) -> None:
        self._ref = account_ref
        self._names = held, over
        self._monotonic = monotonic
        self._alerts = RepeatedAlerts(monotonic)
        self._kinds: Counter[str] = Counter()
        self._since: float | None = None

    def read(self, kinds: Iterable[str]) -> None:
        """Après une relecture entière seulement. ``kinds`` : la sorte de chaque commande encore sans issue."""
        self._kinds = Counter(kinds)
        if self._kinds:
            self._since = self._monotonic() if self._since is None else self._since
            return
        since, self._since = self._since, None
        held, over = self._names
        if self._alerts.over(held) and since is not None:
            _log.info(over, account_ref=self._ref, held_seconds=self._seconds(since))

    def tell(self) -> None:
        """À la fin de chaque passage, base ou terminal perdu compris."""
        since = self._since
        if since is None or self._monotonic() - since < WAIT.total_seconds():
            return
        held, _ = self._names
        if self._alerts.due(held):
            _log.critical(
                held,
                account_ref=self._ref,
                held_seconds=self._seconds(since),
                commands=self._kinds.total(),
                kinds=dict(sorted(self._kinds.items())),
                effect=_EFFECT,
            )

    def _seconds(self, since: float) -> int:
        return int(self._monotonic() - since)


__all__ = ["HELD", "NUMBERLESS_HELD", "NUMBERLESS_OVER", "OVER", "WAIT", "UnprovenOutcomes"]
