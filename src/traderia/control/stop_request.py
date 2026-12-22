"""Demande d'arrêt d'une session **simulée**, posée par une personne dans un fichier (ADR 0044).

L'existence du fichier vaut demande ; son contenu ne compte pas. Un fichier ou un dossier illisible vaut aussi demande :
dans le doute, la session s'arrête. Le fichier porte le nom de la session, qui ne sert qu'une fois : une demande
ancienne ne peut donc pas viser une session suivante. Rien ici ne l'efface.
"""

from __future__ import annotations

import re
from pathlib import Path

from traderia.config.simulation_session import SIMULATION_SESSION_PATTERN
from traderia.observability.logging import get_logger

_log = get_logger(__name__)


class StopRequest:
    def __init__(self, directory: Path, account_ref: str) -> None:
        if re.fullmatch(SIMULATION_SESSION_PATTERN, account_ref) is None:
            raise ValueError("demande d'arrêt : nom de session attendu, de sim-s01 à sim-s99")
        self._directory = directory
        self._path = directory / f"{account_ref}.stop"

    def asked(self) -> bool:
        try:
            self._path.stat()
        except FileNotFoundError:
            return not self._readable()
        except OSError as error:
            _log.error("stop_request.unreadable", error_type=type(error).__name__)
        return True

    def ask(self) -> None:
        """Une demande répétée ne change rien. Un dossier absent lève : rien n'a été demandé."""
        self._path.touch(exist_ok=True)

    def _readable(self) -> bool:
        try:
            found = self._directory.is_dir()
        except OSError:
            found = False
        if not found:
            _log.error("stop_request.directory_missing")
        return found


__all__ = ["StopRequest"]
