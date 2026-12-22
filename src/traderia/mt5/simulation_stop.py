"""Arrêt d'urgence de la **simulation** : le mécanisme d'``KillSwitch``, avec son propre dossier (ADR 0044).

Journal, verrous et comptes sont ceux des sessions simulées. Rien n'est commun avec l'arrêt d'urgence du poste : un
arrêt posé ici ne touche ni le journal ni les verrous des comptes de démo XM, et l'inverse. Le numéro d'un verrou est
le numéro fictif de la session.

**Limite.** Aucun gardien ne lit ces verrous. ``CLOSE_ALL_AND_LOCK`` retient donc les entrées et ne ferme rien : pour
fermer les positions, il faut demander l'arrêt de la session.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Final

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from traderia.config.accounts import simulated_login
from traderia.control.kill_switch import JOURNAL_ERRORS, KillSwitch, RecordedStop, recorded_stops
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

from .guardian_bridge import GuardianFiles
from .guardian_locks import GuardianLocks

_log = get_logger(__name__)

SIMULATION_STATE: Final = Path("state/simulation")


def simulation_journal(directory: Path) -> Path:
    return directory / "kill_switch.jsonl"


def simulation_stops(directory: Path) -> tuple[RecordedStop, ...] | None:
    """Tout le journal, arrêts levés compris ; ``None``, avec une erreur au journal du service, s'il est illisible."""
    try:
        return recorded_stops(simulation_journal(directory))
    except JOURNAL_ERRORS as error:
        _log.error("simulation_stop.journal_unreadable", error_type=type(error).__name__)
        return None


def simulation_kill_switch(
    directory: Path, sessions: Iterable[str], public_keys: Mapping[str, Ed25519PublicKey], clock: Clock
) -> KillSwitch:
    """``GuardianFileError`` si le dossier n'existe pas ; ``ValueError`` pour un nom qui n'est pas une session."""
    files = {ref: GuardianFiles(directory, simulated_login(ref)) for ref in sessions}
    return KillSwitch(simulation_journal(directory), GuardianLocks(files, public_keys), clock)


__all__ = ["SIMULATION_STATE", "simulation_journal", "simulation_kill_switch", "simulation_stops"]
