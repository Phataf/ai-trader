"""Assemblage des réponses de l'API à partir des lectures brutes et de l'horloge injectée (jalon 4.2).

Fonctions pures autour d'un ``ReadRepository`` : aucune n'invente une valeur. Une lecture qui échoue donne
``UNAVAILABLE``, un objet absent ``NOT_DEPLOYED``, une mesure trop ancienne ``STALE``, un état non reconnu
``UNKNOWN`` ; seul un état reconnu, lu et frais est ``AVAILABLE``. Les décisions de fraîcheur se prennent sur
l'horloge injectée, jamais sur ``now()`` de la base.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final
from uuid import UUID

from traderia.api import read as r
from traderia.api.account_units import account_units_response
from traderia.api.accounts import DeclaredAccounts
from traderia.api.chains import verify_chain
from traderia.api.freshness import DEFAULT_SNAPSHOT_STALE_SECONDS
from traderia.api.governance import mandates_response, risk_response
from traderia.api.mvp_screens import exploratory_results_response, incidents_response, simulation_chain_response
from traderia.api.observation_report import ObservationReader, observation_response
from traderia.api.ops.health import HeartbeatSettings, derive_health
from traderia.api.reading import Read, attempt
from traderia.api.schemas import (
    AccountSnapshotView,
    AccountsResponse,
    AccountUnitsResponse,
    AccountView,
    Availability,
    ChainState,
    ChainView,
    DeclaredAccount,
    EnvironmentResponse,
    EnvironmentView,
    ExploratoryResultsResponse,
    IncidentsResponse,
    IntegrityResponse,
    KillSwitchView,
    MandatesResponse,
    ObservationResponse,
    QueuesView,
    QueueView,
    ReportedStatus,
    ResponseMeta,
    RiskResponse,
    ServerClockView,
    ServiceSessionsResponse,
    ServicesResponse,
    ServiceView,
    SimulationChainResponse,
    SimulationsResponse,
    Source,
)
from traderia.api.service_sessions import (
    service_sessions_response,
    unread_sessions,
    verified_audit_events,
    verified_sessions,
)
from traderia.api.simulation_chain import (
    Reading,
    SessionContext,
    SimulationReads,
    SimulationRows,
    audited_losses,
    audited_refusals,
    chain_response,
    with_consumption,
)
from traderia.api.simulation_chain import incidents_response as simulation_incidents_response
from traderia.api.simulations import NO_DIRECTORY, SimulationsReader
from traderia.api.stop_reading import control_beat
from traderia.core.contracts.enums import DataOrigin, KillSwitchLevel
from traderia.core.ports import Clock
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.roles import ALL_SERVICE_ROLES, QUEUES, UI_SNAPSHOT_VIEW

# Services attendus : tous les comptes de service sauf l'interface elle-même.
# Tous les comptes de service, passerelle de modèles (0008) comprise : un service absent se lit « non déployé ».
EXPECTED_SERVICES: Final = tuple(role for role in ALL_SERVICE_ROLES if role != "tia_ui")
_RUNNING: Final = frozenset({"running", "ok", "up", "ready"})
_DEGRADED: Final = frozenset({"degraded", "warning"})
_STOPPED: Final = frozenset({"stopped", "stopping", "down", "failed"})
FUTURE_TOLERANCE: Final = timedelta(seconds=60)
_SNAPSHOT_SOURCE: Final = f"tia.{UI_SNAPSHOT_VIEW}"


@dataclass(frozen=True, slots=True)
class Freshness:
    service_stale_after_seconds: int = 120
    snapshot_stale_after_seconds: int = DEFAULT_SNAPSHOT_STALE_SECONDS  # H-UI-SNAPSHOT-STALE, réglable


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
        simulations: SimulationsReader | None = None,
        *,
        observation: ObservationReader | None = None,
        simulation_reads: SimulationReads | None = None,  # ``serve-sim`` seulement : vues de la migration 0019
        heartbeat: HeartbeatSettings | None = None,  # seuils de l'arrêt d'urgence confirmé ; défaut : valeurs livrées
    ) -> None:
        self._simulation_reads = simulation_reads
        self._heartbeat = heartbeat or HeartbeatSettings()
        self._repo = repository
        self._clock = clock
        self._declared = declared
        self._freshness = freshness or Freshness()
        self._simulations = simulations
        self._observation = observation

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
            kill_switch=self._kill_switch(now),
            queues=self._queues(now),
        )

    def _kill_switch(self, now: datetime) -> KillSwitchView:
        """Règle de ``stop_reading``. Le battement se lit avant la ligne : il ne confirme jamais plus qu'elle."""
        source = Source(name="tia.kill_switch_states")
        services = attempt("services", self._repo.services)
        result = attempt("kill_switch", self._repo.kill_switch)
        if result.availability is not Availability.AVAILABLE:
            return KillSwitchView(availability=result.availability, source=source)
        row = result.value
        if row is None:
            return KillSwitchView(availability=Availability.NOT_DEPLOYED, source=source)
        level = (
            row.level if row.level.isupper() and row.level.replace("_", "").isalpha() and len(row.level) <= 40 else None
        )
        if level is None:
            return KillSwitchView(
                availability=Availability.UNKNOWN, since=row.since, recorded_at=row.recorded_at, source=source
            )
        beat = control_beat(derive_health(services.value, now, self._heartbeat))
        if level == KillSwitchLevel.NONE and not beat.healthy:
            return KillSwitchView(availability=Availability.UNKNOWN, service_beat_at=beat.last_beat, source=source)
        return KillSwitchView(
            availability=Availability.AVAILABLE if beat.healthy else Availability.STALE,
            level=level,
            since=row.since,
            recorded_at=row.recorded_at,
            service_beat_at=beat.last_beat,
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

    # --- mandats et risques (consultation) ----------------------------------------------------------------------

    def mandates(self) -> MandatesResponse:
        meta, _ = self._environment()
        chains = attempt("chains", self._repo.chains)
        return mandates_response(meta, chains.value or (), chains.availability, meta.generated_at)

    def risk(self) -> RiskResponse:
        meta, _ = self._environment()
        chains = attempt("chains", self._repo.chains)
        stop = self._kill_switch(meta.generated_at)
        response = risk_response(meta, chains.value or (), chains.availability, stop, meta.generated_at)
        if self._simulation_reads is None:
            return response
        control_ok = self._control_ok(meta)
        rows = self._simulation_rows(meta)
        context = None if rows.value is None else self._session_context(control_ok, chains.value)
        today = meta.generated_at.astimezone(UTC).date()
        return with_consumption(response, rows.value, rows.availability, today, context)

    # --- séances simulées ---------------------------------------------------------------------------------------

    def simulations(self) -> SimulationsResponse:
        meta, _ = self._environment()
        reader = self._simulations
        if reader is None:
            return SimulationsResponse(
                meta=meta,
                availability=Availability.NOT_DEPLOYED,
                source=Source(name=NO_DIRECTORY, data_origin=DataOrigin.SIMULATED),
                max_files=0,
                max_file_bytes=0,
                sessions=(),
                refused=(),
                unread_files=0,
                ignored_entries=0,
            )
        read = reader.read()
        return SimulationsResponse(
            meta=meta,
            availability=read.availability,
            source=Source(name=reader.shown_as, data_origin=DataOrigin.SIMULATED),
            max_files=reader.policy.max_files,
            max_file_bytes=reader.policy.max_file_bytes,
            sessions=read.sessions,
            refused=read.refused,
            unread_files=read.unread_files,
            ignored_entries=read.ignored_entries,
        )

    # --- observation historique du compte de démo A (D11) -----------------------------------------------------

    def observation(self) -> ObservationResponse:
        meta, _ = self._environment()
        return observation_response(meta, self._observation)

    # --- chaîne simulée : lue sur une base SIMULATION par ``serve-sim`` -----------------------------------------

    def _simulation_rows(self, meta: ResponseMeta) -> Read[SimulationRows]:
        reader = self._simulation_reads
        if reader is None:
            return Read(None, Availability.NOT_DEPLOYED)
        if meta.environment is None and meta.database is Availability.UNAVAILABLE:
            return Read(None, Availability.UNAVAILABLE)  # base coupée : injoignable, pas « non déployée »
        if meta.environment is not EnvironmentKind.SIMULATION:
            return Read(None, Availability.NOT_DEPLOYED)
        return attempt("simulation_views", reader.simulation_rows)

    def _control_ok(self, meta: ResponseMeta) -> bool:
        """Le service de contrôle bat-il en ordre ? Lu avant les lignes : il ne confirme jamais plus qu'elles."""
        if meta.environment is not EnvironmentKind.SIMULATION:
            return False
        services = attempt("services", self._repo.services)
        if services.value is None:
            return False
        return control_beat(derive_health(services.value, meta.generated_at, self._heartbeat)).healthy

    def _session_context(self, control_ok: bool, streams: Sequence[r.ChainStream] | None) -> SessionContext:
        snapshots = attempt("account_snapshots", self._repo.latest_snapshots)
        return SessionContext(
            sessions=None if streams is None else verified_sessions(streams),
            control_ok=control_ok,
            readings={row.account_ref: Reading(row.captured_at, row.open_positions) for row in snapshots.value or ()},
        )

    def _audited_outcomes(self) -> tuple[frozenset[UUID] | None, frozenset[UUID] | None]:
        """Refus et pertes du journal ; ``None`` : journal illisible ou non démontré, les nombres sont inconnus."""
        chains = attempt("audit", self._repo.chains)
        events = None if chains.value is None else verified_audit_events(chains.value)
        return (None, None) if events is None else (audited_refusals(events), audited_losses(events))

    def simulation_chain(self) -> SimulationChainResponse:
        meta, _ = self._environment()
        if self._simulation_reads is None:
            return simulation_chain_response(meta)
        control_ok = self._control_ok(meta)
        rows = self._simulation_rows(meta)
        context = None
        if rows.value is not None:
            context = self._session_context(control_ok, attempt("audit", self._repo.chains).value)
        return chain_response(meta, rows.value, rows.availability, context)

    # --- écrans du MVP, phase 1 : aucun lecteur branché (NOT_DEPLOYED) ----------------------------------------

    def exploratory_results(self) -> ExploratoryResultsResponse:
        meta, _ = self._environment()
        return exploratory_results_response(meta)

    def incidents(self) -> IncidentsResponse:
        meta, _ = self._environment()
        if self._simulation_reads is None:
            return incidents_response(meta)
        rows = self._simulation_rows(meta)
        return simulation_incidents_response(meta, rows.value, rows.availability, *self._audited_outcomes())

    def service_sessions(self) -> ServiceSessionsResponse:
        """Lues sur une base ``SIMULATION`` seulement : ailleurs, le journal n'est pas même ouvert."""
        meta, view = self._environment()
        if meta.environment is not EnvironmentKind.SIMULATION:
            availability = view.availability if meta.environment is None else Availability.NOT_DEPLOYED
            return unread_sessions(meta, availability)
        result = attempt("service_sessions", self._repo.chains)
        if result.value is None:
            return unread_sessions(meta, result.availability)
        return service_sessions_response(meta, result.value)

    # --- unités de compte (option O1) : liste du code, observation de A reprise de /observation ---------------

    def account_units(self) -> AccountUnitsResponse:
        meta, _ = self._environment()
        return account_units_response(meta, observation_response(meta, self._observation))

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


def _chain_view(stream: r.ChainStream) -> ChainView:
    state = ChainState.TOO_LONG if stream.rows is None else verify_chain(stream.rows, stream.count)
    return ChainView(
        table=stream.table,
        stream=stream.stream[:80],
        availability=Availability.AVAILABLE if state is ChainState.VERIFIED else Availability.UNKNOWN,
        state=state,
        records=stream.count,
        head_recorded_at=stream.head_recorded_at,
        source=Source(name=f"tia.{r.CHAIN_RELATIONS[stream.table]}"),
    )


def _origin(value: str) -> DataOrigin | None:
    try:
        return DataOrigin(value)
    except ValueError:
        return None


def _amount(value: Decimal | None) -> str | None:
    """Écriture positionnelle exacte, jamais d'exposant."""
    return None if value is None else format(value, "f")


def _snapshot_view(
    row: r.SnapshotRow | None, availability: Availability, now: datetime, stale: int
) -> AccountSnapshotView:
    """Dernière photographie, déjà réduite en base aux champs affichables. Un montant absent ou illisible rend le bloc
    « Inconnu », jamais nul."""
    if availability is not Availability.AVAILABLE:
        return AccountSnapshotView(availability=availability, source=Source(name=_SNAPSHOT_SOURCE))
    if row is None:
        return AccountSnapshotView(availability=Availability.NOT_DEPLOYED, source=Source(name=_SNAPSHOT_SOURCE))
    source = Source(name=_SNAPSHOT_SOURCE, data_origin=_origin(row.data_origin))
    amounts = (row.balance, row.equity, row.margin, row.free_margin)
    complete = all(v is not None for v in amounts) and source.data_origin is not None
    return AccountSnapshotView(
        availability=_fresh(now, row.captured_at, stale) if complete else Availability.UNKNOWN,
        captured_at=row.captured_at,
        server_time=row.server_time,
        age_seconds=_age(now, row.captured_at),
        balance=_amount(row.balance),
        equity=_amount(row.equity),
        margin=_amount(row.margin),
        free_margin=_amount(row.free_margin),
        currency=row.currency,
        margin_mode=row.margin_mode,
        terminal_connected=row.terminal_connected,
        trade_allowed=row.trade_allowed,
        open_positions=row.open_positions,
        source=source,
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
