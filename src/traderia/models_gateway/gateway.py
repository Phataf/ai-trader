"""Passerelle de modèles : implémentation de ``ModelGatewayPort`` (ADR 0037).

Ordre de traitement d'une requête :

1. idempotence par ``request_id`` (même réponse, aucun nouvel appel, aucune nouvelle facturation) ;
2. relecture d'une décision enregistrée (``DECISION_REPLAY``), sans nouvelle génération ;
3. garde des secrets ;
4. choix du modèle : demandé, ou actif du rôle ; refus des rôles, classes de données, capacités et garanties
   temporelles non satisfaits ; un refus de politique ne déclenche jamais de repli ;
5. pour chaque tentative : réservation du coût maximal contre tous les plafonds, appel, régularisation (coût constaté,
   réservation entière si la facturation est incertaine, rien si le refus précède l'envoi), journal de l'appel et
   ``CostEntry`` ;
6. nouvelle tentative pour un échec transitoire, puis repli déclaré et tracé (``fallback_from``) ;
7. validation de la sortie structurée ; une sortie invalide est un statut, jamais une exception.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from traderia.core.contracts.lab import weakest_origin
from traderia.core.contracts.models import (
    Billing,
    ModelCallRecord,
    ModelRegistry,
    ModelRegistryEntry,
    ModelRequest,
    ModelResponse,
    ResponseStatus,
    TemporalGuarantee,
    TemporalMode,
    cutoff_precedes,
)
from traderia.core.contracts.portfolio import CostCategory, CostEntry, CostScope
from traderia.core.ids import uuid7
from traderia.core.ports import Clock, SecretStore, SecretValue

from .budget import BudgetLedger, BudgetScope
from .guard import SecretGuard, parameters_sha256, request_sha256, text_sha256
from .pricing import actual_cost, price_unknown, reservation_for
from .providers.base import (
    PreparedCall,
    ProviderAdapter,
    ProviderError,
    ProviderRejectedError,
    ProviderResult,
    prepare_call,
)
from .schemas import OutputSchemaRegistry, OutputValidationError
from .sinks import CallSink, CostSink, ResponseArchive

ZERO = Decimal("0")
NOMINAL_GUARANTEE: dict[TemporalMode, TemporalGuarantee] = {
    "PROSPECTIVE": "LIVE",
    "HISTORICAL_EVALUATION": "VERIFIED_CUTOFF",
    "RETROSPECTIVE_ANALYSIS": "LOOKAHEAD_POSSIBLE",
    "DECISION_REPLAY": "RECORDED",
}


class GatewayConfigurationError(RuntimeError):
    """Configuration refusée au démarrage (grand livre non durable exigé, réglage incohérent)."""


class GatewayInvariantError(RuntimeError):
    """Invariant interne violé : erreur de programmation, jamais un état opérationnel."""


@dataclass(frozen=True, slots=True)
class GatewaySettings:
    max_attempts_per_model: int = 2
    backoff_seconds: float = 0.5
    require_durable_ledger: bool = False  # True pour un service en démo : refus de démarrer sans persistance
    # Les dates déclarées par les fournisseurs sont approximatives : une évaluation historique exige que la date de
    # connaissance du registre (date des données d'entraînement la plus tardive déclarée), plus cette marge, précède
    # as_of. Jamais négative.
    cutoff_margin_calendar_days: int = 30


class _RefusalError(Exception):
    def __init__(self, status: ResponseStatus, reason: str, entry: ModelRegistryEntry | None = None) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.entry = entry


@dataclass(slots=True)
class _Inflight:
    sha: str
    event: threading.Event = field(default_factory=threading.Event)


@dataclass(slots=True)
class _Context:
    """État d'une requête pendant son traitement."""

    request: ModelRequest
    sha: str
    primary: ModelRegistryEntry
    guarantee: TemporalGuarantee
    call: PreparedCall
    spent: Decimal = ZERO
    attempts: int = 0

    def fallback_from(self, entry: ModelRegistryEntry) -> str | None:
        return self.primary.model_ref if entry is not self.primary else None


@dataclass(frozen=True, slots=True)
class _Attempt:
    record: ModelCallRecord
    result: ProviderResult | None = None
    error: ProviderError | None = None


class ModelGateway:
    def __init__(
        self,
        *,
        registry: ModelRegistry,
        ledger: BudgetLedger,
        adapters: Mapping[str, ProviderAdapter],
        secrets: SecretStore,
        schemas: OutputSchemaRegistry,
        clock: Clock,
        call_sink: CallSink,
        cost_sink: CostSink,
        archive: ResponseArchive,
        per_request_max_usd: Decimal,
        settings: GatewaySettings | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._settings = settings or GatewaySettings()
        if self._settings.require_durable_ledger and not ledger.durable:
            raise GatewayConfigurationError("grand livre des budgets non durable : refus de démarrer")
        if self._settings.max_attempts_per_model < 1:
            raise GatewayConfigurationError("au moins une tentative par modèle")
        if self._settings.cutoff_margin_calendar_days < 0:
            raise GatewayConfigurationError("marge sur la date de connaissance négative")
        unpriced = [e.model_ref for e in registry.entries if e.status != "RETIRED" and price_unknown(e)]
        if unpriced:
            # un modèle distant sans prix serait réservé trop bas, voire à zéro : aucun plafond ne le limiterait.
            # Entrée, sortie et cache annoncé sont exigés ; un 0 n'est « gratuit » que sur le poste.
            raise GatewayConfigurationError(f"prix non renseignés pour des modèles distants : {', '.join(unpriced)}")
        self._registry = registry
        self._ledger = ledger
        self._adapters = dict(adapters)
        self._secrets = secrets
        self._schemas = schemas
        self._clock = clock
        self._calls = call_sink
        self._costs = cost_sink
        self._archive = archive
        self._per_request_max = per_request_max_usd
        self._sleep = sleep
        self._guard = SecretGuard(self._held_secrets())
        self._lock = threading.Lock()
        self._done: dict[UUID, tuple[str, ModelResponse]] = {}
        self._inflight: dict[UUID, _Inflight] = {}
        self._cancelled: set[UUID] = set()

    def _held_secrets(self) -> list[SecretValue]:
        return [
            self._secrets.get(e.secret_ref)
            for e in self._registry.entries
            if e.secret_ref is not None and self._secrets.exists(e.secret_ref)
        ]

    # --- interface publique -----------------------------------------------------------------------------------------

    def cancel(self, request_id: UUID) -> None:
        """Annule une requête : aucune nouvelle tentative ne part ; une tentative déjà envoyée est imputée en entier."""
        with self._lock:
            self._cancelled.add(request_id)

    def complete(self, request: ModelRequest) -> ModelResponse:
        sha = request_sha256(request)
        while True:
            with self._lock:
                done = self._done.get(request.request_id)
                if done is not None:
                    if done[0] != sha:
                        raise ValueError("request_id déjà utilisé pour une autre requête")
                    return done[1]
                inflight = self._inflight.get(request.request_id)
                if inflight is None:
                    mine = _Inflight(sha=sha)
                    self._inflight[request.request_id] = mine
                    break
                if inflight.sha != sha:
                    raise ValueError("request_id déjà utilisé pour une autre requête")
            inflight.event.wait()  # même requête en cours ailleurs : on attend sa réponse, sans second appel
        response: ModelResponse | None = None
        try:
            response = self._process(request, sha)
            return response
        finally:
            with self._lock:
                self._inflight.pop(request.request_id, None)
                if response is not None:
                    self._done[request.request_id] = (sha, response)
            mine.event.set()  # sans réponse (exception), une requête en attente reprend et traite elle-même

    # --- choix du modèle et politique -------------------------------------------------------------------------------

    def _process(self, request: ModelRequest, sha: str) -> ModelResponse:
        if request.temporal_mode == "DECISION_REPLAY":
            return self._replay(request, sha)
        schema: dict[str, Any] | None = None
        schema_json: str | None = None
        schema_id = request.response_schema_id
        try:
            violation = self._guard.violation(request)
            if violation is not None:
                raise _RefusalError("SECRET_REFUSED", violation)
            if schema_id is not None:
                if schema_id not in self._schemas:
                    raise _RefusalError("CAPABILITY_REFUSED", f"schéma de sortie inconnu : {schema_id}")
                schema = self._schemas.json_schema(schema_id)
                schema_json = self._schemas.json_schema_text(schema_id)
            primary = self._primary(request)
            guarantee = self._check_policy(primary, request)
        except _RefusalError as refusal:
            return self._refused(request, sha, refusal, schema_json)
        ctx = _Context(
            request=request,
            sha=sha,
            primary=primary,
            guarantee=guarantee,
            call=prepare_call(request, schema_id, schema, schema_json),
        )
        return self._run_chain(ctx)

    def _primary(self, request: ModelRequest) -> ModelRegistryEntry:
        if request.model_ref is not None:
            entry = self._registry.get(request.model_ref)
            if entry is None or entry.status == "RETIRED":
                raise _RefusalError("NO_MODEL", "modèle inconnu ou retiré")
            if not request.shadow and entry.status != "ACTIVE":
                raise _RefusalError("NO_MODEL", "seul le modèle actif décide ; les autres tournent en ombre", entry)
            return entry
        if request.shadow:
            raise _RefusalError("NO_MODEL", "une requête en ombre nomme le modèle comparé")
        active = self._registry.active_for(request.role)
        if active is None:
            raise _RefusalError("NO_MODEL", f"aucun modèle actif pour le rôle {request.role}")
        return active

    def _check_policy(self, entry: ModelRegistryEntry, request: ModelRequest) -> TemporalGuarantee:
        if request.role not in entry.allowed_roles:
            raise _RefusalError("NO_MODEL", f"rôle {request.role} non autorisé pour ce modèle", entry)
        refused = sorted(set(request.data_classes) - set(entry.allowed_data_classes))
        if refused:
            raise _RefusalError("DATA_CLASS_REFUSED", f"classes non autorisées : {', '.join(refused)}", entry)
        caps = entry.capabilities
        if request.tools and not caps.tool_use:
            raise _RefusalError("CAPABILITY_REFUSED", "outils non pris en charge", entry)
        if request.response_schema_id is not None and not caps.structured_output:
            raise _RefusalError("CAPABILITY_REFUSED", "sortie structurée non prise en charge", entry)
        if request.max_output_tokens > caps.max_output_tokens:
            raise _RefusalError("CAPABILITY_REFUSED", "max_output_tokens au-delà de la capacité du modèle", entry)
        if entry.endpoint_family not in self._adapters:
            raise _RefusalError("NO_MODEL", f"aucun adaptateur pour {entry.endpoint_family}", entry)
        if request.temporal_mode == "HISTORICAL_EVALUATION":
            margin = timedelta(days=self._settings.cutoff_margin_calendar_days)
            cutoff = entry.knowledge_cutoff + margin if entry.knowledge_cutoff is not None else None
            if request.as_of is None or not cutoff_precedes(cutoff, request.as_of):
                raise _RefusalError(
                    "CUTOFF_REFUSED",
                    "date de connaissance inconnue, ou trop proche de as_of compte tenu de la marge : "
                    "le modèle peut connaître la suite",
                    entry,
                )
        return NOMINAL_GUARANTEE[request.temporal_mode]

    def _chain(self, ctx: _Context) -> list[ModelRegistryEntry]:
        chain = [ctx.primary]
        if ctx.request.allow_fallback and not ctx.request.shadow:
            current = ctx.primary
            while current.fallback_model_ref is not None:
                target = self._registry.get(current.fallback_model_ref)
                if target is None:
                    raise GatewayInvariantError("repli absent d'un registre validé")
                chain.append(target)
                current = target
        return chain

    def _eligible(self, ctx: _Context, entry: ModelRegistryEntry) -> bool:
        """Un repli inéligible est ignoré : jamais de transmission hors politique ni de garantie différente."""
        if entry is ctx.primary:
            return True
        try:
            return self._check_policy(entry, ctx.request) == ctx.guarantee
        except _RefusalError:
            return False

    # --- tentatives -------------------------------------------------------------------------------------------------

    def _run_chain(self, ctx: _Context) -> ModelResponse:
        last_status: ResponseStatus = "PROVIDER_ERROR"
        last_reason = ""
        last_entry = ctx.primary
        for entry in self._chain(ctx):
            if not self._eligible(ctx, entry):
                continue
            last_entry = entry
            for n in range(self._settings.max_attempts_per_model):
                if self._is_cancelled(ctx.request.request_id):
                    return self._final(ctx, entry=entry, status="CANCELLED", reason="annulée")
                ctx.attempts += 1
                reserved = self._reserve(ctx, entry=entry)
                if isinstance(reserved, str):
                    return self._final(ctx, entry=entry, status="BUDGET_REFUSED", reason=reserved)
                attempt = self._attempt(ctx, entry=entry, call_id=reserved[0], reservation=reserved[1])
                ctx.spent += attempt.record.cost_usd
                if attempt.result is not None:
                    return self._success(ctx, entry=entry, attempt=attempt, result=attempt.result)
                if attempt.error is None:
                    raise GatewayInvariantError("tentative sans résultat ni erreur")
                last_status, last_reason = attempt.error.status, attempt.error.error_class
                if not attempt.error.retryable:
                    break
                if n + 1 < self._settings.max_attempts_per_model:
                    self._sleep(self._settings.backoff_seconds * (2**n))
        return self._final(ctx, entry=last_entry, status=last_status, reason=last_reason)

    def _reserve(self, ctx: _Context, *, entry: ModelRegistryEntry) -> tuple[UUID, Decimal] | str:
        """Réserve le coût maximal de la tentative ; rend le motif d'un refus, journalisé sans facturation."""
        request = ctx.request
        call_id = uuid7()
        if price_unknown(entry):  # défense en profondeur : déjà refusé au démarrage
            self._record_refusal(ctx, entry=entry, call_id=call_id, error_class="budget:price-unknown")
            return "prix du modèle distant non déclaré : coût inconnu, jamais traité comme gratuit"
        reservation = reservation_for(entry, request, ctx.call.schema_json)
        limit = min(request.budget_usd_max, self._per_request_max) - ctx.spent
        if reservation > limit:
            self._record_refusal(ctx, entry=entry, call_id=call_id, error_class="budget:per-request")
            return "plafond de la requête atteint"
        scope = BudgetScope(
            day=self._clock.now().date(),
            role=request.role,
            experiment_id=request.experiment_id,
            lab_experiment_id=request.lab_experiment_id,
            shadow=request.shadow,
            request_id=request.request_id,
        )
        refused = self._ledger.reserve(call_id, scope, reservation)
        if refused is not None:
            self._record_refusal(ctx, entry=entry, call_id=call_id, error_class=f"budget:{refused.key[0]}")
            return refused.reason
        return call_id, reservation

    def _attempt(self, ctx: _Context, *, entry: ModelRegistryEntry, call_id: UUID, reservation: Decimal) -> _Attempt:
        started = self._clock.now()
        t0 = time.perf_counter()
        sent = False
        result: ProviderResult | None = None
        error: ProviderError | None = None
        try:
            api_key: SecretValue | None = None
            if entry.secret_ref is not None:
                if not self._secrets.exists(entry.secret_ref):
                    raise ProviderRejectedError("secret_absent")
                api_key = self._secrets.get(entry.secret_ref)
            adapter = self._adapters[entry.endpoint_family]
            sent = True
            result = adapter.invoke(entry, ctx.request, ctx.call, api_key)
        except ProviderError as exc:
            error = exc
        except BaseException:
            # annulation (KeyboardInterrupt, arrêt du service) ou erreur inattendue : la réservation ne reste jamais
            # pendante ; imputation entière si la demande a pu partir, puis journal, puis propagation
            cost = reservation if sent else ZERO
            self._ledger.settle(call_id, cost, "UNCERTAIN" if sent else "NOT_BILLED")
            self._calls.record_call(
                self._call_record(
                    ctx,
                    entry=entry,
                    call_id=call_id,
                    timing=(started, t0),
                    money=(reservation, cost),
                    outcome=("CANCELLED", "UNCERTAIN" if sent else "NOT_BILLED", "interrupted"),
                )
            )
            raise
        status: ResponseStatus
        billing: Billing
        if result is not None:
            cost = actual_cost(entry, result.input_tokens, result.output_tokens, result.cached_input_tokens)
            status, billing = "OK", "BILLED"
        elif error is not None:
            uncertain = error.billing == "UNCERTAIN" and sent
            cost = reservation if uncertain else ZERO
            status, billing = error.status, "UNCERTAIN" if uncertain else "NOT_BILLED"
        else:
            raise GatewayInvariantError("appel sans résultat ni erreur")
        self._ledger.settle(call_id, cost, billing)
        record = self._call_record(
            ctx,
            entry=entry,
            call_id=call_id,
            timing=(started, t0),
            money=(reservation, cost),
            outcome=(status, billing, error.error_class if error else ""),
            result=result,
        )
        self._calls.record_call(record)
        if cost > 0:
            self._costs.record_cost(self._cost_entry(ctx.request, entry, record))
        return _Attempt(record=record, result=result, error=error)

    # --- journal et coûts -------------------------------------------------------------------------------------------

    def _call_record(
        self,
        ctx: _Context,
        *,
        entry: ModelRegistryEntry,
        call_id: UUID,
        timing: tuple[datetime, float],
        money: tuple[Decimal, Decimal],
        outcome: tuple[ResponseStatus, Billing, str],
        result: ProviderResult | None = None,
    ) -> ModelCallRecord:
        request = ctx.request
        started, t0 = timing
        reservation, cost = money
        status, billing, error_class = outcome
        return ModelCallRecord(
            call_id=call_id,
            request_id=request.request_id,
            attempt=max(ctx.attempts, 1),
            started_at=started,
            finished_at=max(self._clock.now(), started),
            role=request.role,
            model_ref=entry.model_ref,
            provider_model_id=(result.provider_model_id if result else None) or entry.provider_model_id,
            endpoint_family=entry.endpoint_family,
            model_knowledge_cutoff=entry.knowledge_cutoff,
            as_of=request.as_of,
            status=status,
            billing=billing,
            data_classes=request.data_classes,
            data_origin=request.data_origin,
            temporal_mode=request.temporal_mode,
            experiment_id=request.experiment_id,
            lab_experiment_id=request.lab_experiment_id,
            decision_id=request.decision_id,
            shadow=request.shadow,
            fallback_from=ctx.fallback_from(entry),
            request_sha256=ctx.sha,
            parameters_sha256=parameters_sha256(entry, request, ctx.call.schema_json),
            response_sha256=text_sha256(result.text) if result else None,
            input_tokens=result.input_tokens if result else 0,
            output_tokens=result.output_tokens if result else 0,
            cached_input_tokens=result.cached_input_tokens if result else 0,
            reserved_usd=reservation,
            cost_usd=cost,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            error_class=_safe_error_class(error_class),
        )

    def _record_refusal(self, ctx: _Context, *, entry: ModelRegistryEntry, call_id: UUID, error_class: str) -> None:
        self._calls.record_call(
            self._call_record(
                ctx,
                entry=entry,
                call_id=call_id,
                timing=(self._clock.now(), time.perf_counter()),
                money=(ZERO, ZERO),
                outcome=("BUDGET_REFUSED", "NOT_BILLED", error_class),
            )
        )

    @staticmethod
    def _cost_entry(request: ModelRequest, entry: ModelRegistryEntry, record: ModelCallRecord) -> CostEntry:
        if request.experiment_id is not None:
            scope = CostScope.EXPERIMENT
        elif request.lab_experiment_id is not None:
            scope = CostScope.LAB_EXPERIMENT
        else:
            scope = CostScope.SHARED
        return CostEntry(
            cost_id=uuid7(),
            category=CostCategory.AI_MODEL,
            scope=scope,
            experiment_id=request.experiment_id,
            lab_experiment_id=request.lab_experiment_id,
            model_call_id=record.call_id,
            period_start=record.started_at,
            period_end=record.finished_at,
            amount_usd=record.cost_usd,
            estimated=True,
            source=f"passerelle de modèles : {entry.model_ref} ({record.billing})",
        )

    # --- réponses ---------------------------------------------------------------------------------------------------

    def _success(
        self, ctx: _Context, *, entry: ModelRegistryEntry, attempt: _Attempt, result: ProviderResult
    ) -> ModelResponse:
        status: ResponseStatus = "OK"
        parsed = None
        error = ""
        if ctx.call.schema_id is not None:
            try:
                parsed = self._schemas.validate(ctx.call.schema_id, result.text)
            except OutputValidationError as exc:
                status, error = "INVALID_OUTPUT", str(exc)
        response = ModelResponse(
            request_id=ctx.request.request_id,
            status=status,
            created_at=self._clock.now(),
            model_ref=entry.model_ref,
            provider=entry.provider,
            provider_model_id=attempt.record.provider_model_id,
            model_knowledge_cutoff=entry.knowledge_cutoff,
            as_of=ctx.request.as_of,
            content=result.text,
            parsed=parsed,
            tool_calls=result.tool_calls if status == "OK" else (),
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            cached_input_tokens=result.cached_input_tokens,
            cost_usd=ctx.spent,
            latency_ms=attempt.record.latency_ms,
            attempts=ctx.attempts,
            fallback_from=ctx.fallback_from(entry),
            finish_reason=result.finish_reason[:40],
            error=error,
            shadow=ctx.request.shadow,
            data_origin=ctx.request.data_origin,
            temporal_mode=ctx.request.temporal_mode,
            temporal_guarantee=ctx.guarantee,
            request_sha256=ctx.sha,
            parameters_sha256=attempt.record.parameters_sha256,
        )
        if response.ok:
            self._archive.put(response)
        return response

    def _final(self, ctx: _Context, *, entry: ModelRegistryEntry, status: ResponseStatus, reason: str) -> ModelResponse:
        return ModelResponse(
            request_id=ctx.request.request_id,
            status=status,
            created_at=self._clock.now(),
            model_ref=entry.model_ref,
            provider=entry.provider,
            provider_model_id=entry.provider_model_id,
            model_knowledge_cutoff=entry.knowledge_cutoff,
            as_of=ctx.request.as_of,
            cost_usd=ctx.spent,
            attempts=ctx.attempts,
            fallback_from=ctx.fallback_from(entry),
            error=reason[:500],
            shadow=ctx.request.shadow,
            data_origin=ctx.request.data_origin,
            temporal_mode=ctx.request.temporal_mode,
            temporal_guarantee=ctx.guarantee,
            request_sha256=ctx.sha,
            parameters_sha256=parameters_sha256(entry, ctx.request, ctx.call.schema_json),
        )

    def _refused(
        self, request: ModelRequest, sha: str, refusal: _RefusalError, schema_json: str | None
    ) -> ModelResponse:
        entry = refusal.entry
        now = self._clock.now()
        params = parameters_sha256(entry, request, schema_json)
        self._calls.record_call(
            ModelCallRecord(
                call_id=uuid7(),
                request_id=request.request_id,
                attempt=1,
                started_at=now,
                finished_at=now,
                role=request.role,
                model_ref=entry.model_ref if entry else None,
                endpoint_family=entry.endpoint_family if entry else None,
                model_knowledge_cutoff=entry.knowledge_cutoff if entry else None,
                as_of=request.as_of,
                status=refusal.status,
                billing="NOT_BILLED",
                data_classes=request.data_classes,
                data_origin=request.data_origin,
                temporal_mode=request.temporal_mode,
                experiment_id=request.experiment_id,
                lab_experiment_id=request.lab_experiment_id,
                decision_id=request.decision_id,
                shadow=request.shadow,
                request_sha256=sha,
                parameters_sha256=params,
                error_class=refusal.status.lower(),
            )
        )
        return ModelResponse(
            request_id=request.request_id,
            status=refusal.status,
            created_at=now,
            model_ref=entry.model_ref if entry else None,
            provider=entry.provider if entry else None,
            model_knowledge_cutoff=entry.knowledge_cutoff if entry else None,
            as_of=request.as_of,
            error=refusal.reason[:500],
            shadow=request.shadow,
            data_origin=request.data_origin,
            temporal_mode=request.temporal_mode,
            temporal_guarantee=NOMINAL_GUARANTEE[request.temporal_mode],
            request_sha256=sha,
            parameters_sha256=params,
        )

    def _replay(self, request: ModelRequest, sha: str) -> ModelResponse:
        """Relit une réponse enregistrée ; ne génère rien, ne coûte rien, ne prétend à aucune nouvelle mesure."""
        recorded = self._archive.get(request.replay_of) if request.replay_of is not None else None
        if recorded is None:
            refusal = _RefusalError("REPLAY_UNAVAILABLE", "aucune réponse enregistrée")
            return self._refused(request, sha, refusal, None)
        data = recorded.model_dump()
        data.update(
            request_id=request.request_id,
            created_at=self._clock.now(),
            temporal_mode="DECISION_REPLAY",
            temporal_guarantee="RECORDED",
            as_of=request.as_of,
            cost_usd=ZERO,
            attempts=0,
            latency_ms=0,
            shadow=request.shadow,
            data_origin=weakest_origin((recorded.data_origin, request.data_origin)),
            request_sha256=sha,
        )
        return ModelResponse.model_validate(data)

    def _is_cancelled(self, request_id: UUID) -> bool:
        with self._lock:
            return request_id in self._cancelled


def _safe_error_class(value: str) -> str:
    """Classe d'erreur journalisable : caractères sûrs seulement, jamais un message libre."""
    cleaned = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "_.:-") else "_" for ch in value)
    return cleaned[:80]
