"""AC1-18 : au plus une modification par position toutes les N secondes, N lu dans la politique signée
(``modification_min_interval_seconds_per_position``, 10 s dans ``config/compliance.yaml``).

Une modification est un déplacement de stop (``MOVE_STOP``). Une fermeture, une réduction ou une annulation n'en est
pas une : la passerelle ne lit pour elles rien de ce module et ne prend jamais son verrou.

L'instant de la dernière modification se lit dans le journal des commandes : celui du dernier ``SENDING`` d'un
``MOVE_STOP`` du même compte et de la même position, sous tous ses numéros (``position_numbers``), quel que soit son
état ensuite (une issue inconnue compte donc depuis son envoi). Tout ce qui n'est pas une lecture sûre refuse :
intervalle absent, nul, négatif ou d'un autre type ; lecture impossible ; instant sans fuseau, d'un autre type ou
postérieur à l'horloge. Jamais d'autorisation par le seul passage du temps.

La passerelle lit la règle trois fois : avant la préparation ; sous le verrou de (compte, identifiant), juste avant
d'écrire ``SENDING``, pour que de deux modifications simultanées une seule passe ; après ``SENDING`` et avant tout
appel au courtier. Le verrou ne vaut que dans un processus : un connecteur par compte (ADR 0003).

Avant le journal durable (jalon 1.7.3), aucune lecture réelle n'existe : la passerelle n'est pas branchable, et une
lecture indisponible refuse tout déplacement.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Final
from uuid import UUID

import structlog

from traderia.core.contracts import ManagementCommand, RateLimitPolicy

_log = structlog.get_logger(__name__)

INTERVAL_FIELD: Final = "modification_min_interval_seconds_per_position"

type LastStopMove = Callable[[str, int, UUID], datetime | None]
"""``(account_ref, position_ticket, excluding)`` : instant du dernier ``SENDING`` d'un autre ``MOVE_STOP`` de la
position, ou ``None`` s'il n'y en a aucun. Une exception : lecture impossible."""


def modification_interval(policy: RateLimitPolicy | None) -> timedelta | None:
    """Intervalle lu dans la politique signée, ou ``None`` s'il n'est pas sûr : politique illisible, champ absent (le
    contrat mettrait sa valeur par défaut en silence), valeur nulle, négative ou qui n'est pas un entier."""
    if policy is None or INTERVAL_FIELD not in policy.model_fields_set:
        return None
    value = getattr(policy, INTERVAL_FIELD, None)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return timedelta(seconds=value)


class Modifications:
    """Intervalle, lecture de l'instant et verrous par (compte, position) d'une passerelle."""

    def __init__(self, *, interval: timedelta | None, last_stop_move: LastStopMove) -> None:
        self._interval = interval
        self._last_stop_move = last_stop_move
        self._locks: dict[tuple[str, int], threading.Lock] = {}
        self._guard = threading.Lock()

    def lock(self, account_ref: str, position: int) -> threading.Lock:
        """``position`` : l'identifiant, le même sous tous les tickets."""
        with self._guard:
            return self._locks.setdefault((account_ref, position), threading.Lock())

    def too_soon(self, command: ManagementCommand, now: datetime, numbers: frozenset[int] = frozenset()) -> str:
        """Motif de refus d'un déplacement de stop, vide s'il peut partir. Ne lève jamais : un doute est un refus.
        ``numbers`` : les autres numéros de la même position (``position_numbers``)."""
        interval = self._interval
        if interval is None:
            return "intervalle de modification illisible dans la politique signée"
        if command.position_ticket is None:
            return "position de la modification inconnue"
        for number in sorted(numbers | {command.position_ticket}):
            last, reason = self._last(command, number)
            if not reason and last is not None:
                reason = _judge(last, now, interval)
            if reason:
                return reason
        return ""

    def _last(self, command: ManagementCommand, ticket: int) -> tuple[datetime | None, str]:
        try:
            return self._last_stop_move(command.account_ref, ticket, command.command_id), ""
        except Exception as exc:  # lecture impossible : refus, jamais silencieux
            _log.warning("modification.last_unreadable", command_id=str(command.command_id), error=type(exc).__name__)
            return None, "instant de la dernière modification illisible"


def _judge(last: object, now: datetime, interval: timedelta) -> str:
    """Un instant sans fuseau, d'un autre type ou postérieur à l'horloge est incohérent : jamais un intervalle nul ou
    négatif pris pour une autorisation."""
    if not isinstance(last, datetime) or last.tzinfo is None or last > now:
        return "instant de la dernière modification incohérent"
    if now - last < interval:
        return f"modification de la même position il y a moins de {int(interval.total_seconds())} s"
    return ""
