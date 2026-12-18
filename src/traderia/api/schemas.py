"""Réponses de l'API de lecture (jalon 4.2) : modèles Pydantic immuables, champs inconnus refusés.

Ce ne sont pas des contrats du noyau : ils ne sont pas figés, leurs schémas JSON sont exportés dans ``schemas/api/``
(``scripts/export_schemas.py``) et le client TypeScript de l'interface en est généré. Toute évolution apparaît donc
dans le diff des schémas.

Règles portées par la forme même des réponses :

- **état de chaque donnée** (``Availability``) : une mesure absente, illisible ou trop ancienne n'est jamais remplacée
  par zéro ni par une valeur fictive ; elle est ``NOT_DEPLOYED``, ``UNAVAILABLE`` ou ``STALE`` ;
- **provenance et horodatage par donnée** : chaque élément nomme sa source (table ou fichier local) et l'instant de sa
  mesure ;
- **aucun numéro de compte, aucun nom de serveur, aucun secret** : ces champs n'existent dans aucun modèle (un test
  parcourt les schémas et les réponses pour le prouver) ;
- montants en chaînes décimales exactes.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from traderia.core.contracts.enums import DataOrigin
from traderia.core.provenance import EnvironmentKind

DecimalText = Annotated[str, Field(pattern=r"^-?[0-9]+(\.[0-9]+)?$", max_length=40)]
AccountRefText = Annotated[str, Field(pattern=r"^xm-demo-[a-z0-9][a-z0-9-]*$", max_length=40)]


class ApiModel(BaseModel):
    # Une réponse sérialisée porte toujours chaque champ (valeur par défaut comprise) : obligatoires dans le schéma.
    model_config = ConfigDict(frozen=True, extra="forbid", json_schema_serialization_defaults_required=True)


class Availability(StrEnum):
    """État d'une donnée, distinct de l'état de l'objet qu'elle décrit."""

    AVAILABLE = "AVAILABLE"  # mesure lue, dans son délai de fraîcheur
    STALE = "STALE"  # mesure lue mais trop ancienne : on ne peut plus s'y fier
    UNKNOWN = "UNKNOWN"  # mesure lue mais état non reconnu : rien n'est démontré
    UNAVAILABLE = "UNAVAILABLE"  # lecture impossible (base injoignable, droit refusé, erreur)
    NOT_DEPLOYED = "NOT_DEPLOYED"  # rien à lire : service jamais démarré, vue non migrée, aucune mesure écrite


class Source(ApiModel):
    """Provenance d'une donnée : la table ou le fichier lu, et la provenance déclarée des lignes s'il y en a une."""

    name: Annotated[str, Field(max_length=80)]
    data_origin: DataOrigin | None = None


class ResponseMeta(ApiModel):
    api_version: Literal["v1"] = "v1"
    generated_at: datetime
    database: Availability
    environment: EnvironmentKind | None
    read_only: Literal[True] = True


# --- environnement ------------------------------------------------------------------------------------------------


class EnvironmentView(ApiModel):
    availability: Availability
    kind: EnvironmentKind | None = None
    declared_at: datetime | None = None
    expected_data_origin: DataOrigin | None = None  # XM_DEMO pour une base OPERATIONAL, SIMULATED pour SIMULATION
    source: Source


class EnvironmentResponse(ApiModel):
    meta: ResponseMeta
    environment: EnvironmentView


# --- services -------------------------------------------------------------------------------------------------------


class ReportedStatus(StrEnum):
    RUNNING = "RUNNING"
    DEGRADED = "DEGRADED"
    STOPPED = "STOPPED"
    UNRECOGNIZED = "UNRECOGNIZED"  # texte écrit par le service hors de la liste connue : non affiché tel quel


class ServiceView(ApiModel):
    """Un compte de service (rôle PostgreSQL). Le texte libre ``detail`` écrit par le service n'est jamais exposé."""

    service: Annotated[str, Field(pattern=r"^tia_[a-z]+$")]
    availability: Availability
    reported_status: ReportedStatus | None = None
    heartbeat_at: datetime | None = None
    heartbeat_age_seconds: Annotated[int, Field(ge=0)] | None = None
    version: Annotated[int, Field(ge=0)] | None = None
    source: Source


class ServicesResponse(ApiModel):
    meta: ResponseMeta
    stale_after_seconds: Annotated[int, Field(gt=0)]
    services: tuple[ServiceView, ...]


# --- intégrité ------------------------------------------------------------------------------------------------------


class ChainState(StrEnum):
    VERIFIED = "VERIFIED"  # empreintes et chaînage recalculés sans écart
    BROKEN = "BROKEN"  # écart détecté : enregistrement modifié, supprimé ou déplacé
    TOO_LONG = "TOO_LONG"  # flux trop long pour une vérification complète à la demande : non démontré
    WITHHELD = "WITHHELD"  # corps inattendu retenu par la base (identifiant possible) : non démontré


class ChainView(ApiModel):
    table: Literal["audit_events", "document_registry", "loss_budget_journal", "checkpoint_log"]
    stream: Annotated[str, Field(max_length=80)]
    availability: Availability
    state: ChainState | None = None
    records: Annotated[int, Field(ge=0)] | None = None
    head_recorded_at: datetime | None = None
    source: Source


class KillSwitchView(ApiModel):
    """État seulement : l'API n'a aucune commande d'arrêt d'urgence."""

    availability: Availability
    level: Annotated[str, Field(pattern=r"^[A-Z_]{2,40}$")] | None = None
    since: datetime | None = None
    recorded_at: datetime | None = None
    source: Source


class QueueView(ApiModel):
    """Agrégats d'une file (vue ``tia.queue_summary``) : jamais le contenu d'un message."""

    queue: Annotated[str, Field(pattern=r"^[a-z][a-z0-9._-]{2,60}$")]
    ready: Annotated[int, Field(ge=0)]
    claimed: Annotated[int, Field(ge=0)]
    dead: Annotated[int, Field(ge=0)]
    oldest_ready_at: datetime | None = None
    lease_expired: bool  # le plus ancien bail réclamé est échu (consommateur arrêté ?), comparé à l'horloge de l'API
    max_attempts_seen: Annotated[int, Field(ge=0)] | None = None


class QueuesView(ApiModel):
    availability: Availability
    queues: tuple[QueueView, ...] = ()
    read_at: datetime | None = None
    source: Source


class IntegrityResponse(ApiModel):
    meta: ResponseMeta
    chains: tuple[ChainView, ...]
    chains_availability: Availability
    kill_switch: KillSwitchView
    queues: QueuesView


# --- comptes et terminaux -------------------------------------------------------------------------------------------


class DeclaredAccount(ApiModel):
    """Ce que le propriétaire a déclaré dans ``config/demo/accounts.yaml`` (local, ignoré par git) : jamais le numéro
    ni le serveur, que l'API ne lit même pas."""

    account_ref: AccountRefText
    approach: Annotated[str, Field(pattern=r"^[A-Z_]{2,40}$")]
    account_type: Annotated[str, Field(pattern=r"^[A-Z0-9_]{2,40}$")]
    account_type_status: Literal["DECLARED_BY_OWNER"] = "DECLARED_BY_OWNER"


class AccountSnapshotView(ApiModel):
    """Dernière photographie écrite par la collecte, réduite en base aux champs affichables
    (``tia.account_snapshot_latest``)."""

    availability: Availability
    captured_at: datetime | None = None
    server_time: datetime | None = None
    age_seconds: Annotated[int, Field(ge=0)] | None = None
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] | None = None
    balance: DecimalText | None = None
    equity: DecimalText | None = None
    margin: DecimalText | None = None
    free_margin: DecimalText | None = None
    margin_mode: Annotated[str, Field(pattern=r"^[A-Z_]{2,40}$")] | None = None
    terminal_connected: bool | None = None
    trade_allowed: bool | None = None
    open_positions: Annotated[int, Field(ge=0)] | None = None
    source: Source


class ServerClockView(ApiModel):
    availability: Availability
    measured_at: datetime | None = None
    offset_seconds: int | None = None
    source: Source


class AccountView(ApiModel):
    account_ref: AccountRefText
    declared: DeclaredAccount | None
    snapshot: AccountSnapshotView
    server_clock: ServerClockView


class AccountsResponse(ApiModel):
    meta: ResponseMeta
    declared_availability: Availability
    stale_after_seconds: Annotated[int, Field(gt=0)]
    accounts: tuple[AccountView, ...]


# --- séances simulées (consultation d'un répertoire fixé par la configuration) ------------------------------------

SessionFileText = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,122}\.json$", max_length=128)]
RText = Annotated[str, Field(pattern=r"^-?\d{1,6}\.\d{2}$", max_length=12)]
StrategyText = Annotated[str, Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9_.\-]+$")]
VersionText = Annotated[str, Field(pattern=r"^[0-9A-Za-z][0-9A-Za-z.+-]{0,31}$")]
InstrumentText = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._#-]{0,31}$")]


class SimulationRefusal(StrEnum):
    """Raison codée du refus d'un fichier : jamais son contenu ni un chiffre."""

    BAD_NAME = "BAD_NAME"  # nom hors du motif : ni lu ni montré
    NOT_REGULAR = "NOT_REGULAR"  # dossier ou lien portant un nom de séance
    TOO_LARGE = "TOO_LARGE"  # au-delà de la taille maximale : non lu
    UNREADABLE = "UNREADABLE"
    NOT_UTF8 = "NOT_UTF8"
    NOT_JSON = "NOT_JSON"
    NOT_SIMULATED_HEADER = "NOT_SIMULATED_HEADER"  # en-tête différent de « session simulée … »
    NOT_SIMULATED_ORIGIN = "NOT_SIMULATED_ORIGIN"  # provenance autre que SIMULATED
    INVALID = "INVALID"  # champ manquant, inconnu ou incohérent
    INCONSISTENT = "INCONSISTENT"  # le compte rendu réécrit diffère du fichier : un chiffre a été changé


class StrategyRefView(ApiModel):
    strategy_id: StrategyText
    version: VersionText


class RuleCountView(ApiModel):
    rule: StrategyText
    count: Annotated[int, Field(gt=0)]


class SimulatedTradeView(ApiModel):
    """Un trade fermé d'une séance simulée, en R : aucun prix, aucun volume, aucun montant."""

    strategy_id: StrategyText
    side: Literal["BUY", "SELL"]
    opened_at: datetime
    closed_at: datetime
    exit_reason: Literal["STOP", "TARGET"]
    r_multiple: RText


class SimulatedSessionView(ApiModel):
    """Une séance simulée revalidée : en-tête « session simulée », provenance ``SIMULATED``, en R seulement."""

    file: SessionFileText
    header: Annotated[str, Field(max_length=200)]
    data_origin: Literal["SIMULATED"]
    seed: Annotated[int, Field(ge=0)]
    symbol: InstrumentText
    timeframe: Literal["M1", "M5", "M15", "H1", "D1"]
    bar_count: Annotated[int, Field(gt=0)]
    strategies: tuple[StrategyRefView, ...]
    intents: Annotated[int, Field(ge=0)]
    signed: Annotated[int, Field(ge=0)]
    sent: Annotated[int, Field(ge=0)]
    refusals: tuple[RuleCountView, ...]
    trades: tuple[SimulatedTradeView, ...]
    trade_count: Annotated[int, Field(ge=0)]
    total_r: RText
    max_drawdown_r: RText
    open_positions: Annotated[int, Field(ge=0)]
    limits: tuple[Annotated[str, Field(max_length=200)], ...]


class RefusedFileView(ApiModel):
    """Un fichier refusé : son nom (absent s'il est hors du motif) et un code, jamais un chiffre."""

    file: SessionFileText | None
    reason: SimulationRefusal


class SimulationsResponse(ApiModel):
    """Séances simulées lues dans le répertoire fixé par ``config/ui/simulations.yaml``, jamais une mesure XM.

    ``NOT_DEPLOYED`` : aucun répertoire configuré ou répertoire absent, donc aucune séance. ``unread_files`` : fichiers
    au-delà du nombre maximal, dits et jamais tronqués en silence ; ``ignored_entries`` : autres entrées, non lues.
    """

    meta: ResponseMeta
    availability: Availability
    source: Source
    max_files: Annotated[int, Field(ge=0)]
    max_file_bytes: Annotated[int, Field(ge=0)]
    sessions: tuple[SimulatedSessionView, ...]
    refused: tuple[RefusedFileView, ...]
    unread_files: Annotated[int, Field(ge=0)]
    ignored_entries: Annotated[int, Field(ge=0)]


class ErrorResponse(ApiModel):
    """Réponse d'erreur : un code fixe, jamais le texte d'une exception."""

    error: Literal["not_found", "method_not_allowed", "forbidden_origin", "bad_request", "internal"]


RESPONSE_MODELS: tuple[type[ApiModel], ...] = (
    EnvironmentResponse,
    ServicesResponse,
    IntegrityResponse,
    AccountsResponse,
    SimulationsResponse,
    ErrorResponse,
)

__all__ = [
    "RESPONSE_MODELS",
    "AccountSnapshotView",
    "AccountView",
    "AccountsResponse",
    "Availability",
    "ChainState",
    "ChainView",
    "DeclaredAccount",
    "EnvironmentResponse",
    "EnvironmentView",
    "ErrorResponse",
    "IntegrityResponse",
    "KillSwitchView",
    "QueueView",
    "QueuesView",
    "RefusedFileView",
    "ReportedStatus",
    "ResponseMeta",
    "RuleCountView",
    "ServerClockView",
    "ServiceView",
    "ServicesResponse",
    "SimulatedSessionView",
    "SimulatedTradeView",
    "SimulationRefusal",
    "SimulationsResponse",
    "Source",
    "StrategyRefView",
]
