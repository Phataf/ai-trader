"""Sessions du service de contrôle **simulé** : ce qu'est une fin, et ce qui interdit la session suivante.

Une session est un compte neuf ``sim-sNN``, donc des compteurs de perte à zéro. Un mandat signé d'avance suffit après
une fin ordinaire. Il ne suffit plus après :

- une fin **sur limite** : une règle du registre refuse toute nouvelle entrée, une fois les positions fermées ;
- un **arrêt d'urgence**, même levé depuis, quel que soit le compte simulé visé ;
- une fin **non constatée** : pas de fin écrite, quelque chose restait ouvert, ou la base dit autre chose.

La nouvelle décision du propriétaire est alors un mandat signé **et** enregistré après la plus récente de ces fins. Les
instants se comparent sans tolérance : une horloge qui recule refuse.

Ce module ne lit ni base, ni fichier, ni courtier : l'appelant lui donne les faits, et un fait absent refuse. Les
sessions s'écrivent dans le journal d'audit chaîné, en quatre événements, sans aucune migration."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Any, Final, Literal, Protocol

from traderia.config.simulation_session import SIMULATION_SESSION_PATTERN
from traderia.control.risk import rules
from traderia.core.contracts import AuditEvent, DataOrigin, LedgerEntry, Mandate, MandateLedgerState
from traderia.cycles.ledger_view import last_loss_at

_PREFIX: Final = "simulation_session."
STARTED: Final = _PREFIX + "started"
STOP_REQUESTED: Final = _PREFIX + "stop_requested"
ENDED: Final = _PREFIX + "ended"
NOT_CONSTATED: Final = _PREFIX + "not_constated"
REGISTER_RULES: Final = (
    rules.RULE_CAPITAL_FLOOR,
    rules.RULE_LOSS_BUDGET,
    rules.RULE_TRADES_PER_DAY,
    rules.RULE_LOSS_PAUSE,
    rules.RULE_OPEN_RISK,
)
GUARDIAN_NOT_ASKED: Final = "NOT_ASKED"  # courtier factice, aucun terminal : le contrôle du gardien n'est pas demandé


class SessionJournalError(RuntimeError):
    """Événements d'une session illisibles, ou dans un ordre impossible. Le message ne cite pas leur contenu."""


class EndKind(StrEnum):
    ORDINARY = "ORDINARY"
    ON_LIMIT = "ON_LIMIT"
    NOT_CONSTATED = "NOT_CONSTATED"


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionEnd:
    """``limits`` : règles du registre qui refusent une entrée à la fin ; elles seules décident du genre de la fin.
    ``limits_touched`` : toutes celles qui en ont refusé une pendant la session, levées depuis ou non ; ``None`` :
    inconnues. Un compte ``None`` n'a pas pu être lu."""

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


@dataclass(frozen=True, slots=True, kw_only=True)
class BaseFacts:
    """Ce que la base dit d'une session finie."""

    ledger_seq: int
    open_positions: int
    unsettled_commands: int


@dataclass(frozen=True, slots=True, kw_only=True)
class EmergencyStop:
    at: datetime
    account_refs: tuple[str, ...]  # vide : tous les comptes
    lifted: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class SignedMandate:
    mandate: Mandate
    signed_at: datetime
    received_at: datetime


# --- fin d'une session ------------------------------------------------------------------------------------------------


def register_limits(
    *, ledger: MandateLedgerState, mandate: Mandate, last_loss_at: datetime | None, now: datetime
) -> tuple[str, ...]:
    """Règles du registre qui refusent toute nouvelle entrée, telles que ``control.risk.rules`` les applique."""
    limits = mandate.limits
    checks = (
        rules.check_capital_floor(ledger=ledger, limits=limits),
        rules.check_loss_budget(ledger=ledger, budget=mandate.loss_budget),
        rules.check_trades_today(ledger=ledger, limits=limits),
        rules.check_loss_pause(ledger=ledger, limits=limits, last_loss_at=last_loss_at, now=now),
        rules.check_open_risk(ledger=ledger, limits=limits),
    )
    return tuple(check.rule_id for check in checks if not check.passed)


def limits_of_register(
    *, ledger: MandateLedgerState, mandate: Mandate, entries: Sequence[LedgerEntry], now: datetime
) -> tuple[str, ...]:
    """``register_limits``, où la dernière perte se lit dans les écritures du registre."""
    return register_limits(ledger=ledger, mandate=mandate, last_loss_at=last_loss_at(entries), now=now)


def end_of_session(
    *,
    at: datetime,
    limits: tuple[str, ...],
    limits_touched: tuple[str, ...] | None,
    ledger_seq: int | None,
    open_positions: int | None,
    resting_orders: int | None,
    unsettled_commands: int | None,
) -> SessionEnd:
    if ledger_seq is None or (open_positions, resting_orders, unsettled_commands) != (0, 0, 0):
        kind = EndKind.NOT_CONSTATED
    else:
        kind = EndKind.ON_LIMIT if limits else EndKind.ORDINARY
    if limits_touched is not None:  # une limite encore active a été touchée
        limits_touched = tuple(rule for rule in REGISTER_RULES if rule in {*limits_touched, *limits})
    return SessionEnd(
        kind=kind,
        at=at,
        limits=limits,
        limits_touched=limits_touched,
        ledger_seq=ledger_seq,
        open_positions=open_positions,
        resting_orders=resting_orders,
        unsettled_commands=unsettled_commands,
    )


# --- session suivante -------------------------------------------------------------------------------------------------


def to_constate(sessions: Iterable[Session], recorded: Mapping[str, BaseFacts]) -> tuple[str, ...]:
    """Comptes dont la fin manque, ou que la base contredit. Une fin déjà dite non constatée n'est pas redite."""
    return tuple(
        item.account_ref
        for item in sessions
        if item.end is None or (item.end.kind is not EndKind.NOT_CONSTATED and not _agrees(item, item.end, recorded))
    )


def _agrees(item: Session, end: SessionEnd, recorded: Mapping[str, BaseFacts]) -> bool:
    found = recorded.get(item.account_ref)
    return found is not None and (found.ledger_seq, found.open_positions, found.unsettled_commands) == (
        end.ledger_seq,
        end.open_positions,
        end.unsettled_commands,
    )


def start_refusals(
    account_ref: str,
    *,
    now: datetime,
    sessions: tuple[Session, ...],
    recorded: Mapping[str, BaseFacts],
    stops: tuple[EmergencyStop, ...] | None,
    mandate: SignedMandate | None,
    accounts_with_commands: frozenset[str],
) -> tuple[str, ...]:
    """Toutes les raisons de ne pas démarrer cette session ; vide si elle peut commencer. ``stops`` vaut ``None`` si le
    fichier de l'arrêt d'urgence de la simulation est absent ou illisible."""
    seen = stops or ()
    checks = (
        (any(item.account_ref == account_ref for item in sessions), "ce compte a déjà eu une session"),
        (account_ref in accounts_with_commands, "ce compte a déjà une commande signée"),
        (bool(to_constate(sessions, recorded)), "une session précédente n'a pas de fin constatée"),
        (stops is None, "arrêt d'urgence de la simulation absent ou illisible"),
        (any(_foreign(stop) for stop in seen), "arrêt d'urgence d'un autre fichier que celui de la simulation"),
        (any(not stop.lifted for stop in seen), f"arrêt d'urgence non levé : {_stopped(seen)}"),
        (_clock_went_back(now, sessions, seen, mandate), "heure antérieure à un fait déjà enregistré"),
    )
    refusals = tuple(reason for wrong, reason in checks if wrong)
    return refusals + _mandate_refusals(account_ref, now, mandate, _decisive_ends(sessions, seen))


def _stopped(stops: tuple[EmergencyStop, ...]) -> str:
    active = [stop.account_refs for stop in stops if not stop.lifted]
    return "toutes les sessions" if () in active else ", ".join(sorted({ref for refs in active for ref in refs}))


def _foreign(stop: EmergencyStop) -> bool:
    return any(re.fullmatch(SIMULATION_SESSION_PATTERN, ref) is None for ref in stop.account_refs)


def _clock_went_back(
    now: datetime, sessions: tuple[Session, ...], stops: tuple[EmergencyStop, ...], mandate: SignedMandate | None
) -> bool:
    known = [item.started_at for item in sessions]
    known += [item.stop_requested_at for item in sessions if item.stop_requested_at is not None]
    known += [item.end.at for item in sessions if item.end is not None]
    known += [stop.at for stop in stops]
    if mandate is not None:
        known += [mandate.signed_at, mandate.received_at]
    reversed_end = any(item.end is not None and item.end.at < item.started_at for item in sessions)
    return reversed_end or any(at > now for at in known)


def _decisive_ends(sessions: tuple[Session, ...], stops: tuple[EmergencyStop, ...]) -> tuple[datetime, ...]:
    """Instants après lesquels le propriétaire doit décider de nouveau."""
    ends = tuple(item.end.at for item in sessions if item.end is not None and item.end.kind is not EndKind.ORDINARY)
    return ends + tuple(stop.at for stop in stops)


def _mandate_refusals(
    account_ref: str, now: datetime, signed: SignedMandate | None, ends: tuple[datetime, ...]
) -> tuple[str, ...]:
    if signed is None:
        return ("aucun mandat signé pour cette session",)
    mandate = signed.mandate
    checks = (
        (mandate.account_refs != (account_ref,), "mandat d'une autre session"),
        (not mandate.valid_from <= now < mandate.valid_until, "mandat expiré ou pas encore valide"),
        (
            bool(ends) and not min(signed.signed_at, signed.received_at) > max(ends),
            "nouvelle décision nécessaire : mandat signé ou enregistré avant la dernière limite, le dernier arrêt "
            "d'urgence ou la dernière fin non constatée",
        ),
    )
    return tuple(reason for wrong, reason in checks if wrong)


# --- journal ----------------------------------------------------------------------------------------------------------


class AuditPort(Protocol):
    def record(
        self,
        category: Literal["SYSTEM"],
        action: str,
        *,
        subject_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> object: ...


class SessionJournal:
    """Les quatre événements d'une session. Aucun montant, aucune clé : l'identifiant de la clé seulement."""

    def __init__(self, audit: AuditPort) -> None:
        self._audit = audit

    def started(self, account_ref: str, *, key_id: str) -> None:
        self._record(STARTED, account_ref, {"key_id": key_id, "guardian": GUARDIAN_NOT_ASKED})

    def stop_requested(self, account_ref: str, *, positions: tuple[int, ...]) -> None:
        self._record(STOP_REQUESTED, account_ref, {"positions": list(positions)})

    def ended(self, account_ref: str, end: SessionEnd) -> None:
        """L'instant de la fin est celui de l'événement, donné par l'horloge du journal."""
        action = NOT_CONSTATED if end.kind is EndKind.NOT_CONSTATED else ENDED
        self._record(
            action,
            account_ref,
            {
                "kind": end.kind.value,
                "limits": list(end.limits),
                "limits_touched": None if end.limits_touched is None else list(end.limits_touched),
                "ledger_seq": end.ledger_seq,
                "open_positions": end.open_positions,
                "resting_orders": end.resting_orders,
                "unsettled_commands": end.unsettled_commands,
            },
        )

    def _record(self, action: str, account_ref: str, facts: Mapping[str, Any]) -> None:
        payload = {"account_ref": account_ref, "data_origin": DataOrigin.SIMULATED.value, **facts}
        self._audit.record("SYSTEM", action, subject_id=account_ref, payload=payload)


def read_sessions(events: Iterable[AuditEvent]) -> tuple[Session, ...]:
    """Sessions dans l'ordre de leur début. Tout événement de session inconnu, incomplet ou hors d'ordre refuse."""
    found: dict[str, Session] = {}
    for event in events:
        if not event.action.startswith(_PREFIX):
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
        limits_touched=_rules(payload["limits_touched"]),
        ledger_seq=_count(payload["ledger_seq"]),
        open_positions=_count(payload["open_positions"]),
        resting_orders=_count(payload["resting_orders"]),
        unsettled_commands=_count(payload["unsettled_commands"]),
    )


def _rules(value: object) -> tuple[str, ...] | None:
    if value is None:
        return None
    if not isinstance(value, list) or any(type(rule) is not str for rule in value):
        raise ValueError("règles illisibles")
    return tuple(value)


def _count(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int:
        raise ValueError("nombre illisible")
    return value


__all__ = [
    "REGISTER_RULES",
    "BaseFacts",
    "EmergencyStop",
    "EndKind",
    "Session",
    "SessionEnd",
    "SessionJournal",
    "SessionJournalError",
    "SignedMandate",
    "end_of_session",
    "limits_of_register",
    "read_sessions",
    "register_limits",
    "start_refusals",
    "to_constate",
]
