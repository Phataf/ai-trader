"""Sessions du service de contrôle simulé, lues dans le journal ``services.audit`` d'une base ``SIMULATION``.

Aucune requête de plus : le flux vient de la lecture qui vérifie déjà les journaux chaînés. Les deux chaînages sont
recalculés, celui des lignes puis celui des événements, comme le service le fait avant de relire ses sessions. Au
moindre écart, aucune session, avec la raison : jamais une session finie par défaut.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Final

from pydantic import ValidationError

from traderia.api import read as r
from traderia.api.chains import verify_chain
from traderia.api.schemas import (
    Availability,
    ChainState,
    ResponseMeta,
    ServiceSessionsResponse,
    ServiceSessionView,
    SessionJournalProblem,
    Source,
)
from traderia.core.contracts import AuditEvent, DataOrigin
from traderia.core.signing import chain_hash
from traderia.core.simulated_sessions import (
    SESSION_ACTION_PREFIX,
    EndKind,
    Session,
    SessionJournalError,
    read_sessions,
)

_STREAM: Final = "services.audit"
_SOURCE: Final = Source(name="tia.audit_events", data_origin=DataOrigin.SIMULATED)
_ACCOUNT: Final = re.compile(r"sim-s(0[1-9]|[1-9][0-9])")
_RULE: Final = re.compile(r"[a-z][a-z0-9_.]{2,60}")
_CHAIN_PROBLEMS: Final = {
    ChainState.BROKEN: SessionJournalProblem.BROKEN,
    ChainState.TOO_LONG: SessionJournalProblem.TOO_LONG,
    ChainState.WITHHELD: SessionJournalProblem.WITHHELD,
}


class _RefusedError(Exception):
    def __init__(self, problem: SessionJournalProblem) -> None:
        super().__init__(problem.value)
        self.problem = problem


def unread_sessions(
    meta: ResponseMeta, availability: Availability, problem: SessionJournalProblem | None = None
) -> ServiceSessionsResponse:
    return ServiceSessionsResponse(meta=meta, availability=availability, source=_SOURCE, problem=problem, sessions=())


def _events(stream: r.ChainStream) -> list[AuditEvent]:
    """Événements d'un flux complet et vérifié, ou ``_RefusedError``."""
    if stream.rows is None:
        raise _RefusedError(SessionJournalProblem.TOO_LONG)
    state = verify_chain(stream.rows, stream.count)
    if state is not ChainState.VERIFIED:
        raise _RefusedError(_CHAIN_PROBLEMS[state])
    events: list[AuditEvent] = []
    previous = "0" * 64
    for row in stream.rows:
        try:
            event = AuditEvent.model_validate(json.loads(row.body_json or ""))
        except (ValueError, ValidationError):
            raise _RefusedError(SessionJournalProblem.UNREADABLE) from None
        if event.seq != len(events) or event.prev_hash != previous or event.hash != chain_hash(event):
            raise _RefusedError(SessionJournalProblem.BROKEN)
        events.append(event)
        previous = event.hash
    return events


def verified_audit_events(streams: Sequence[r.ChainStream]) -> list[AuditEvent] | None:
    """Événements de ``services.audit``, chaînage vérifié ; ``None`` au moindre écart : rien n'est démontré."""
    audit = [item for item in streams if item.table == "audit_events" and item.stream == _STREAM]
    try:
        return [event for stream in audit for event in _events(stream)]
    except _RefusedError:
        return None


def _rules(value: object) -> bool:
    return isinstance(value, list) and all(
        isinstance(rule, str) and _RULE.fullmatch(rule) is not None for rule in value
    )


def _expected(event: AuditEvent) -> bool:
    """Ce que le service écrit toujours avec un événement de session ; autre chose n'est pas lu."""
    account = event.payload.get("account_ref")
    touched = event.payload.get("limits_touched")
    return (
        event.category == "SYSTEM"
        and event.payload.get("data_origin") == DataOrigin.SIMULATED.value
        and isinstance(account, str)
        and _ACCOUNT.fullmatch(account) is not None
        and event.subject_id == account
        and _rules(event.payload.get("limits", []))
        and (touched is None or _rules(touched))
    )


def _sessions(events: Sequence[AuditEvent]) -> tuple[Session, ...]:
    if not all(_expected(event) for event in events if event.action.startswith(SESSION_ACTION_PREFIX)):
        raise _RefusedError(SessionJournalProblem.UNREADABLE)
    try:
        return read_sessions(events)
    except SessionJournalError:
        raise _RefusedError(SessionJournalProblem.UNREADABLE) from None


def _view(session: Session) -> ServiceSessionView:
    end = session.end
    unread = end is not None and not end.limits and (end.kind is EndKind.NOT_CONSTATED or end.ledger_seq is None)
    limits = None if end is None or unread else end.limits
    return ServiceSessionView(
        account_ref=session.account_ref,
        started_at=session.started_at,
        stop_requested_at=session.stop_requested_at,
        ended_at=None if end is None else end.at,
        end_kind=None if end is None else end.kind,
        limits=limits,
        limits_touched=None if end is None else end.limits_touched,
    )


def verified_sessions(streams: Sequence[r.ChainStream]) -> tuple[Session, ...] | None:
    """Sessions du journal vérifié ; ``None`` au moindre écart : aucune position n'est alors confirmée."""
    events = verified_audit_events(streams)
    if events is None:
        return None
    try:
        return _sessions(events)
    except _RefusedError:
        return None


def service_sessions_response(meta: ResponseMeta, streams: Sequence[r.ChainStream]) -> ServiceSessionsResponse:
    audit = [item for item in streams if item.table == "audit_events" and item.stream == _STREAM]
    try:
        sessions = _sessions([event for stream in audit for event in _events(stream)])
    except _RefusedError as refused:
        return unread_sessions(meta, Availability.UNKNOWN, refused.problem)
    return ServiceSessionsResponse(
        meta=meta,
        availability=Availability.AVAILABLE,
        source=_SOURCE,
        sessions=tuple(_view(session) for session in sessions),
    )


__all__ = ["service_sessions_response", "unread_sessions", "verified_audit_events", "verified_sessions"]
