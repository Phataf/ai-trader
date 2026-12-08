"""Assemblage des réponses de l'API à partir des lectures brutes et de l'horloge injectée (jalon 4.2).

Fonctions pures autour d'un ``ReadRepository`` : aucune n'invente une valeur. Une lecture qui échoue donne
``UNAVAILABLE``, un objet absent ``NOT_DEPLOYED``, une mesure trop ancienne ``STALE``, un état non reconnu
``UNKNOWN`` ; seul un état reconnu, lu et frais est ``AVAILABLE``. Les décisions de fraîcheur se prennent sur
l'horloge injectée, jamais sur ``now()`` de la base.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

from traderia.api import read as r
from traderia.api.accounts import DeclaredAccounts
from traderia.api.schemas import (
    AccountSnapshotView,
    AccountsResponse,
    AccountView,
    Availability,
    ChainState,
    ChainView,
    DeclaredAccount,
    EnvironmentResponse,
    EnvironmentView,
    IntegrityResponse,
    KillSwitchView,
    QueuesView,
    QueueView,
    ReportedStatus,
    ResponseMeta,
    ServerClockView,
    ServicesResponse,
    ServiceView,
    Source,
)
from traderia.core.contracts.enums import DataOrigin
from traderia.core.ports import Clock
from traderia.core.provenance import EnvironmentKind
from traderia.core.signing import CanonicalizationError
from traderia.observability.logging import get_logger
from traderia.storage.chained_log import GENESIS, record_hash
from traderia.storage.db.roles import ALL_SERVICE_ROLES, QUEUES

log = get_logger("traderia.api")

# Services attendus : tous les comptes de service sauf l'interface elle-même.
# Tous les comptes de service, passerelle de modèles (0008) comprise : un service absent se lit « non déployé ».
EXPECTED_SERVICES: Final = tuple(role for role in ALL_SERVICE_ROLES if role != "tia_ui")
_RUNNING: Final = frozenset({"running", "ok", "up", "ready"})
_DEGRADED: Final = frozenset({"degraded", "warning"})
_STOPPED: Final = frozenset({"stopped", "stopping", "down", "failed"})
FUTURE_TOLERANCE: Final = timedelta(seconds=60)
_DECIMAL_CHARS: Final = frozenset("-0123456789.")


@dataclass(frozen=True, slots=True)
class Freshness:
    service_stale_after_seconds: int = 120
    snapshot_stale_after_seconds: int = 300


@dataclass(frozen=True, slots=True)
class Read[T]:
    """Résultat d'une lecture : la valeur, ou l'état qui la remplace."""

    value: T | None
    availability: Availability


def attempt[T](section: str, work: Callable[[], T]) -> Read[T]:
    """Exécute une lecture ; journalise un échec par sa classe et son code SQLSTATE seulement."""
    try:
        return Read(work(), Availability.AVAILABLE)
    except r.NotDeployedError as exc:
        log.info("api_read_not_deployed", section=section, sqlstate=exc.sqlstate)
        return Read(None, Availability.NOT_DEPLOYED)
    except r.ReadError as exc:
        log.warning("api_read_unavailable", section=section, error=exc.kind, sqlstate=exc.sqlstate)
        return Read(None, Availability.UNAVAILABLE)


def _age(now: datetime, at: datetime) -> int:
    return max(0, int((now - at).total_seconds()))


def _fresh(now: datetime, at: datetime, stale_after: int) -> Availability:
    if at - now > FUTURE_TOLERANCE:
        return Availability.UNKNOWN  # instant dans le futur : horloge douteuse, rien n'est démontré
    return Availability.STALE if _age(now, at) > stale_after else Availability.AVAILABLE


def expected_origin(kind: EnvironmentKind | None) -> DataOrigin | None:
    if kind is EnvironmentKind.OPERATIONAL:
        return DataOrigin.XM_DEMO
    if kind is EnvironmentKind.SIMULATION:
        return DataOrigin.SIMULATED
    return None


class Assembler:
    def __init__(
        self,
        repository: r.ReadRepository,
        clock: Clock,
        declared: Callable[[], DeclaredAccounts],
        freshness: Freshness | None = None,
    ) -> None:
        self._repo = repository
        self._clock = clock
        self._declared = declared
        self._freshness = freshness or Freshness()

    # --- commun -------------------------------------------------------------------------------------------------

    def _environment(self) -> tuple[ResponseMeta, EnvironmentView]:
        now = self._clock.now()
        result = attempt("environment", self._repo.environment)
        source = Source(name="tia.environment")
        kind: EnvironmentKind | None = None
        view: EnvironmentView
        if result.availability is not Availability.AVAILABLE:
            view = EnvironmentView(availability=result.availability, source=source)
        elif result.value is None:
            view = EnvironmentView(availability=Availability.NOT_DEPLOYED, source=source)
        else:
            try:
                kind = EnvironmentKind(result.value.kind)
            except ValueError:
                view = EnvironmentView(availability=Availability.UNKNOWN, source=source)
            else:
                view = EnvironmentView(
                    availability=Availability.AVAILABLE,
                    kind=kind,
                    declared_at=result.value.declared_at,
                    expected_data_origin=expected_origin(kind),
                    source=source,
                )
        database = (
            Availability.UNAVAILABLE if result.availability is Availability.UNAVAILABLE else Availability.AVAILABLE
        )
        meta = ResponseMeta(generated_at=now, database=database, environment=kind)
        return meta, view

    # --- environnement ------------------------------------------------------------------------------------------

    def environment(self) -> EnvironmentResponse:
        meta, view = self._environment()
        return EnvironmentResponse(meta=meta, environment=view)

    # --- services -----------------------------------------------------------------------------------------------

    def services(self) -> ServicesResponse:
        meta, _ = self._environment()
        now = meta.generated_at
        stale = self._freshness.service_stale_after_seconds
        result = attempt("services", self._repo.services)
        source = Source(name="tia.service_states")
        rows = {row.service: row for row in (result.value or ())}
        views: list[ServiceView] = []
        for service in EXPECTED_SERVICES:
            if result.availability is not Availability.AVAILABLE:
                views.append(ServiceView(service=service, availability=result.availability, source=source))
                continue
            row = rows.get(service)
            if row is None:
                views.append(ServiceView(service=service, availability=Availability.NOT_DEPLOYED, source=source))
                continue
            status = _reported(row.status)
            availability = _fresh(now, row.heartbeat_at, stale)
            if availability is Availability.AVAILABLE and status is ReportedStatus.UNRECOGNIZED:
                availability = Availability.UNKNOWN
            views.append(
                ServiceView(
                    service=service,
                    availability=availability,
                    reported_status=status,
                    heartbeat_at=row.heartbeat_at,
                    heartbeat_age_seconds=_age(now, row.heartbeat_at),
                    version=max(0, row.version),
                    source=source,
                )
            )
        return ServicesResponse(meta=meta, stale_after_seconds=stale, services=tuple(views))

    # --- intégrité ----------------------------------------------------------------------------------------------

    def integrity(self) -> IntegrityResponse:
        meta, _ = self._environment()
        now = meta.generated_at
        chains = attempt("chains", self._repo.chains)
        chain_views = tuple(_chain_view(stream) for stream in (chains.value or ()))
        chains_availability = chains.availability
        if chains_availability is Availability.AVAILABLE and not chain_views:
            chains_availability = Availability.NOT_DEPLOYED  # aucun journal encore écrit
        return IntegrityResponse(
            meta=meta,
            chains=chain_views,
            chains_availability=chains_availability,
            kill_switch=self._kill_switch(),
            queues=self._queues(now),
        )

    def _kill_switch(self) -> KillSwitchView:
        source = Source(name="tia.kill_switch_states")
        result = attempt("kill_switch", self._repo.kill_switch)
        if result.availability is not Availability.AVAILABLE:
            return KillSwitchView(availability=result.availability, source=source)
        row = result.value
        if row is None:
            return KillSwitchView(availability=Availability.NOT_DEPLOYED, source=source)
        level = (
            row.level if row.level.isupper() and row.level.replace("_", "").isalpha() and len(row.level) <= 40 else None
        )
        return KillSwitchView(
            availability=Availability.AVAILABLE if level else Availability.UNKNOWN,
            level=level,
            since=row.since,
            recorded_at=row.recorded_at,
            source=source,
        )

    def _queues(self, now: datetime) -> QueuesView:
        source = Source(name="tia.queue_summary")
        result = attempt("queue_summary", self._repo.queue_summary)
        if result.availability is not Availability.AVAILABLE:
            return QueuesView(availability=result.availability, source=source)
        by_queue: dict[str, dict[str, r.QueueRow]] = {}
        for row in result.value or ():
            by_queue.setdefault(row.queue, {})[row.status] = row
        views: list[QueueView] = []
        for queue in sorted(set(QUEUES) | set(by_queue)):
            statuses = by_queue.get(queue, {})
            ready, claimed, dead = statuses.get("ready"), statuses.get("claimed"), statuses.get("dead")
            attempts = [x.max_attempts_seen for x in statuses.values() if x.max_attempts_seen is not None]
            views.append(
                QueueView(
                    queue=queue,
                    ready=ready.messages if ready else 0,
                    claimed=claimed.messages if claimed else 0,
                    dead=dead.messages if dead else 0,
                    oldest_ready_at=ready.oldest_available_at if ready else None,
                    lease_expired=bool(
                        claimed and claimed.earliest_lease_until is not None and claimed.earliest_lease_until < now
                    ),
                    max_attempts_seen=max(attempts) if attempts else None,
                )
            )
        return QueuesView(availability=Availability.AVAILABLE, queues=tuple(views), read_at=now, source=source)

    # --- comptes ------------------------------------------------------------------------------------------------

    def accounts(self) -> AccountsResponse:
        meta, _ = self._environment()
        now = meta.generated_at
        stale = self._freshness.snapshot_stale_after_seconds
        declared = self._declared()
        snapshots = attempt("account_snapshots", self._repo.latest_snapshots)
        clocks = attempt("server_clock", self._repo.latest_clocks)
        by_ref_snapshot = {s.account_ref: s for s in (snapshots.value or ())}
        by_ref_clock = {c.account_ref: c for c in (clocks.value or ())}
        by_ref_declared: dict[str, DeclaredAccount] = {a.account_ref: a for a in declared.accounts}
        refs = sorted(
            ref for ref in set(by_ref_declared) | set(by_ref_snapshot) | set(by_ref_clock) if ref.startswith("xm-demo-")
        )
        accounts = tuple(
            AccountView(
                account_ref=ref,
                declared=by_ref_declared.get(ref),
                snapshot=_snapshot_view(by_ref_snapshot.get(ref), snapshots.availability, now, stale),
                server_clock=_clock_view(by_ref_clock.get(ref), clocks.availability, now, stale),
            )
            for ref in refs
        )
        return AccountsResponse(
            meta=meta,
            declared_availability=declared.availability,
            stale_after_seconds=stale,
            accounts=accounts,
        )


def _reported(status: str) -> ReportedStatus:
    lowered = status.strip().lower()
    if lowered in _RUNNING:
        return ReportedStatus.RUNNING
    if lowered in _DEGRADED:
        return ReportedStatus.DEGRADED
    if lowered in _STOPPED:
        return ReportedStatus.STOPPED
    return ReportedStatus.UNRECOGNIZED


def verify_chain(rows: Sequence[r.ChainRow], count: int) -> ChainState:  # noqa: PLR0911 - un refus par écart
    """Recalcule les empreintes et le chaînage d'un flux complet, comme ``traderia.storage.db.streams``."""
    if len(rows) != count:
        return ChainState.BROKEN
    prev = GENESIS
    for position, row in enumerate(rows):
        if row.seq != position or row.prev_hash != prev:
            return ChainState.BROKEN
        try:
            body = json.loads(row.body_json)
        except ValueError:
            return ChainState.BROKEN
        if not isinstance(body, dict):
            return ChainState.BROKEN
        try:
            if record_hash(row.seq, row.prev_hash, body) != row.hash:
                return ChainState.BROKEN
        except CanonicalizationError:
            return ChainState.BROKEN
        prev = row.hash
    return ChainState.VERIFIED


def _chain_view(stream: r.ChainStream) -> ChainView:
    state = ChainState.TOO_LONG if stream.rows is None else verify_chain(stream.rows, stream.count)
    return ChainView(
        table=stream.table,
        stream=stream.stream[:80],
        availability=Availability.AVAILABLE if state is ChainState.VERIFIED else Availability.UNKNOWN,
        state=state,
        records=stream.count,
        head_recorded_at=stream.head_recorded_at,
        source=Source(name=f"tia.{stream.table}"),
    )


def _origin(value: str) -> DataOrigin | None:
    try:
        return DataOrigin(value)
    except ValueError:
        return None


def _decimal(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, str | int):
        return None  # un flottant n'est jamais un montant exact
    text = str(value)
    if not text or not set(text) <= _DECIMAL_CHARS or text.count(".") > 1 or "-" in text[1:]:
        return None
    return text


def _upper_token(value: Any) -> str | None:
    if isinstance(value, str) and 2 <= len(value) <= 40 and value.replace("_", "").isalpha() and value.isupper():
        return value
    return None


def _currency(value: Any) -> str | None:
    if isinstance(value, str) and len(value) == 3 and value.isalpha() and value.isupper():
        return value
    return None


def _instant(value: Any) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _flag(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _snapshot_view(
    row: r.SnapshotRow | None, availability: Availability, now: datetime, stale: int
) -> AccountSnapshotView:
    """Champs affichables d'une photographie, lus un à un dans son contenu : tout autre champ (numéro de compte,
    serveur, levier…) est ignoré sans jamais être copié."""
    if availability is not Availability.AVAILABLE:
        return AccountSnapshotView(availability=availability, source=Source(name="tia.account_snapshots"))
    if row is None:
        return AccountSnapshotView(availability=Availability.NOT_DEPLOYED, source=Source(name="tia.account_snapshots"))
    source = Source(name="tia.account_snapshots", data_origin=_origin(row.data_origin))
    try:
        payload: Mapping[str, Any] = json.loads(row.payload)
        if not isinstance(payload, dict):
            raise ValueError
    except ValueError:
        return AccountSnapshotView(availability=Availability.UNKNOWN, captured_at=row.captured_at, source=source)
    fields = {
        "balance": _decimal(payload.get("balance")),
        "equity": _decimal(payload.get("equity")),
        "margin": _decimal(payload.get("margin")),
        "free_margin": _decimal(payload.get("free_margin")),
    }
    complete = all(v is not None for v in fields.values()) and source.data_origin is not None
    fresh = _fresh(now, row.captured_at, stale)
    positions = payload.get("positions")
    server_time = _instant(payload.get("server_time"))
    return AccountSnapshotView(
        availability=fresh if complete else Availability.UNKNOWN,
        captured_at=row.captured_at,
        server_time=server_time,
        age_seconds=_age(now, row.captured_at),
        currency=_currency(payload.get("currency")),
        margin_mode=_upper_token(payload.get("margin_mode")),
        terminal_connected=_flag(payload.get("terminal_connected")),
        trade_allowed=_flag(payload.get("trade_allowed")),
        open_positions=len(positions) if isinstance(positions, list) else None,
        source=source,
        **fields,
    )


def _clock_view(row: r.ClockRow | None, availability: Availability, now: datetime, stale: int) -> ServerClockView:
    source = Source(name="tia.server_clock")
    if availability is not Availability.AVAILABLE:
        return ServerClockView(availability=availability, source=source)
    if row is None:
        return ServerClockView(availability=Availability.NOT_DEPLOYED, source=source)
    return ServerClockView(
        availability=_fresh(now, row.measured_at, stale),
        measured_at=row.measured_at,
        offset_seconds=row.offset_seconds,
        source=source,
    )


__all__ = ["EXPECTED_SERVICES", "Assembler", "Freshness", "attempt", "expected_origin", "verify_chain"]
