"""Passerelle de modèles : implémentation de ``ModelGatewayPort`` (ADR 0037).

Ordre de traitement d'une requête :

1. idempotence par ``request_id`` (même réponse, aucun nouvel appel, aucune nouvelle facturation) ;
2. relecture d'une décision enregistrée (``DECISION_REPLAY``), sans nouvelle génération ;
3. garde des secrets à l'entrée : motifs de clé connus, et valeurs détenues une fois le coffre lu ;
4. choix du modèle : demandé, ou actif du rôle ; refus des rôles, classes de données, capacités et garanties
   temporelles non satisfaits ; un refus de politique ne déclenche jamais de repli ;
5. pour chaque tentative : réservation du coût maximal contre tous les plafonds, appel, régularisation (coût constaté,
   réservation entière si la facturation est incertaine, rien si le refus précède l'envoi), journal de l'appel et
   ``CostEntry`` ; le coffre n'est lu qu'après une réservation acceptée, juste avant l'envoi, pour la seule clé du
   fournisseur de la tentative, une fois par clé ; la garde compare alors les valeurs exactes détenues, puis ce qui a
   été admis à la réservation (tarif daté) est revu à l'instant de l'envoi ; un refus à ce moment libère la
   réservation, sans facturation, et rien ne part ;
6. nouvelle tentative pour un échec transitoire, puis repli déclaré et tracé (``fallback_from``). Pour un modèle
   **distant**, donc payant : aucune relance ni repli après une facturation incertaine, et aucun repli qui ne soit
   qualifié à l'avance (``qualified_fallbacks``) ; un refus du compte (clé, crédit, plafond) arrête la requête ;
7. validation de la sortie structurée ; une sortie invalide est un statut, jamais une exception.

Un échec de régularisation au grand livre, ou d'écriture du journal des appels ou des coûts (ligne impossible à
construire comprise), ferme la passerelle : la requête rend un statut, jamais une exception, sa réponse n'est pas
rendue, et plus aucun appel ne part avant un redémarrage. Le montant réservé ou inscrit reste compté. Un appel déjà
parti ne se rappelle pas. Ce verrou est en mémoire : il ne survit pas au redémarrage. Un échec de réservation n'est pas
encore couvert.

Un modèle distant n'est utilisable que si sa famille figure dans ``remote_hosts`` (Anthropic seul aujourd'hui), vers
l'hôte officiel seulement, et si un relevé de tarifs daté et valable couvre son prix. Une famille désactivée ne fait
lire aucun secret et n'ouvre aucune connexion. Ajouter un fournisseur demande un adaptateur et un réglage, rien ici.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from functools import partial
from types import MappingProxyType
from typing import Any, Final
from urllib.parse import urlsplit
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
from traderia.observability.logging import get_logger

from .budget import BudgetLedger, BudgetScope, SpendBound
from .envelopes import EnvelopeError, check_scope
from .guard import SecretGuard, parameters_sha256, request_sha256, text_sha256
from .pricing import actual_cost, input_token_bound, price_unknown, reservation_for, zero_remote_estimate
from .providers.base import (
    Effort,
    PreparedCall,
    ProviderAdapter,
    ProviderError,
    ProviderRejectedError,
    ProviderResult,
    prepare_call,
)
from .schemas import OutputSchemaRegistry, OutputValidationError
from .sinks import CallSink, CostSink, ProviderRefSink, ResponseArchive
from .spend_authorization import SpendGate
from .tariffs import TariffSheet

ZERO = Decimal("0")
_CLOSED: Final = "aucun nouvel appel ne part avant correction et redémarrage de la passerelle"
JOURNAL_DOWN: Final = f"journal des appels en échec : {_CLOSED}"
LEDGER_DOWN: Final = f"grand livre en échec : {_CLOSED}"
ENABLED_REMOTE_HOSTS: Final[Mapping[str, str]] = MappingProxyType({"anthropic": "api.anthropic.com"})
"""Familles distantes éligibles à une activation future, avec leur seul hôte admis. Éligible ne veut pas dire autorisé :
le budget payant reste à zéro."""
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
    remote_hosts: Mapping[str, str] = field(default_factory=lambda: ENABLED_REMOTE_HOSTS)
    # couples (modèle demandé, repli) qualifiés à l'avance ; vide : un modèle payant n'en remplace jamais un autre
    qualified_fallbacks: frozenset[tuple[str, str]] = frozenset()
    # niveau d'effort par rôle, le même pour tout modèle comparé dans ce rôle ; il entre dans l'empreinte des paramètres
    effort_by_role: Mapping[str, Effort] = field(default_factory=dict)


class _ClosedError(ProviderError):
    """Passerelle fermée : la requête s'arrête, sans rendre de réponse ni relancer. Rien n'est facturé quand elle
    est levée avant l'envoi."""

    billing = "NOT_BILLED"
    stops_request = True

    def __init__(self, reason: str) -> None:
        super().__init__("gateway:closed")
        self.reason = reason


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
class _Reserved:
    """Réservation acceptée : son identifiant (celui de la tentative), son montant, ce qu'elle vise et les montants
    signés qui l'ont bornée (``None`` pour un modèle du poste à coût nul, qui ne demande rien)."""

    call_id: UUID
    amount: Decimal
    scope: BudgetScope
    bound: SpendBound | None


@dataclass(frozen=True, slots=True)
class _Attempt:
    cost: Decimal
    billing: Billing
    record: ModelCallRecord | None = None  # None : ligne impossible à construire, la passerelle est alors fermée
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
        spend_gate: SpendGate,
        settings: GatewaySettings | None = None,
        tariffs: TariffSheet | None = None,
        sleep: Callable[[float], None] = time.sleep,
        provider_ref_sink: ProviderRefSink | None = None,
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
        self._tariffs = tariffs
        self._registry = registry
        self._ledger = ledger
        self._adapters = dict(adapters)
        self._secrets = secrets
        self._schemas = schemas
        self._clock = clock
        self._calls = call_sink
        self._costs = cost_sink
        self._archive = archive
        self._provider_refs = provider_ref_sink
        self._log = get_logger("traderia.models_gateway")
        self._per_request_max = per_request_max_usd
        self._spend_gate = spend_gate  # ADR 0041 : relu avant chaque réservation payante, sans mémoire
        self._sleep = sleep
        # le coffre n'est pas lu ici : un budget à zéro ou un refus de politique ne lit jamais une clé
        self._keys: dict[str, SecretValue] = {}  # clés lues, une par fournisseur réellement appelé
        self._entry_guard = SecretGuard()  # motifs, puis valeurs des clés déjà lues
        self._held_guard = self._entry_guard
        self._lock = threading.Lock()
        self._done: dict[UUID, tuple[str, ModelResponse]] = {}
        self._inflight: dict[UUID, _Inflight] = {}
        self._cancelled: set[UUID] = set()
        self._down: str | None = None  # motif posé au premier échec d'écriture, sous verrou, jamais retiré

    def _key_for(self, entry: ModelRegistryEntry) -> SecretValue | None:
        """Clé du seul fournisseur de cette tentative. Le coffre n'est lu qu'ici, après une réservation acceptée et
        avant l'envoi, au plus une fois par clé, sous verrou : jamais à la construction, jamais la clé d'un autre
        fournisseur ni d'un fournisseur désactivé (refusé avant par la politique). Absente : ``None``, relue à la
        tentative suivante. Une clé lue reste en mémoire jusqu'à l'arrêt : une rotation demande un redémarrage."""
        ref = entry.secret_ref
        if ref is None:
            return None
        with self._lock:
            key = self._keys.get(ref)
            if key is None and self._secrets.exists(ref):
                key = self._secrets.get(ref)
                self._keys[ref] = key
                self._held_guard = SecretGuard(self._keys.values())
                self._entry_guard = self._held_guard  # les valeurs lues sont aussi refusées dès l'entrée
            return key

    def _lapsed_at_send(self, entry: ModelRegistryEntry, reserved: _Reserved) -> tuple[str, str] | None:
        """Ce qui a été admis à la réservation, revu à l'instant de l'envoi : un tarif qui a cessé de valoir entre-temps
        (changement de jour UTC), puis l'autorisation de dépense signée (ADR 0041, décision V17-k : retirée, révoquée
        ou échue depuis la réservation), et ses montants, qui doivent encore couvrir ceux de la réservation (texte du
        propriétaire du 17/12, 15:42). Rend la classe d'erreur et le motif, ou ``None``."""
        if entry.sends_data_off_host:
            stale = "absent" if self._tariffs is None else self._tariffs.refusal(entry, self._clock.now())
            if stale is not None:
                return f"budget:send-{stale}", f"relevé de tarifs non valable à l'envoi ({stale}) : rien n'est parti"
        if not entry.sends_data_off_host and reserved.amount <= 0:
            return None  # modèle du poste à coût nul : rien n'a été demandé à la réservation, rien à revoir
        granted = self._spend_gate.authorize(reserved.scope)
        if isinstance(granted, str):
            return (
                "budget:send-authorization",
                f"autorisation signée non valable à l'envoi : {granted} ; rien n'est parti",
            )
        if reserved.bound is None or not granted.covers(reserved.bound):
            return (
                "budget:send-caps-lowered",
                "montants signés changés depuis la réservation, qu'ils ne couvrent plus : rien n'est parti",
            )
        return None

    def _disabled(self, entry: ModelRegistryEntry) -> bool:
        """Fournisseur distant non éligible, ou adresse qui n'est pas celle du fournisseur."""
        if not entry.sends_data_off_host:
            return False
        host = self._settings.remote_hosts.get(entry.endpoint_family)
        if host is None:
            return True
        if entry.base_url is None:
            return False
        parts = urlsplit(entry.base_url)
        return parts.scheme != "https" or parts.hostname != host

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
        down = self._closed_reason()
        if down is not None:
            return self._blocked(request, sha, down)
        schema: dict[str, Any] | None = None
        schema_json: str | None = None
        schema_id = request.response_schema_id
        try:
            violation = self._entry_guard.violation(request)
            if violation is not None:
                raise _RefusalError("SECRET_REFUSED", violation)
            if schema_id is not None:
                if schema_id not in self._schemas:
                    raise _RefusalError("CAPABILITY_REFUSED", f"schéma de sortie inconnu : {schema_id}")
                schema = self._schemas.json_schema(schema_id)
                schema_json = self._schemas.json_schema_text(schema_id)
            primary = self._primary(request)
            guarantee = self._check_policy(primary, request, schema_json)
        except _RefusalError as refusal:
            return self._refused(request, sha, refusal, schema_json)
        ctx = _Context(
            request=request,
            sha=sha,
            primary=primary,
            guarantee=guarantee,
            call=prepare_call(request, schema_id, schema, schema_json, self._settings.effort_by_role.get(request.role)),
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

    def _check_policy(
        self, entry: ModelRegistryEntry, request: ModelRequest, schema_json: str | None
    ) -> TemporalGuarantee:
        if self._disabled(entry):
            raise _RefusalError("NO_MODEL", "fournisseur distant désactivé ou adresse non officielle", entry)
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
        if input_token_bound(request, schema_json) + request.max_output_tokens > caps.max_context_tokens:
            raise _RefusalError("CAPABILITY_REFUSED", "requête trop longue pour la limite déclarée du modèle", entry)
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
        remote = entry.sends_data_off_host or ctx.primary.sends_data_off_host
        if remote and (ctx.primary.model_ref, entry.model_ref) not in self._settings.qualified_fallbacks:
            return False
        try:
            return self._check_policy(entry, ctx.request, ctx.call.schema_json) == ctx.guarantee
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
                try:
                    api_key = self._key_for(entry)
                except BaseException:  # coffre illisible : rien n'est parti, la réservation ne reste pas pendante
                    self._settle(reserved.call_id, ZERO, "NOT_BILLED")
                    self._record_refusal(
                        ctx,
                        entry=entry,
                        call_id=reserved.call_id,
                        error_class="secret_unreadable",
                        status="PROVIDER_ERROR",
                    )
                    raise
                refused = self._refused_before_send(ctx, entry=entry, reserved=reserved)
                if refused is not None:
                    return refused
                attempt = self._attempt(
                    ctx, entry=entry, call_id=reserved.call_id, reservation=reserved.amount, api_key=api_key
                )
                ctx.spent += attempt.cost
                if attempt.result is not None:
                    return self._success(ctx, entry=entry, attempt=attempt, result=attempt.result)
                if attempt.error is None:
                    raise GatewayInvariantError("tentative sans résultat ni erreur")
                last_status = attempt.error.status
                last_reason = (
                    attempt.error.reason if isinstance(attempt.error, _ClosedError) else attempt.error.error_class
                )
                paid_twice = entry.sends_data_off_host and attempt.billing == "UNCERTAIN"
                if attempt.error.stops_request or paid_twice:
                    return self._final(ctx, entry=entry, status=last_status, reason=last_reason)
                if not attempt.error.retryable:
                    break
                if n + 1 < self._settings.max_attempts_per_model:
                    self._sleep(self._settings.backoff_seconds * (2**n))
        return self._final(ctx, entry=last_entry, status=last_status, reason=last_reason)

    def _refused_before_send(
        self, ctx: _Context, *, entry: ModelRegistryEntry, reserved: _Reserved
    ) -> ModelResponse | None:
        """Derniers contrôles, réservation faite et clé lue : valeur détenue dans la requête, puis tarif et autorisation
        signée revus à l'instant de l'envoi. Un refus libère la réservation, sans facturation, et rien ne part."""
        call_id = reserved.call_id
        violation = self._held_guard.violation(ctx.request)
        if violation is not None:
            self._settle(call_id, ZERO, "NOT_BILLED")
            self._record_refusal(
                ctx, entry=entry, call_id=call_id, error_class="secret:held-value", status="SECRET_REFUSED"
            )
            return self._final(ctx, entry=entry, status="SECRET_REFUSED", reason=violation)
        lapsed = self._lapsed_at_send(entry, reserved)
        if lapsed is None:
            return None
        self._settle(call_id, ZERO, "NOT_BILLED")
        error_class, reason = lapsed
        self._record_refusal(ctx, entry=entry, call_id=call_id, error_class=error_class)
        return self._final(ctx, entry=entry, status="BUDGET_REFUSED", reason=reason)

    def _unpriced(self, ctx: _Context, *, entry: ModelRegistryEntry, call_id: UUID) -> str | None:
        """Coût non garanti avant toute estimation : prix distant inconnu ou relevé de tarifs non valable. Rend le motif
        d'un refus, journalisé sans facturation, ou ``None``."""
        if price_unknown(entry):  # défense en profondeur : déjà refusé au démarrage
            self._record_refusal(ctx, entry=entry, call_id=call_id, error_class="budget:price-unknown")
            return "prix du modèle distant non déclaré : coût inconnu, jamais traité comme gratuit"
        if entry.sends_data_off_host:
            stale = "absent" if self._tariffs is None else self._tariffs.refusal(entry, self._clock.now())
            if stale is not None:
                self._record_refusal(ctx, entry=entry, call_id=call_id, error_class=f"budget:tariff-{stale}")
                return f"relevé de tarifs non valable ({stale}) : coût non garanti, appel refusé"
        return None

    def _reserve(self, ctx: _Context, *, entry: ModelRegistryEntry) -> _Reserved | str:
        """Réserve le coût maximal de la tentative ; rend le motif d'un refus, journalisé sans facturation."""
        request = ctx.request
        call_id = uuid7()
        unpriced = self._unpriced(ctx, entry=entry, call_id=call_id)
        if unpriced is not None:
            return unpriced
        reservation = reservation_for(entry, request, ctx.call.schema_json)
        if zero_remote_estimate(entry, reservation):
            self._record_refusal(ctx, entry=entry, call_id=call_id, error_class="budget:remote-zero-estimate")
            return "appel distant estimé à coût nul : jamais traité comme gratuit, appel refusé"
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
        bound = self._spend_bound(ctx, entry=entry, call_id=call_id, scope=scope, reservation=reservation)
        if isinstance(bound, str):
            return bound
        refused = self._ledger.reserve(call_id, scope, reservation, bound)
        if refused is not None:
            self._record_refusal(ctx, entry=entry, call_id=call_id, error_class=f"budget:{refused.key[0]}")
            return refused.reason
        return _Reserved(call_id=call_id, amount=reservation, scope=scope, bound=bound)

    def _spend_bound(
        self, ctx: _Context, *, entry: ModelRegistryEntry, call_id: UUID, scope: BudgetScope, reservation: Decimal
    ) -> SpendBound | str | None:
        """Enveloppe de l'appel, puis autorisation signée relue avant toute réservation payante (ADR 0041) : ses
        montants bornent la réservation dans le grand livre. Seul un modèle du poste à coût nul ne demande rien
        (``None``) : un modèle distant la demande toujours, quel que soit son coût estimé."""
        try:
            check_scope(scope)
        except EnvelopeError as exc:
            self._record_refusal(ctx, entry=entry, call_id=call_id, error_class="budget:envelope")
            return str(exc)
        if reservation <= 0 and not entry.sends_data_off_host:
            return None
        granted = self._spend_gate.authorize(scope)
        if isinstance(granted, str):
            self._record_refusal(ctx, entry=entry, call_id=call_id, error_class="budget:authorization")
        return granted

    def _attempt(
        self,
        ctx: _Context,
        *,
        entry: ModelRegistryEntry,
        call_id: UUID,
        reservation: Decimal,
        api_key: SecretValue | None,
    ) -> _Attempt:
        started = self._clock.now()
        t0 = time.perf_counter()
        sent = False
        result: ProviderResult | None = None
        error: ProviderError | None = None
        try:
            if entry.secret_ref is not None and api_key is None:
                raise ProviderRejectedError("secret_absent")  # avant tout envoi : réservation libérée, non facturée
            adapter = self._adapters[entry.endpoint_family]
            # dernière lecture avant l'envoi, sous le verrou qui la pose : un appel part avant l'échec ou pas du tout
            down = self._closed_reason()
            if down is not None:
                raise _ClosedError(down)
            sent = True
            result = adapter.invoke(entry, ctx.request, ctx.call, api_key)
        except ProviderError as exc:
            error = exc
        except BaseException:
            # annulation (KeyboardInterrupt, arrêt du service) ou erreur inattendue : la réservation ne reste jamais
            # pendante ; imputation entière si la demande a pu partir, puis journal, puis propagation
            cost = reservation if sent else ZERO
            self._settle(call_id, cost, "UNCERTAIN" if sent else "NOT_BILLED")
            self._journal_call(
                call_id,
                partial(
                    self._call_record,
                    ctx,
                    entry=entry,
                    call_id=call_id,
                    timing=(started, t0),
                    money=(reservation, cost),
                    outcome=("CANCELLED", "UNCERTAIN" if sent else "NOT_BILLED", "interrupted"),
                ),
            )
            raise
        cost, status, billing, closed = self._outcome(
            entry, call_id, reservation=reservation, sent=sent, result=result, error=error
        )
        if not self._settle(call_id, cost, billing):
            closed = LEDGER_DOWN
        record = self._journal_call(
            call_id,
            partial(
                self._call_record,
                ctx,
                entry=entry,
                call_id=call_id,
                timing=(started, t0),
                money=(reservation, cost),
                outcome=(status, billing, error.error_class if error else ""),
                result=result,
            ),
        )
        if record is None or (cost > 0 and not self._journal_cost(ctx.request, entry, record)):
            closed = closed or JOURNAL_DOWN
        self._link_provider_ref(call_id, result, error)  # après le coût : il n'en dépend jamais
        if closed is not None:  # ni rendue, ni relancée
            return _Attempt(cost=cost, billing=billing, record=record, error=_ClosedError(closed))
        return _Attempt(cost=cost, billing=billing, record=record, result=result, error=error)

    def _outcome(
        self,
        entry: ModelRegistryEntry,
        call_id: UUID,
        *,
        reservation: Decimal,
        sent: bool,
        result: ProviderResult | None,
        error: ProviderError | None,
    ) -> tuple[Decimal, ResponseStatus, Billing, str | None]:
        """Coût, statut et facturation de la tentative ; le dernier champ est le motif de fermeture quand le coût d'une
        réponse ne se calcule pas : la réservation entière est alors imputée, facturation incertaine."""
        if result is None:
            if error is None:
                raise GatewayInvariantError("appel sans résultat ni erreur")
            uncertain = error.billing == "UNCERTAIN" and sent
            return reservation if uncertain else ZERO, error.status, "UNCERTAIN" if uncertain else "NOT_BILLED", None
        step = partial(actual_cost, entry, result.input_tokens, result.output_tokens, result.cached_input_tokens)
        cost, _ = self._guarded(step, call_id, JOURNAL_DOWN, "model_journal_unwritten")
        if cost is None:
            return reservation, "PROVIDER_ERROR", "UNCERTAIN", JOURNAL_DOWN
        return cost, "OK", "BILLED", None

    def _link_provider_ref(self, call_id: UUID, result: ProviderResult | None, error: ProviderError | None) -> None:
        """Range l'identifiant de requête du fournisseur, s'il en a rendu un, à part du journal des appels.

        - Une valeur qui contient une clé détenue ou un motif de clé n'est jamais gardée : la référence est inconnue.
        - Un échec d'écriture ne touche ni le journal, ni le coût, ni le grand livre, déjà écrits, et ne déclenche
          aucun nouvel envoi : la référence est marquée inconnue, et l'échec est journalisé sans valeur ni message.
        - Un second identifiant pour le même appel est signalé ; le registre n'écrase rien."""
        if self._provider_refs is None:
            return
        ref = result.provider_request_id if result is not None else error.provider_request_id if error else None
        if ref is None:
            return
        if self._held_guard.flags(ref):
            self._mark_ref_unknown(call_id)
            return
        try:
            outcome = self._provider_refs.record_ref(call_id, ref)
        except Exception as exc:  # jamais silencieux : journalisé sans valeur ni message, puis marqué inconnu
            self._log.warning("provider_ref_unrecorded", call_id=str(call_id), error_type=type(exc).__name__)
            self._mark_ref_unknown(call_id)
            return
        if outcome == "CONFLICT":
            self._log.warning("provider_ref_conflict", call_id=str(call_id))

    def _mark_ref_unknown(self, call_id: UUID) -> None:
        if self._provider_refs is None:
            return
        try:
            self._provider_refs.mark_unknown(call_id)
        except Exception as exc:  # jamais silencieux : journalisé sans valeur ni message
            self._log.warning("provider_ref_unknown_unrecorded", call_id=str(call_id), error_type=type(exc).__name__)

    # --- journal et coûts -------------------------------------------------------------------------------------------

    def _closed_reason(self) -> str | None:
        with self._lock:
            return self._down

    def _guarded[T](self, step: Callable[[], T], call_id: UUID, down: str, event: str) -> tuple[T | None, bool]:
        """Exécute une écriture, ou la construction de ce qu'elle écrit. Un échec ferme la passerelle aux nouveaux
        appels sans devenir une exception pour l'appelant ; son message, qui peut citer des valeurs, n'est pas
        journalisé."""
        try:
            return step(), True
        except Exception as exc:  # jamais silencieux : journalisé sans valeur ni message, puis appels bloqués
            with self._lock:
                self._down = self._down or down
            self._log.error(event, call_id=str(call_id), error_type=type(exc).__name__)
            return None, False

    def _settle(self, call_id: UUID, cost: Decimal, billing: Billing) -> bool:
        """Régularise la réservation. En échec, elle reste pendante et entièrement retenue."""
        step = partial(self._ledger.settle, call_id, cost, billing)
        return self._guarded(step, call_id, LEDGER_DOWN, "model_ledger_unsettled")[1]

    def _journal_call(self, call_id: UUID, build: Callable[[], ModelCallRecord]) -> ModelCallRecord | None:
        """Construit puis écrit la ligne. Rend la ligne construite et écrite, sinon ``None``."""

        def write() -> ModelCallRecord:
            record = build()
            self._calls.record_call(record)
            return record

        return self._guarded(write, call_id, JOURNAL_DOWN, "model_journal_unwritten")[0]

    def _journal_cost(self, request: ModelRequest, entry: ModelRegistryEntry, record: ModelCallRecord) -> bool:
        def write() -> None:
            self._costs.record_cost(self._cost_entry(request, entry, record))

        return self._guarded(write, record.call_id, JOURNAL_DOWN, "model_journal_unwritten")[1]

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
            parameters_sha256=parameters_sha256(entry, request, ctx.call.schema_json, ctx.call.effort),
            response_sha256=text_sha256(result.text) if result else None,
            input_tokens=result.input_tokens if result else 0,
            output_tokens=result.output_tokens if result else 0,
            cached_input_tokens=result.cached_input_tokens if result else 0,
            reserved_usd=reservation,
            cost_usd=cost,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            error_class=_safe_error_class(error_class),
        )

    def _record_refusal(
        self,
        ctx: _Context,
        *,
        entry: ModelRegistryEntry,
        call_id: UUID,
        error_class: str,
        status: ResponseStatus = "BUDGET_REFUSED",
    ) -> None:
        self._journal_call(
            call_id,
            partial(
                self._call_record,
                ctx,
                entry=entry,
                call_id=call_id,
                timing=(self._clock.now(), time.perf_counter()),
                money=(ZERO, ZERO),
                outcome=(status, "NOT_BILLED", error_class),
            ),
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
        record = attempt.record
        if record is None:
            raise GatewayInvariantError("réponse sans ligne de journal")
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
            provider_model_id=record.provider_model_id,
            model_knowledge_cutoff=entry.knowledge_cutoff,
            as_of=ctx.request.as_of,
            content=result.text,
            parsed=parsed,
            tool_calls=result.tool_calls if status == "OK" else (),
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            cached_input_tokens=result.cached_input_tokens,
            cost_usd=ctx.spent,
            latency_ms=record.latency_ms,
            attempts=ctx.attempts,
            fallback_from=ctx.fallback_from(entry),
            finish_reason=result.finish_reason[:40],
            error=error,
            shadow=ctx.request.shadow,
            data_origin=ctx.request.data_origin,
            temporal_mode=ctx.request.temporal_mode,
            temporal_guarantee=ctx.guarantee,
            request_sha256=ctx.sha,
            parameters_sha256=record.parameters_sha256,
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
            parameters_sha256=parameters_sha256(entry, ctx.request, ctx.call.schema_json, ctx.call.effort),
        )

    def _refused(
        self, request: ModelRequest, sha: str, refusal: _RefusalError, schema_json: str | None
    ) -> ModelResponse:
        entry = refusal.entry
        now = self._clock.now()
        params = parameters_sha256(entry, request, schema_json)
        call_id = uuid7()
        self._journal_call(
            call_id,
            partial(
                ModelCallRecord,
                call_id=call_id,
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
            ),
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

    def _blocked(self, request: ModelRequest, sha: str, reason: str) -> ModelResponse:
        """Passerelle fermée : rien n'est réservé, lu dans le coffre, envoyé ni journalisé."""
        return ModelResponse(
            request_id=request.request_id,
            status="PROVIDER_ERROR",
            created_at=self._clock.now(),
            as_of=request.as_of,
            error=reason,
            shadow=request.shadow,
            data_origin=request.data_origin,
            temporal_mode=request.temporal_mode,
            temporal_guarantee=NOMINAL_GUARANTEE[request.temporal_mode],
            request_sha256=sha,
            parameters_sha256=parameters_sha256(None, request, None),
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
