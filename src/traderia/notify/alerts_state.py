"""Écrit le fichier que lit le contrôle d'entrée (``alerts_file``, ADR 0058, question 7), à partir du journal des
incidents. Il ne dit que l'état de Telegram : un courriel accepté n'y change rien. Le début d'une panne vient du
journal : un chien de garde relancé ne le remet jamais à zéro."""

from __future__ import annotations

from pathlib import Path

from traderia.core.contracts.enums import DataOrigin
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

from .alerts_file import AlertsFile, write_alerts_file
from .incidents import AlertJournal, ChannelName

_log = get_logger(__name__)


class AlertsState:
    def __init__(
        self, path: Path, journal: AlertJournal, *, account_ref: str, data_origin: DataOrigin, clock: Clock
    ) -> None:
        self._path, self._journal, self._clock = path, journal, clock
        self._ref, self._origin = account_ref, data_origin

    def write(self, *, log_read: bool) -> None:
        """Rien si le journal du service n'a pas pu se lire : l'ancien fichier vieillit et ferme les entrées. Un fichier
        impossible à écrire fait de même, et n'arrête jamais les alertes. Après un redémarrage, aucun message ne passe
        pour accepté tant que Telegram n'en a pas accepté un nouveau : les entrées restent fermées jusque-là."""
        if not log_read:
            return
        found = AlertsFile(
            account_ref=self._ref,
            data_origin=self._origin,
            checked_at=self._clock.now(),
            remote_accepted_at=(
                self._journal.accepted_at(ChannelName.TELEGRAM) if self._journal.proven(ChannelName.TELEGRAM) else None
            ),
            remote_failing_since=self._journal.remote_failing_since,
        )
        try:
            write_alerts_file(self._path, found)
        except OSError as error:
            _log.error("alerts_state.not_written", error_type=type(error).__name__)


__all__ = ["AlertsState"]
