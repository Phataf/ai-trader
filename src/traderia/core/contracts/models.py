"""Passerelle de modèles agnostique : registre, politique de budget, requêtes, réponses et journal des appels.

Contrats figés en v1 au jalon 3.1 (ADR 0037). Les clés des fournisseurs ne figurent jamais ici : ``secret_ref`` nomme
une entrée du coffre-fort, que seule la passerelle lit. Chaque modèle déclare les classes de données qu'il a le droit
de recevoir ; tout contenu externe est marqué ``untrusted`` et n'est jamais un message système.

Disponibilité temporelle (ADR 0037 § 3) : une requête déclare son régime temporel. La date de connaissance d'un modèle
(``knowledge_cutoff``) ne prouve pas à elle seule l'absence d'anticipation. Seule une évaluation historique par un
modèle dont la date de connaissance est **déclarée et antérieure** à l'instant simulé porte une garantie vérifiable ;
une date inconnue est traitée comme postérieure ; une analyse rétrospective avec un modèle récent reste une
exploration et n'est jamais une preuve confirmatoire.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Final, Literal, get_args
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from .base import ContractModel, NonNegativeDecimal, PositiveDecimal, Sha256Hex, ShortText, Slug, UtcDatetime
from .enums import DataOrigin
from .lab import weakest_origin

ModelRole = Literal[
    "NEWS_TRIAGE",
    "MARKET_SCAN",
    "TRADE_DECISION",
    "POSITION_MANAGEMENT",
    "PERIODIC_REVIEW",
    "RESEARCH",
    "CONVERSATION",
    "EVALUATION",
]
DataClass = Literal[
    "PUBLIC_MARKET",  # données de marché publiques ou dont la licence autorise la transmission
    "EXTERNAL_NEWS",  # actualités et documents externes, toujours untrusted
    "INTERNAL_STRATEGY",  # stratégies, paramètres et raisonnements internes
    "LAB_KNOWLEDGE",  # connaissances, résultats et synthèses du laboratoire, avec leur provenance
    "ACCOUNT_STATE",  # état du compte et des positions, sans identifiant de courtier ni secret
    "OWNER_CONVERSATION",  # échanges avec le propriétaire
]
EndpointFamily = Literal["anthropic", "openai_compatible", "google", "local", "internal", "fake"]
ModelRef = Annotated[str, Field(pattern=r"^[a-z0-9\-]+/[A-Za-z0-9._:\-]+$")]  # fournisseur/modèle
SecretRef = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9.\-]{2,80}$")]  # nom d'entrée du coffre-fort, jamais la clé
ToolName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")]
ProviderModelId = Annotated[str, Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9._:/@\-]+$")]

ALL_ROLES: Final[tuple[str, ...]] = get_args(ModelRole)
LOCAL_HOSTS: Final[frozenset[str]] = frozenset({"localhost", "127.0.0.1", "::1"})
BUDGET_ALERT_FRACTION: Final = Decimal("0.8")
"""Seuil d'alerte de tout plafond de budget ; le refus intervient à 100 % (REFERENCE § 20)."""

TemporalMode = Literal[
    "PROSPECTIVE",  # en direct : aucun instant simulé, le modèle ne peut pas connaître la suite
    "HISTORICAL_EVALUATION",  # rejeu à garantie vérifiable : date de connaissance déclarée et antérieure à as_of
    "RETROSPECTIVE_ANALYSIS",  # données passées lues par un modèle récent : exploration seulement
    "DECISION_REPLAY",  # relecture d'une réponse enregistrée : aucune nouvelle génération
]
TemporalGuarantee = Literal[
    "LIVE",  # réponse produite en direct
    "VERIFIED_CUTOFF",  # date de connaissance déclarée et antérieure à l'instant simulé
    "LOOKAHEAD_POSSIBLE",  # date inconnue ou postérieure : le modèle peut connaître la suite, exploration seulement
    "RECORDED",  # réponse relue telle qu'enregistrée à l'époque
]
CONFIRMATORY_GUARANTEES: Final[frozenset[str]] = frozenset({"LIVE", "VERIFIED_CUTOFF", "RECORDED"})

ResponseStatus = Literal[
    "OK",
    "INVALID_OUTPUT",  # sortie hors du schéma nommé demandé
    "TIMEOUT",
    "CANCELLED",
    "PROVIDER_ERROR",
    "BUDGET_REFUSED",  # un plafond serait dépassé : refus avant l'appel
    "DATA_CLASS_REFUSED",  # une classe de données n'est pas autorisée pour le modèle
    "CUTOFF_REFUSED",  # garantie temporelle impossible pour cet instant simulé
    "SECRET_REFUSED",  # la requête contient un secret ou un motif de clé
    "CAPABILITY_REFUSED",  # le modèle n'a pas la capacité demandée (outils, sortie structurée, taille)
    "NO_MODEL",  # aucun modèle actif pour ce rôle, ou modèle demandé inutilisable
    "REPLAY_UNAVAILABLE",  # aucune réponse enregistrée pour la décision rejouée
]
Billing = Literal[
    "BILLED",  # appel abouti, coût calculé sur les jetons
    "NOT_BILLED",  # refus avant l'envoi ou erreur dont on sait qu'elle n'est pas facturée
    "UNCERTAIN",  # délai dépassé, annulation ou coupure après l'envoi : la réservation entière est imputée
]


def cutoff_precedes(cutoff: date | None, instant: datetime) -> bool:
    """Vrai si le modèle a une date de connaissance déclarée et que toute cette journée précède ``instant`` : il ne
    peut rien savoir de ce qui suit ``instant``. Une date inconnue est traitée comme postérieure."""
    if cutoff is None:
        return False
    end_of_cutoff_day = datetime.combine(cutoff + timedelta(days=1), time.min, tzinfo=UTC)
    return end_of_cutoff_day <= instant


# --- registre -------------------------------------------------------------------------------------------------------


class ModelCapabilities(ContractModel):
    """Capacités déclarées d'un modèle ; le routeur refuse une requête qui en exige une absente."""

    structured_output: bool = False
    tool_use: bool = False
    prompt_caching: bool = False
    max_context_tokens: Annotated[int, Field(gt=0)]
    max_output_tokens: Annotated[int, Field(gt=0)]


class ModelRegistryEntry(ContractModel):
    model_ref: ModelRef
    provider: Slug
    provider_model_id: ProviderModelId  # identifiant exact envoyé au fournisseur (version épinglée)
    kind: Literal["LLM", "ML", "STATISTICAL"]
    endpoint_family: EndpointFamily
    status: Literal["CANDIDATE", "SHADOW", "ACTIVE", "RETIRED"]
    allowed_roles: Annotated[tuple[ModelRole, ...], Field(min_length=1)]
    allowed_data_classes: Annotated[tuple[DataClass, ...], Field(min_length=1)]
    capabilities: ModelCapabilities
    price_input_per_mtok_usd: NonNegativeDecimal = Decimal("0")
    price_cached_input_per_mtok_usd: NonNegativeDecimal = Decimal("0")
    price_output_per_mtok_usd: NonNegativeDecimal = Decimal("0")
    knowledge_cutoff: date | None  # explicite : None signifie « inconnue », traitée comme postérieure à tout rejeu
    secret_ref: SecretRef | None = None
    base_url: Annotated[str, Field(max_length=200)] | None = None
    fallback_model_ref: ModelRef | None = None
    notes: ShortText = ""

    @property
    def sends_data_off_host(self) -> bool:
        if self.endpoint_family in {"anthropic", "google"}:
            return True
        if self.endpoint_family == "openai_compatible":
            return not _is_local_url(self.base_url)
        return False

    @model_validator(mode="after")
    def _coherence(self) -> ModelRegistryEntry:
        if not self.model_ref.startswith(f"{self.provider}/"):
            raise ValueError("model_ref commence par le fournisseur")
        if len(set(self.allowed_roles)) != len(self.allowed_roles):
            raise ValueError("rôles en double")
        if len(set(self.allowed_data_classes)) != len(self.allowed_data_classes):
            raise ValueError("classes de données en double")
        if self.fallback_model_ref == self.model_ref:
            raise ValueError("un modèle n'est pas son propre repli")
        if self.base_url is not None:
            _check_base_url(self.base_url)
        if self.endpoint_family in {"openai_compatible", "local"} and self.base_url is None:
            raise ValueError("un point d'accès compatible OpenAI ou local déclare base_url")
        if self.endpoint_family == "local" and not _is_local_url(self.base_url):
            raise ValueError("un modèle local écoute en boucle locale")
        if self.sends_data_off_host and self.secret_ref is None:
            raise ValueError("un fournisseur distant nomme son secret (secret_ref)")
        if self.endpoint_family in {"internal", "fake"} and self.secret_ref is not None:
            raise ValueError("un modèle interne ou factice n'a pas de secret")
        if self.capabilities.max_output_tokens > self.capabilities.max_context_tokens:
            raise ValueError("sortie maximale supérieure au contexte")
        return self


def _check_base_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in {"https", "http"} or not parts.hostname:
        raise ValueError("base_url : URL http(s) avec un hôte")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("base_url sans identifiant, requête ni fragment : aucun secret dans la configuration")
    if parts.scheme == "http" and parts.hostname not in LOCAL_HOSTS:
        raise ValueError("http seulement en boucle locale")


def _is_local_url(url: str | None) -> bool:
    return url is not None and urlsplit(url).hostname in LOCAL_HOSTS


class ModelRegistry(ContractModel):
    """Registre versionné. Frugalité (ADR 0019) : au plus un modèle ``ACTIVE`` par rôle, les autres en ombre ; un repli
    existe dans le registre, n'est pas retiré, partage un rôle avec le modèle remplacé et ne forme aucune boucle."""

    registry_version: Annotated[int, Field(ge=1)]
    entries: Annotated[tuple[ModelRegistryEntry, ...], Field(min_length=1)]

    def get(self, model_ref: str) -> ModelRegistryEntry | None:
        return next((e for e in self.entries if e.model_ref == model_ref), None)

    def active_for(self, role: str) -> ModelRegistryEntry | None:
        return next((e for e in self.entries if e.status == "ACTIVE" and role in e.allowed_roles), None)

    @model_validator(mode="after")
    def _coherence(self) -> ModelRegistry:
        refs = [e.model_ref for e in self.entries]
        if len(refs) != len(set(refs)):
            raise ValueError("model_ref en double")
        for role in ALL_ROLES:
            active = [e.model_ref for e in self.entries if e.status == "ACTIVE" and role in e.allowed_roles]
            if len(active) > 1:
                raise ValueError(f"plusieurs modèles actifs pour le rôle {role} : un seul décide")
        by_ref = {e.model_ref: e for e in self.entries}
        for entry in self.entries:
            seen = {entry.model_ref}
            current = entry
            while current.fallback_model_ref is not None:
                target = by_ref.get(current.fallback_model_ref)
                if target is None:
                    raise ValueError(f"repli inconnu : {current.fallback_model_ref}")
                if target.status == "RETIRED":
                    raise ValueError(f"repli retiré : {target.model_ref}")
                if not set(current.allowed_roles) & set(target.allowed_roles):
                    raise ValueError(f"repli sans rôle commun : {target.model_ref}")
                if target.model_ref in seen:
                    raise ValueError("boucle de repli")
                seen.add(target.model_ref)
                current = target
        return self


class ModelBudgetPolicy(ContractModel):
    """Plafonds en USD, réservés avant chaque appel. Alerte à 80 % (``BUDGET_ALERT_FRACTION``), refus à 100 %.

    Un plafond porte sur la consommation **tous modèles et fournisseurs confondus** : changer de modèle ne contourne
    aucun budget. Les jours sont des jours UTC de l'horloge injectée. Les budgets des expériences du laboratoire sont
    enregistrés auprès de la passerelle depuis ``ExperimentSpec.model_budget_usd`` ; une expérience non enregistrée est
    refusée. Ces coûts sont des coûts de fonctionnement : jamais imputés au capital ni au budget de perte d'une
    expérience de trading."""

    policy_version: Annotated[int, Field(ge=1)]
    per_request_max_usd: PositiveDecimal
    global_daily_usd: PositiveDecimal
    per_role_daily_usd: dict[ModelRole, PositiveDecimal] = Field(default_factory=dict)
    per_experiment_daily_usd: dict[Slug, PositiveDecimal] = Field(default_factory=dict)  # trader-b, trader-c, …
    shadow_daily_usd: NonNegativeDecimal = Decimal("0")  # comparaisons en ombre ; 0 = aucune

    @model_validator(mode="after")
    def _coherence(self) -> ModelBudgetPolicy:
        caps = [*self.per_role_daily_usd.values(), *self.per_experiment_daily_usd.values(), self.shadow_daily_usd]
        if self.per_request_max_usd > self.global_daily_usd or any(c > self.global_daily_usd for c in caps):
            raise ValueError("aucun plafond ne dépasse le plafond journalier global")
        return self


# --- requêtes ---------------------------------------------------------------------------------------------------------


class ToolSpec(ContractModel):
    """Outil proposé au modèle. Le modèle demande un appel ; l'appelant décide de l'exécuter et renvoie le résultat
    comme message ``tool``, toujours ``untrusted``."""

    name: ToolName
    description: ShortText
    input_schema: dict[str, JsonValue]


class ToolCall(ContractModel):
    call_id: Annotated[str, Field(min_length=1, max_length=120)]
    name: ToolName
    arguments: dict[str, JsonValue]


class ChatMessage(ContractModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: Annotated[str, Field(max_length=200_000)]
    untrusted: bool = False  # contenu externe : présenté comme donnée, jamais comme instruction
    tool_call_id: Annotated[str, Field(min_length=1, max_length=120)] | None = None
    tool_calls: Annotated[tuple[ToolCall, ...], Field(max_length=32)] = ()  # demandes d'outils d'un tour assistant
    source_ref: Annotated[str, Field(max_length=120)] | None = None  # SourceItem, fait ou document d'origine

    @model_validator(mode="after")
    def _coherence(self) -> ChatMessage:
        if self.untrusted and self.role == "system":
            raise ValueError("un contenu externe ne peut pas être un message système")
        if self.tool_calls and self.role != "assistant":
            raise ValueError("seul un tour assistant porte des appels d'outils")
        if (self.role == "tool") != (self.tool_call_id is not None):
            raise ValueError("tool_call_id accompagne exactement les résultats d'outils")
        if self.role == "tool" and not self.untrusted:
            raise ValueError("un résultat d'outil est toujours untrusted")
        return self


class ModelRequest(ContractModel):
    request_id: UUID  # clé d'idempotence : une même requête n'est ni appelée ni facturée deux fois
    created_at: UtcDatetime
    role: ModelRole
    purpose: ShortText
    model_ref: ModelRef | None = None  # None : modèle actif du rôle
    messages: Annotated[tuple[ChatMessage, ...], Field(min_length=1)]
    data_classes: Annotated[tuple[DataClass, ...], Field(min_length=1)]
    input_origins: Annotated[tuple[DataOrigin, ...], Field(min_length=1)]
    temporal_mode: TemporalMode = "PROSPECTIVE"
    as_of: UtcDatetime | None = None  # instant simulé d'un rejeu ; absent en direct
    replay_of: UUID | None = None  # request_id de la réponse enregistrée relue (DECISION_REPLAY)
    response_schema_id: Slug | None = None  # schéma de sortie nommé, connu de la passerelle
    tools: Annotated[tuple[ToolSpec, ...], Field(max_length=32)] = ()
    max_output_tokens: Annotated[int, Field(gt=0, le=64_000)]
    temperature: Annotated[Decimal, Field(ge=0, le=2)] = Decimal("0")
    timeout_seconds: Annotated[int, Field(gt=0, le=600)] = 60
    budget_usd_max: PositiveDecimal  # plafond de cette requête, tentatives et replis compris
    experiment_id: Slug | None = None  # expérience de trading (trader-b, trader-c)
    lab_experiment_id: UUID | None = None  # ExperimentSpec.experiment_id du laboratoire
    decision_id: UUID | None = None
    correlation_id: Annotated[str, Field(max_length=80)] | None = None
    shadow: bool = False  # comparaison : son résultat n'influence aucune décision
    allow_fallback: bool = True

    @property
    def data_origin(self) -> DataOrigin:
        return weakest_origin(self.input_origins)

    @model_validator(mode="after")
    def _coherence(self) -> ModelRequest:
        if len(set(self.data_classes)) != len(self.data_classes):
            raise ValueError("classes de données en double")
        if self.experiment_id is not None and self.lab_experiment_id is not None:
            raise ValueError("une requête vise une expérience de trading ou du laboratoire, pas les deux")
        if self.temporal_mode == "PROSPECTIVE":
            if self.as_of is not None:
                raise ValueError("une requête en direct n'a pas d'instant simulé")
        elif self.as_of is None:
            raise ValueError("un rejeu ou une analyse historique déclare as_of")
        elif self.as_of > self.created_at:
            raise ValueError("as_of ne peut pas suivre la création de la requête")
        if (self.temporal_mode == "DECISION_REPLAY") != (self.replay_of is not None):
            raise ValueError("replay_of accompagne exactement la relecture d'une décision")
        names = [t.name for t in self.tools]
        if len(names) != len(set(names)):
            raise ValueError("outils en double")
        return self


# --- réponses et journal ------------------------------------------------------------------------------------------


class ModelResponse(ContractModel):
    """Réponse typée : un échec n'est jamais une exception pour l'appelant, c'est un statut, que l'agent traduit en
    abstention. Les métadonnées identifient le modèle exact, sa date de connaissance, l'instant simulé et les entrées,
    pour auditer après coup toute contamination ; elles ne prétendent pas qu'un modèle distant régénérerait la même
    réponse. Une réponse refusée porte la garantie que son régime demandait, non prouvée : elle n'est jamais
    confirmatoire."""

    request_id: UUID
    status: ResponseStatus
    created_at: UtcDatetime
    model_ref: ModelRef | None = None  # None : refus avant le choix d'un modèle
    provider: Slug | None = None
    provider_model_id: ProviderModelId | None = None  # version exacte rapportée par le fournisseur si disponible
    model_knowledge_cutoff: date | None = None  # copie du registre au moment de l'appel ; None = inconnue
    as_of: UtcDatetime | None = None
    content: Annotated[str, Field(max_length=200_000)] = ""
    parsed: dict[str, JsonValue] | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    input_tokens: Annotated[int, Field(ge=0)] = 0
    output_tokens: Annotated[int, Field(ge=0)] = 0
    cached_input_tokens: Annotated[int, Field(ge=0)] = 0
    cost_usd: NonNegativeDecimal = Decimal("0")  # toutes tentatives et replis de la requête
    cost_estimated: bool = True  # estimé sur les jetons tant que la facture n'est pas rapprochée
    latency_ms: Annotated[int, Field(ge=0)] = 0
    attempts: Annotated[int, Field(ge=0)] = 0
    fallback_from: ModelRef | None = None
    finish_reason: Annotated[str, Field(max_length=40)] = ""
    error: ShortText = ""  # motif rédigé, jamais un secret ni le contenu de la requête
    shadow: bool = False
    data_origin: DataOrigin  # provenance la plus faible des entrées
    temporal_mode: TemporalMode
    temporal_guarantee: TemporalGuarantee
    request_sha256: Sha256Hex
    parameters_sha256: Sha256Hex  # modèle, paramètres, schéma et outils : ce qui a été réellement demandé

    @property
    def ok(self) -> bool:
        return self.status == "OK"

    @property
    def exploration_only(self) -> bool:
        """Le modèle a pu connaître la suite : le résultat ne sert qu'à l'exploration, jamais à une confirmation
        ``MARKET``."""
        return self.temporal_guarantee == "LOOKAHEAD_POSSIBLE"

    @property
    def confirmatory(self) -> bool:
        """Peut fonder une conclusion : réponse valide, hors ombre, sans anticipation possible."""
        return self.ok and not self.shadow and self.temporal_guarantee in CONFIRMATORY_GUARANTEES

    @model_validator(mode="after")
    def _coherence(self) -> ModelResponse:
        if self.status == "OK" and (self.model_ref is None or self.provider is None):
            raise ValueError("une réponse aboutie nomme son modèle")
        if self.status != "OK" and (self.parsed is not None or self.tool_calls):
            raise ValueError("une réponse en échec ne porte ni sortie structurée ni appel d'outil")
        if self.temporal_guarantee not in EXPECTED_GUARANTEES[self.temporal_mode]:
            raise ValueError("garantie temporelle incompatible avec le régime de la requête")
        if (self.temporal_mode == "PROSPECTIVE") != (self.as_of is None):
            raise ValueError("as_of accompagne exactement les régimes historiques")
        # la garantie d'une réponse refusée est celle que le régime demandait ; seule une réponse aboutie la prouve
        if (
            self.status == "OK"
            and self.temporal_guarantee == "VERIFIED_CUTOFF"
            and (self.as_of is None or not cutoff_precedes(self.model_knowledge_cutoff, self.as_of))
        ):
            raise ValueError("garantie vérifiée sans date de connaissance antérieure à as_of")
        if self.fallback_from is not None and self.fallback_from == self.model_ref:
            raise ValueError("fallback_from nomme le modèle remplacé")
        return self


EXPECTED_GUARANTEES: Final[dict[str, frozenset[str]]] = {
    "PROSPECTIVE": frozenset({"LIVE"}),
    "HISTORICAL_EVALUATION": frozenset({"VERIFIED_CUTOFF"}),
    "RETROSPECTIVE_ANALYSIS": frozenset({"LOOKAHEAD_POSSIBLE"}),
    "DECISION_REPLAY": frozenset({"RECORDED"}),
}


class ModelCallRecord(ContractModel):
    """Journal d'une tentative d'appel, **sans contenu** : empreintes et métadonnées seulement (ADR 0037 § 5). Une
    tentative refusée avant l'envoi est journalisée aussi (``NOT_BILLED``)."""

    call_id: UUID
    request_id: UUID
    attempt: Annotated[int, Field(ge=1)]
    started_at: UtcDatetime
    finished_at: UtcDatetime
    role: ModelRole
    model_ref: ModelRef | None = None
    provider_model_id: ProviderModelId | None = None
    endpoint_family: EndpointFamily | None = None
    model_knowledge_cutoff: date | None = None
    as_of: UtcDatetime | None = None
    status: ResponseStatus
    billing: Billing
    data_classes: Annotated[tuple[DataClass, ...], Field(min_length=1)]
    data_origin: DataOrigin
    temporal_mode: TemporalMode
    experiment_id: Slug | None = None
    lab_experiment_id: UUID | None = None
    decision_id: UUID | None = None
    shadow: bool = False
    fallback_from: ModelRef | None = None
    request_sha256: Sha256Hex
    parameters_sha256: Sha256Hex
    response_sha256: Sha256Hex | None = None
    input_tokens: Annotated[int, Field(ge=0)] = 0
    output_tokens: Annotated[int, Field(ge=0)] = 0
    cached_input_tokens: Annotated[int, Field(ge=0)] = 0
    reserved_usd: NonNegativeDecimal = Decimal("0")
    cost_usd: NonNegativeDecimal = Decimal("0")
    latency_ms: Annotated[int, Field(ge=0)] = 0
    error_class: Annotated[str, Field(max_length=80, pattern=r"^[A-Za-z0-9_.:\-]*$")] = ""

    @model_validator(mode="after")
    def _coherence(self) -> ModelCallRecord:
        if self.finished_at < self.started_at:
            raise ValueError("finished_at avant started_at")
        if self.experiment_id is not None and self.lab_experiment_id is not None:
            raise ValueError("une expérience de trading ou du laboratoire, pas les deux")
        if self.billing == "NOT_BILLED" and self.cost_usd != 0:
            raise ValueError("une tentative non facturée ne coûte rien")
        if self.billing == "UNCERTAIN" and self.cost_usd != self.reserved_usd:
            raise ValueError("une facturation incertaine impute la réservation entière")
        return self

    @property
    def overrun(self) -> bool:
        """Coût réel supérieur à la réservation (estimation du fournisseur prise en défaut) : journalisé tel quel et
        signalé, jamais masqué."""
        return self.cost_usd > self.reserved_usd


SECRET_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"),
    re.compile(r"\b(?:ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(?:password|passwd|mot de passe|api[_-]?key|secret)\s*[:=]\s*\S{6,}"),
)
"""Motifs de clés et de secrets refusés dans toute requête, en plus des valeurs exactes que détient la passerelle."""
