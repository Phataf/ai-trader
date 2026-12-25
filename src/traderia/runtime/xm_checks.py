"""Les contrôles d'entrée d'un compte XM, relus deux fois : avant de prendre une intention, puis juste avant l'envoi
(ADR 0058, § 8).

Un seul objet pour les deux moments, donné aux étapes de la boucle et à la passerelle
(``AccountGateway(entry_gate=…)``), que le répartiteur consulte. Deux listes tenues à part finiraient par diverger.

- **Tous exigés à la construction** (``EntryCheck``) : s'il en manque un, le service ne démarre pas.
- **Illisible vaut refus**, et n'empêche pas de lire les autres. Une base ou un terminal perdu interrompt la boucle ;
  pendant un envoi, le répartiteur en fait un refus, avant tout appel au courtier.
- **Aucune sortie ne passe par ici.**
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from enum import StrEnum

from traderia.observability.logging import get_logger

from .xm_failures import KNOWN, XmFailures

_log = get_logger(__name__)


class EntryCheck(StrEnum):
    """En plus des positions, du carnet et des issues inconnues, que la boucle connaît déjà."""

    LEASE = "LEASE"  # preuve du bail récente
    GATE = "GATE"  # arrêt d'urgence lu et non posé, gardien vivant et conforme (``EntryGate``)
    ALERT_PATH = "ALERT_PATH"  # la voie d'alerte vers le propriétaire
    PULSE = "PULSE"  # le signe de vie s'écrit, et le gardien l'a lu
    MANDATE = "MANDATE"  # signé, en vigueur, pour ce compte
    STRATEGY = "STRATEGY"  # admise par une décision signée
    MARKET = "MARKET"  # prix récent, heure du serveur confirmée
    REGISTER = "REGISTER"  # transactions écrites, registre à jour, aucun verrou de perte
    INTEGRITY = "INTEGRITY"
    SNAPSHOT = "SNAPSHOT"  # la photographie due est écrite : l'écran ne montre pas le compte d'avant


class EntryChecks:
    def __init__(
        self,
        checks: Mapping[EntryCheck, Callable[[], tuple[str, ...]]],
        *,
        account_ref: str,
        failures: XmFailures,
    ) -> None:
        missing = sorted(check.value for check in set(EntryCheck) - set(checks))
        if missing:
            raise ValueError("contrôle d'entrée absent : " + ", ".join(missing))
        self._checks = dict(checks)
        self._ref = account_ref
        self._failures = failures

    def __call__(self, account_ref: str) -> tuple[str, ...]:
        """Raisons de refuser une entrée, chacune précédée du nom de son contrôle ; vide si tous sont d'accord."""
        if account_ref != self._ref:
            return ("compte que ces contrôles ne tiennent pas",)
        return tuple(reason for check in EntryCheck for reason in self._read(check))

    def _read(self, check: EntryCheck) -> tuple[str, ...]:
        try:
            return tuple(f"{check.value}:{reason}" for reason in self._checks[check]())
        except KNOWN as error:
            self._failures.raise_if_interrupted(error)
            _log.error("xm_checks.unread", account_ref=self._ref, check=check.value, error_type=type(error).__name__)
            return (f"{check.value}:UNREAD",)


__all__ = ["EntryCheck", "EntryChecks"]
