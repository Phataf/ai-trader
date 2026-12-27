"""Dernier mandat signé qui cite un compte XM, même expiré, pour les fermetures qu'il exige (ADR 0058, question 3).

Même choix et mêmes échecs connus que pour un compte simulé (``signed_mandate``) : un seul mandat cite le compte, sinon
rien. Il se relit à **chaque passage** : un mandat remplacé ou retiré compte sans redémarrage.

Illisible, il ne vaut plus : les sorties qui en dépendent ne se décident pas, celles déjà dues partent, et les entrées
se ferment. **Aucune autre alerte ne le dirait** : la ligne est donc critique, dite aussitôt puis toutes les cinq
minutes, et sa fin est écrite. Une base perdue interrompt le passage, comme partout.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

from traderia.control_service.mandate_facts import register_mandate_for_account
from traderia.control_service.repeated_alerts import RepeatedAlerts
from traderia.core.contracts import Mandate
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

from .control_facts import LastSignedMandates
from .signed_mandate import KNOWN_READ_ERRORS
from .xm_failures import XmFailures

_log = get_logger(__name__)
_UNREAD: Final = "xm_mandate.unread"


class XmLastMandate:
    def __init__(
        self,
        registry: LastSignedMandates,
        *,
        account_ref: str,
        clock: Clock,
        failures: XmFailures,
        monotonic: Callable[[], float],
    ) -> None:
        self._registry = registry
        self._ref = account_ref
        self._clock = clock
        self._failures = failures
        self._alerts = RepeatedAlerts(monotonic)
        self._current: Mandate | None = None
        self._last_read: Mandate | None = None

    def read(self) -> bool:
        """``False`` : illisible. Un compte sans mandat, ou avec deux, se lit très bien : ``current`` dit ``None``."""
        self._current = None
        try:
            signed = self._registry.last_signed_entries(self._clock.now())
        except KNOWN_READ_ERRORS as error:
            self._failures.raise_if_interrupted(error)
            if self._alerts.due(_UNREAD, type(error)):
                _log.critical(_UNREAD, account_ref=self._ref, error_type=type(error).__name__)
            return False
        if self._alerts.over(_UNREAD):
            _log.info("xm_mandate.read_again", account_ref=self._ref)
        chosen = register_mandate_for_account(signed, self._ref)
        self._current = self._last_read = None if chosen is None else chosen.mandate
        return True

    def current(self) -> Mandate | None:
        """Celui de la dernière lecture, pour ``MandateExits``."""
        return self._current

    def last_read(self) -> Mandate | None:
        """Celui de la dernière lecture **réussie** : base coupée, rien ne se relit. Il ne décide aucune fermeture ; il
        dit seulement combien de temps une coupure peut durer."""
        return self._last_read


__all__ = ["XmLastMandate"]
