"""Un mandat signé qui permet plus de positions que le plafond du compte n'est jamais changé en silence.

Le propriétaire a fixé à six les positions et les ordres en attente d'un compte, comptés ensemble (2026-12-27). Le
moteur de risque les compte à chaque entrée (``control.risk.rules.check_positions``). Ici, le mandat lui-même : au-delà
du plafond, **aucune entrée ne part**, une ligne critique le nomme avec son nombre, et les fermetures ne changent pas.
La même règle vaut au démarrage et pour un mandat arrivé en route.

- **La fin se lit** : un mandat relu, et sous le plafond. Une lecture en échec, aucun mandat ou deux mandats pour le
  compte ne prouvent pas que la cause a disparu ; les entrées sont alors déjà fermées pour cette autre raison.
- **La fin s'écrit aussi une fois après chaque démarrage**, au premier mandat relu sous le plafond : le service
  d'avant a peut-être dit l'alerte, et celui-ci n'en sait rien. Une fin sans alerte ne dit rien au propriétaire.
- Un seul fil. Rien ne se lit ici : l'appelant donne le mandat qu'il vient de relire.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

from traderia.core.contracts import Mandate
from traderia.observability.logging import get_logger

from .repeated_alerts import RepeatedAlerts

_log = get_logger(__name__)
_ABOVE: Final = "position_ceiling.mandate_above"


class PositionCeiling:
    def __init__(self, account_ref: str, *, ceiling: int, monotonic: Callable[[], float]) -> None:
        """``ceiling`` : celui des réglages du risque, que le moteur applique (``RiskSettings``)."""
        self._ref, self._ceiling = account_ref, ceiling
        self._alerts = RepeatedAlerts(monotonic)
        self._above: Mandate | None = None
        self._ended = False  # la fin est-elle écrite, depuis le démarrage ou la dernière alerte ?

    def judge(self, mandate: Mandate | None) -> None:
        """Après chaque lecture du mandat. ``None`` : aucun, plusieurs, ou illisible ; rien n'est alors prouvé."""
        if mandate is None:
            return
        name = {"account_ref": self._ref, "mandate_id": mandate.mandate_id, "mandate_version": mandate.version}
        allowed = mandate.limits.max_positions
        if allowed <= self._ceiling:
            self._above = None
            if not self._ended:
                self._alerts.over(_ABOVE)
                self._ended = True
                _log.info("position_ceiling.mandate_within", **name)
            return
        self._ended = False
        self._above = mandate
        if self._alerts.due(_ABOVE, (mandate.mandate_id, mandate.version, allowed)):
            _log.critical(_ABOVE, **name, mandate_positions=allowed, ceiling=self._ceiling)

    def doubts(self) -> tuple[str, ...]:
        """Pour les contrôles d'entrée ; vide : le dernier mandat lu respecte le plafond."""
        if self._above is None:
            return ()
        return (f"mandat à {self._above.limits.max_positions} positions, {self._ceiling} au plus par compte",)


__all__ = ["PositionCeiling"]
