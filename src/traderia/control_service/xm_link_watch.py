"""Terminal perdu, ou coupé du serveur : quand le propriétaire doit le savoir (ADR 0058, § 7).

``xm_connection.unproven`` est critique : depuis ``UNPROVEN_SECONDS``, aucune sortie ne part, et seul le stop du
courtier protège. La ligne se répète toutes les cinq minutes ; ``xm_connection.proven_again`` en dit la fin. Une coupure
plus courte ne dit rien ici.

Ce module n'interroge rien. ``runtime.xm_watched_account`` lui dit, à la fin de **chaque** passage, ce que le terminal a
déjà répondu.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

from traderia.control_service.repeated_alerts import RepeatedAlerts
from traderia.observability.logging import get_logger

UNPROVEN_SECONDS: Final = 120

_log = get_logger(__name__)


class LinkWatch:
    """Un seul fil. ``monotonic`` : l'horloge sans recul de la boucle."""

    def __init__(self, *, account_ref: str, monotonic: Callable[[], float]) -> None:
        self._ref = account_ref
        self._monotonic = monotonic
        self._alerts = RepeatedAlerts(monotonic)
        self._cut_since: float | None = None  # premier passage fini sans liaison ; une liaison vue l'efface

    def passed(self, *, proven: bool, other_account: bool) -> None:
        """Un passage vient de finir. ``proven`` : session vérifiée, et serveur relié à la dernière réponse.

        ``other_account`` : ce cas a déjà sa propre ligne, et plus rien ne repart."""
        if other_account:
            return
        if proven:
            self._cut_since = None
            if self._alerts.over("unproven"):
                _log.warning("xm_connection.proven_again", account_ref=self._ref)
            return
        now = self._monotonic()
        if self._cut_since is None:
            self._cut_since = now
        waited = now - self._cut_since
        if waited >= UNPROVEN_SECONDS and self._alerts.due("unproven"):
            _log.critical("xm_connection.unproven", account_ref=self._ref, waited_seconds=int(waited))


__all__ = ["UNPROVEN_SECONDS", "LinkWatch"]
