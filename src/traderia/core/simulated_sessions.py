"""Lecture des sessions du service de contrôle simulé, écrites dans le journal d'audit chaîné en quatre événements.

Copie de la lecture de ``traderia.control_service.simulated_session``, sans changer une règle, pour que l'interface
lise les sessions sans importer le service de contrôle. Ce module n'écrit rien et ne lit ni base ni fichier :
l'appelant lui donne des événements dont il a déjà vérifié le chaînage. Une session sans événement de fin n'a pas de
fin ; tout événement de session inconnu, incomplet ou hors d'ordre refuse la lecture entière.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Final

from traderia.core.contracts import AuditEvent

SESSION_ACTION_PREFIX: Final = "simulation_session."
STARTED: Final = SESSION_ACTION_PREFIX + "started"
STOP_REQUESTED: Final = SESSION_ACTION_PREFIX + "stop_requested"
ENDED: Final = SESSION_ACTION_PREFIX + "ended"
NOT_CONSTATED: Final = SESSION_ACTION_PREFIX + "not_constated"


class SessionJournalError(RuntimeError):
    """Le journal des sessions ne se lit pas : événement inconnu, incomplet ou incohérent."""


class EndKind(StrEnum):
    ORDINARY = "ORDINARY"
    ON_LIMIT = "ON_LIMIT"
    NOT_CONSTATED = "NOT_CONSTATED"


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionEnd:
    """``limits`` : règles du registre qui refusent une entrée à la fin ; ``limits_touched`` : règles touchées pendant
    la session, même levées depuis, ``None`` si elles ne sont pas connues. Un compte ``None`` n'a pas pu être lu."""

    kind: EndKind
    at: datetime
    limits: tuple[str, ...]
    limits_touched: tuple[str, ...] | None
    ledger_seq: int | None  # rang du dernier état du registre
    open_positions: int | None
    resting_orders: int | None
    unsettled_commands: int | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Session:
    account_ref: str
    started_at: datetime
    stop_requested_at: datetime | None
    closing: tuple[int, ...]  # positions ouvertes à la demande d'arrêt : la stratégie ne les a pas fermées
    end: SessionEnd | None


def read_sessions(events: Iterable[AuditEvent]) -> tuple[Session, ...]:
    """Sessions dans l'ordre de leur début. Tout événement de session inconnu, incomplet ou hors d'ordre refuse."""
    found: dict[str, Session] = {}
    for event in events:
        if not event.action.startswith(SESSION_ACTION_PREFIX):
            continue
        try:
            account_ref = str(event.payload["account_ref"])
            found[account_ref] = _after(found.get(account_ref), account_ref, event)
        except (KeyError, TypeError, ValueError):
            unreadable = True
        else:
            unreadable = False
        if unreadable:  # levée hors du bloc ``except`` : la cause, qui cite l'événement, n'est pas rattachée
            raise SessionJournalError(f"événement de session illisible (rang {event.seq})")
    return tuple(found.values())


def _after(known: Session | None, account_ref: str, event: AuditEvent) -> Session:
    if event.action == STARTED:
        if known is not None:
            raise SessionJournalError("une session a deux débuts")
        if not event.payload["key_id"]:
            raise ValueError("début sans clé nommée")
        return Session(
            account_ref=account_ref, started_at=event.occurred_at, stop_requested_at=None, closing=(), end=None
        )
    if known is None:
        raise SessionJournalError("événement d'une session jamais commencée")
    if event.action == STOP_REQUESTED:
        if known.end is not None or known.stop_requested_at is not None:
            raise SessionJournalError("arrêt demandé après la fin, ou deux fois")
        return replace(known, stop_requested_at=event.occurred_at, closing=_tickets(event.payload["positions"]))
    if event.action not in {ENDED, NOT_CONSTATED}:
        raise ValueError("événement inconnu")
    if known.end is not None and event.action == ENDED:
        raise SessionJournalError("une session a deux fins")
    return replace(known, end=_end(event))


def _tickets(value: object) -> tuple[int, ...]:
    if not isinstance(value, list) or any(type(ticket) is not int for ticket in value):
        raise ValueError("positions illisibles")
    return tuple(value)


def _end(event: AuditEvent) -> SessionEnd:
    payload = event.payload
    kind, limits = EndKind(str(payload["kind"])), payload["limits"]
    if not isinstance(limits, list) or (kind is EndKind.NOT_CONSTATED) != (event.action == NOT_CONSTATED):
        raise ValueError("fin illisible")
    return SessionEnd(
        kind=kind,
        at=event.occurred_at,
        limits=tuple(str(limit) for limit in limits),
        limits_touched=_touched(payload["limits_touched"]),
        ledger_seq=_count(payload["ledger_seq"]),
        open_positions=_count(payload["open_positions"]),
        resting_orders=_count(payload["resting_orders"]),
        unsettled_commands=_count(payload["unsettled_commands"]),
    )


def _touched(value: object) -> tuple[str, ...] | None:
    if value is None:
        return None
    if not isinstance(value, list) or any(type(rule) is not str for rule in value):
        raise ValueError("limites touchées illisibles")
    return tuple(value)


def _count(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int:
        raise ValueError("nombre illisible")
    return value


__all__ = [
    "ENDED",
    "NOT_CONSTATED",
    "SESSION_ACTION_PREFIX",
    "STARTED",
    "STOP_REQUESTED",
    "EndKind",
    "Session",
    "SessionEnd",
    "SessionJournalError",
    "read_sessions",
]
