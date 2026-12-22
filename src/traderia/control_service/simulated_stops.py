"""Arrêts d'urgence de la simulation, tels que le démarrage d'une session les juge.

Le mécanisme est celui de ``control.kill_switch`` : même journal chaîné, mêmes verrous, mais dans le dossier de la
simulation. Ce module ne lit rien, ne lève rien et n'engage rien ; l'appelant lui donne ce qu'il a lu.

- Un arrêt n'est levé que s'il l'est pour **chaque** compte qu'il nomme ; un arrêt sans compte vise tous les comptes, et
  se juge alors sur la session demandée.
- Un verrou présent sans arrêt actif au journal compte comme un arrêt non levé : quelqu'un l'a posé. C'est vrai du
  verrou de **toute** session lue, pas seulement de celle qui veut démarrer.
- Journal illisible, état inconnu d'une seule session, ou session demandée non lue : ``None``, qui refuse le démarrage.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Protocol

from traderia.control_service.simulated_session import EmergencyStop
from traderia.core.contracts import KillSwitchCommand, KillSwitchState
from traderia.core.contracts.enums import KillSwitchLevel


class JournaledStop(Protocol):
    @property
    def command(self) -> KillSwitchCommand: ...

    @property
    def lifted(self) -> frozenset[str]: ...


def emergency_stops(
    account_ref: str, *, recorded: Iterable[JournaledStop] | None, states: Mapping[str, KillSwitchState | None]
) -> tuple[EmergencyStop, ...] | None:
    """``recorded`` : tout le journal, ``None`` s'il est illisible ; ``states`` : ce que l'arrêt d'urgence dit de chaque
    session, ``None`` dans le doute."""
    if recorded is None or account_ref not in states:
        return None
    stops = [_stop(item, account_ref) for item in recorded]
    for ref, state in states.items():
        if state is None:
            return None
        if state.level is not KillSwitchLevel.NONE and not any(_explains(stop, ref) for stop in stops):
            stops.append(EmergencyStop(at=state.since, account_refs=(ref,), lifted=False))
    return tuple(stops)


def _explains(stop: EmergencyStop, account_ref: str) -> bool:
    """Arrêt encore actif qui vise ce compte : son verrou n'est alors pas un arrêt de plus."""
    return not stop.lifted and (not stop.account_refs or account_ref in stop.account_refs)


def _stop(item: JournaledStop, account_ref: str) -> EmergencyStop:
    named = item.command.account_refs
    return EmergencyStop(
        at=item.command.issued_at, account_refs=named, lifted=frozenset(named or (account_ref,)) <= item.lifted
    )


__all__ = ["emergency_stops"]
