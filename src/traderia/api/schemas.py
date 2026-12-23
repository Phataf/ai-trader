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
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, WithJsonSchema, model_validator

from traderia.core.contracts.enums import DataOrigin
from traderia.core.contracts.events import AuditCategory
from traderia.core.provenance import EnvironmentKind
from traderia.core.simulated_sessions import EndKind

DecimalText = Annotated[str, Field(pattern=r"^-?[0-9]+(\.[0-9]+)?$", max_length=40)]
AccountRefText = Annotated[str, Field(pattern=r"^xm-demo-[a-z0-9][a-z0-9-]*$", max_length=40)]
SIMULATED_ACCOUNT_PATTERN = r"^sim-s(0[1-9]|[1-9][0-9])$"  # compte d'une session simulée
SimulatedAccountText = Annotated[str, Field(pattern=SIMULATED_ACCOUNT_PATTERN)]
# Compte d'une ligne de la chaîne simulée : compte d'une session simulée, ou référence de compte de démo.
ChainAccountText = Annotated[
    str, Field(pattern=r"^(xm-demo-[a-z0-9][a-z0-9-]*|sim-s(0[1-9]|[1-9][0-9]))$", max_length=40)
]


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
    # dernier battement du service de contrôle : confirme un niveau ``AVAILABLE``, seulement daté quand ``STALE``
    service_beat_at: datetime | None = None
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


# --- mandats et risques (consultation, arbitrage de la coordination du 2026-12-18) ----------------------------------

SlugText = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_.\-]+$", min_length=2, max_length=64)]
UpperText = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{1,40}$")]
SymbolText = Annotated[str, Field(pattern=r"^[A-Za-z0-9._#\-]+$", min_length=1, max_length=32)]


class DocumentStatus(StrEnum):
    """État d'un document signé à l'instant de la lecture, sur l'horloge de l'API."""

    IN_FORCE = "IN_FORCE"  # mandat de démo en vigueur, sur un registre vérifié
    PENDING = "PENDING"  # version enregistrée dont la prise d'effet n'est pas arrivée
    NOT_STARTED = "NOT_STARTED"  # en effet, mais avant ``valid_from``
    EXPIRED = "EXPIRED"  # ``valid_until`` passé : jamais en vigueur
    UNPROVEN = "UNPROVEN"  # registre non vérifié, corps retenu ou illisible : rien n'est démontré
    REAL_LOCKED = "REAL_LOCKED"  # mandat réel : jamais affiché en vigueur, le réel est verrouillé (ADR 0006)


class RiskLimitsView(ApiModel):
    """Limites signées d'un mandat (``RiskLimits``), montants et fractions en chaînes décimales exactes."""

    risk_per_trade: DecimalText
    max_open_risk_multiple: DecimalText
    max_positions: Annotated[int, Field(ge=1)]
    max_trades_per_day: Annotated[int, Field(ge=1)]
    pause_after_consecutive_losses: Annotated[int, Field(ge=1)]
    pause_minutes: Annotated[int, Field(ge=0)]
    capital_floor: DecimalText
    max_margin_fraction: DecimalText
    max_spread_multiple: DecimalText


class MandateView(ApiModel):
    """Une version d'un mandat signé, lue dans le registre expurgé. Un compte autre qu'un compte de démo n'est pas
    exposé (``account_refs`` vide pour un mandat réel)."""

    mandate_id: SlugText
    version: Annotated[int, Field(ge=1)]
    mode: Literal["DEMO", "REAL"]
    status: DocumentStatus
    account_refs: tuple[AccountRefText, ...]
    simulated_account_refs: tuple[SimulatedAccountText, ...] = ()  # base de simulation seulement
    withheld_account_refs: Annotated[int, Field(ge=0)] = 0  # non affichés, base de simulation
    valid_from: datetime
    valid_until: datetime
    issued_at: datetime
    signed_at: datetime
    received_at: datetime
    effective_at: datetime
    key_id: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9\-]{2,40}$")]
    envelope_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    limits: RiskLimitsView
    capital_reference: DecimalText
    loss_budget_total_usd: DecimalText | None = None
    loss_budget_per_cycle_usd: DecimalText | None = None
    allowed_asset_classes: tuple[UpperText, ...]
    allowed_approaches: tuple[UpperText, ...]
    allowed_horizons: tuple[UpperText, ...]
    allowed_strategies: tuple[SlugText, ...]
    allowed_symbols: tuple[SymbolText, ...] | None = None  # None : univers dynamique filtré chaque jour


class MandatesResponse(ApiModel):
    """Mandats signés (flux ``control.mandates``). ``availability`` n'est ``AVAILABLE`` que si le flux est vérifié et
    chaque corps lisible ; sinon aucun mandat n'est « en vigueur ». Les brouillons n'ont aucune source
    opérationnelle."""

    meta: ResponseMeta
    availability: Availability
    chain_state: ChainState | None = None
    records: Annotated[int, Field(ge=0)] | None = None
    withheld_records: Annotated[int, Field(ge=0)] = 0
    unreadable_records: Annotated[int, Field(ge=0)] = 0
    mandates: tuple[MandateView, ...]
    drafts_availability: Availability
    source: Source


class LimitUsageView(ApiModel):
    """Une limite d'un mandat en vigueur et sa consommation. ``used`` vaut ``None`` quand rien ne l'a lue (positions et
    trades ne sont pas accordés à l'interface) : jamais zéro."""

    limit: Literal[
        "risk_per_trade",
        "max_open_risk_multiple",
        "max_positions",
        "max_trades_per_day",
        "max_margin_fraction",
        "capital_floor",
        "loss_budget_total_usd",
    ]
    max: DecimalText
    unit: Literal["FRACTION", "MULTIPLE", "COUNT", "USD"]
    used: DecimalText | None = None
    used_availability: Availability


class MandateRiskView(ApiModel):
    mandate_id: SlugText
    version: Annotated[int, Field(ge=1)]
    account_refs: tuple[AccountRefText, ...]
    simulated_account_refs: tuple[SimulatedAccountText, ...] = ()
    withheld_account_refs: Annotated[int, Field(ge=0)] = 0
    limits: tuple[LimitUsageView, ...]


class GlobalBudgetView(ApiModel):
    """Budget global de perte du réel (flux ``control.global-budgets``) et sa consommation (journal
    ``control.loss-budget``). La consommation n'est lue que sur un journal vérifié ; sinon ``None``, jamais zéro."""

    availability: Availability
    budget_id: SlugText | None = None
    version: Annotated[int, Field(ge=1)] | None = None
    status: DocumentStatus | None = None
    total_usd: DecimalText | None = None
    valid_from: datetime | None = None
    effective_at: datetime | None = None
    consumed_usd: DecimalText | None = None
    open_risk_usd: DecimalText | None = None
    consumed_availability: Availability
    exhausted_at: datetime | None = None
    source: Source
    consumption_source: Source


class RiskResponse(ApiModel):
    """Risques en consultation : limites des mandats de démo en vigueur, état de l'arrêt d'urgence (sans commande),
    budget global du réel. Les incidents n'ont aucune source accordée : ``NOT_DEPLOYED``."""

    meta: ResponseMeta
    mandates_availability: Availability
    mandates: tuple[MandateRiskView, ...]
    kill_switch: KillSwitchView
    global_budget: GlobalBudgetView
    incidents_availability: Availability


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


# --- observation historique du compte de démo A (D11) ---------------------------------------------------------------

HISTORICAL_LABEL: Final = "observation historique, pas une connexion active"
AMOUNT_NOT_AVAILABLE: Final = "non disponible"
ACCOUNT_A_LABEL: Final = "compte de démo A"

ObservationFileText = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,150}$", max_length=151)]
Sha256Text = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
LauncherReasonText = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{2,47}$")]


class ObservationProof(StrEnum):
    """Preuve d'exécution du rapport : seul ``PROVEN`` laisse afficher ses niveaux."""

    PROVEN = "PROVEN"  # issue « terminé », code de sortie cohérent, empreintes attendues conformes ou non fournies
    ABSENT = "ABSENT"  # issue absente ou illisible : « preuve absente », aucun niveau
    REFUSED = "REFUSED"  # rapport hors format, issue incohérente ou empreinte différente : jamais « observé »


class ObservationRefusal(StrEnum):
    REPORT_MISSING = "REPORT_MISSING"
    REPORT_UNREADABLE = "REPORT_UNREADABLE"
    REPORT_TOO_LARGE = "REPORT_TOO_LARGE"
    REPORT_NOT_JSON = "REPORT_NOT_JSON"
    REPORT_UNKNOWN_KEY = "REPORT_UNKNOWN_KEY"  # clé hors de la liste fermée : un montant ne peut pas entrer
    REPORT_INVALID = "REPORT_INVALID"
    REPORT_WRONG_ACCOUNT = "REPORT_WRONG_ACCOUNT"
    REPORT_WRONG_ORIGIN = "REPORT_WRONG_ORIGIN"
    REPORT_LEVELS_INCONSISTENT = "REPORT_LEVELS_INCONSISTENT"
    ISSUE_NOT_FINISHED = "ISSUE_NOT_FINISHED"  # « interrompu » ou « refusé »
    ISSUE_TIMES_INCONSISTENT = "ISSUE_TIMES_INCONSISTENT"
    ISSUE_IN_FUTURE = "ISSUE_IN_FUTURE"
    ISSUE_MISSING = "ISSUE_MISSING"  # rapport seul au-delà du délai de publication : anomalie, « issue absente »
    ISSUE_INVALID = "ISSUE_INVALID"  # issue au JSON lisible mais hors format : jamais « preuve absente »
    EXIT_CODE_MISMATCH = "EXIT_CODE_MISMATCH"
    CHECKSUMS_UNREADABLE = "CHECKSUMS_UNREADABLE"
    CHECKSUMS_DUPLICATE_NAME = "CHECKSUMS_DUPLICATE_NAME"
    CHECKSUM_MISSING = "CHECKSUM_MISSING"
    CHECKSUM_MISMATCH = "CHECKSUM_MISMATCH"
    NAME_START_MISMATCH = "NAME_START_MISMATCH"  # nom du passage différent de debut_utc tronqué à la seconde
    OUT_OF_ORDER = "OUT_OF_ORDER"  # heure de fin antérieure à une fin déjà vue parmi les passages lus
    REPORTS_DIR_UNREADABLE = "REPORTS_DIR_UNREADABLE"
    REPORTS_DIR_TOO_LARGE = "REPORTS_DIR_TOO_LARGE"


class ChecksumCheck(StrEnum):
    NOT_PROVIDED = "NOT_PROVIDED"  # aucune empreinte attendue fournie : les empreintes lues restent affichées
    MATCHED = "MATCHED"
    REFUSED = "REFUSED"


class ObservationLevel(StrEnum):
    """Niveau atteint, parmi quatre, jamais confondus."""

    VALID_JSON = "VALID_JSON"
    ATTACHED = "ATTACHED"
    ACCOUNT_CHECKED = "ACCOUNT_CHECKED"
    BALANCE_READ = "BALANCE_READ"


class ObservationResult(StrEnum):
    OBSERVED = "OBSERVED"  # « observé » : contrôles du rattachement satisfaits
    LAUNCHER_REFUSAL = "LAUNCHER_REFUSAL"  # « refus » du lanceur, avec son palier et ses codes


class ObservationIssueView(ApiModel):
    """Issue écrite par le lanceur à côté du rapport ; ``ended_at`` est l'heure réelle de l'observation."""

    outcome: Literal["terminé", "interrompu", "refusé"]
    exit_code: int | None
    started_at: datetime | None
    ended_at: datetime | None


class ObservationReadView(ApiModel):
    """Ce que le rapport prouvé établit ; aucun montant, aucun numéro, aucun build, aucun code du terminal."""

    result: ObservationResult
    level: ObservationLevel
    complete: bool  # « observé » et les trois résultats vrais
    attached: bool
    account_checked: bool
    balance_read: bool  # « lecture du solde validée »
    balance_amount: Literal["non disponible"] = AMOUNT_NOT_AVAILABLE  # le montant n'a jamais été lu
    account: Literal["compte de démo A"] | None
    launcher_tier: Literal["poste", "terminal", "compte", "engagements", "historique"] | None
    launcher_reasons: tuple[LauncherReasonText, ...]
    observed_at: datetime  # heure de fin de l'issue
    age_seconds: Annotated[int, Field(ge=0)]


class ObservationPassStatus(StrEnum):
    """Statut d'un passage de l'observation périodique, jugé seul."""

    OBSERVED = "OBSERVED"  # rapport « observé » prouvé par une issue « terminé », code 0
    PROVEN_REFUSAL = "PROVEN_REFUSAL"  # rapport « refus » prouvé par une issue « terminé », code 1
    NOT_LAUNCHED = "NOT_LAUNCHED"  # issue « refusé » du lanceur, seule : rien n'a été lancé
    INTERRUPTED = "INTERRUPTED"  # issue « interrompu »
    PUBLISHING = "PUBLISHING"  # rapport seul dans le délai de publication : « publication en cours », jamais prouvé
    PROOF_ABSENT = "PROOF_ABSENT"  # rapport sans issue lisible, ou seul au-delà du délai de publication
    REFUSED = "REFUSED"  # refus du lecteur (format, nom, ordre, empreintes, montant…)


# Énumération écrite en ligne dans le schéma : l'union TypeScript générée tient alors sur la ligne du champ, dans la
# largeur commune du générateur (120) et du formateur de l'interface (110).
ObservationPassStatusField = Annotated[
    ObservationPassStatus,
    WithJsonSchema({"type": "string", "enum": [status.value for status in ObservationPassStatus]}),
]


class ObservationFreshness(StrEnum):
    NONE = "NONE"  # aucun passage : « aucune observation », jamais un zéro
    NO_PROVEN = "NO_PROVEN"  # des tentatives, aucune observation prouvée parmi les passages lus
    FRESH = "FRESH"
    LATE = "LATE"  # au-delà de deux périodes plus la durée maximale d'un passage, sans cause devinée


class ObservationPassView(ApiModel):
    """Un passage : son horodatage de nom (début UTC), son statut et, s'il est prouvé, ce qu'il établit."""

    started_at: datetime
    status: ObservationPassStatusField
    data_origin: DataOrigin | None
    report_file: ObservationFileText | None
    issue_file: ObservationFileText | None
    report_sha256: Sha256Text | None
    issue_sha256: Sha256Text | None
    checksums: ChecksumCheck
    proof: ObservationProof | None
    refusals: tuple[ObservationRefusal, ...]
    issue: ObservationIssueView | None
    read: ObservationReadView | None


class ObservationSeriesView(ApiModel):
    """Plusieurs passages lus dans un dossier final : dernière observation prouvée et dernière tentative séparées."""

    period_minutes: Annotated[int, Field(ge=15, le=240)]
    late_after_seconds: Annotated[int, Field(ge=0)]
    max_passes: Annotated[int, Field(ge=1)]
    passes_found: Annotated[int, Field(ge=0)]
    passes_not_read: Annotated[int, Field(ge=0)]
    files_out_of_pattern: Annotated[int, Field(ge=0)]
    final_dir_entries: Annotated[int, Field(ge=0)]  # hors ``en-cours`` et ``archives``
    archive_due: bool  # « archivage à prévoir » : entrées au moins égales au seuil d'alerte, bien avant la limite
    freshness: ObservationFreshness
    silence_seconds: Annotated[int, Field(ge=0)] | None  # âge de la dernière observation prouvée
    interrupted: bool  # dernière tentative non prouvée : la boucle s'est arrêtée, seul le propriétaire relance
    latest_proven: ObservationPassView | None
    latest_attempt: ObservationPassView | None
    history: tuple[ObservationPassView, ...]  # du plus récent au plus ancien


class ObservationResponse(ApiModel):
    """Rapport d'observation D11 lu hors du dépôt, avec sa preuve d'exécution : une observation historique.

    ``NOT_DEPLOYED`` : aucun réglage local ; ``UNAVAILABLE`` : rapport absent, illisible ou trop gros. ``read`` n'est
    renseigné que si ``proof`` vaut ``PROVEN``. En observation périodique, ``series`` porte les passages et les champs
    d'un rapport unique restent vides.
    """

    meta: ResponseMeta
    availability: Availability
    label: Literal["observation historique, pas une connexion active"] = HISTORICAL_LABEL
    source: Source
    report_file: ObservationFileText | None
    issue_file: ObservationFileText | None
    report_sha256: Sha256Text | None
    issue_sha256: Sha256Text | None
    checksums: ChecksumCheck
    proof: ObservationProof | None
    refusals: tuple[ObservationRefusal, ...]
    issue: ObservationIssueView | None
    read: ObservationReadView | None
    series: ObservationSeriesView | None = None


# --- Écrans du MVP : Simulation, Résultats exploratoires, Incidents (phase 1 : aucun lecteur branché) ---------------


class ViewOrigin(StrEnum):
    """Provenance affichée d'une valeur. ``XM_REAL`` n'en fait pas partie : le réel reste verrouillé (règle 7)."""

    SIMULATED = "SIMULATED"
    EXTERNAL_HISTORICAL = "EXTERNAL_HISTORICAL"
    XM_DEMO = "XM_DEMO"
    UNKNOWN = "UNKNOWN"  # aucune source ne permet de la dire : jamais supposée


class ProvenanceBasis(StrEnum):
    OWN = "OWN"  # le contrat porte lui-même son ``data_origin``
    INTENT = "INTENT"  # décision ou commande : héritée de l'intention, par ``intent_id``
    UNKNOWN = "UNKNOWN"


class ProvenanceView(ApiModel):
    """Provenance d'un bloc : une origine inconnue va avec une base inconnue, et seulement alors."""

    origin: ViewOrigin
    basis: ProvenanceBasis

    @model_validator(mode="after")
    def _unknown_together(self) -> ProvenanceView:
        if (self.origin is ViewOrigin.UNKNOWN) != (self.basis is ProvenanceBasis.UNKNOWN):
            raise ValueError("une origine inconnue va avec une base inconnue, et seulement alors")
        return self


RuleText = Annotated[str, Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9_.\-]+$")]


class FailedRuleView(ApiModel):
    """Le motif d'un refus : la règle citée. Le texte libre ``detail`` du contrat n'est jamais servi."""

    rule_id: RuleText


class IntentStepView(ApiModel):
    intent_id: UUID
    created_at: datetime
    symbol: InstrumentText
    side: Literal["BUY", "SELL"]
    order_type: Literal["MARKET", "LIMIT", "STOP"]
    strategy_id: StrategyText
    provenance: ProvenanceView


class RiskStepView(ApiModel):
    """Décision du Risk Engine. Montants nuls tant que leur lecture n'est pas décidée (« non lus »)."""

    decided_at: datetime
    status: Literal["APPROVED", "REDUCED", "REJECTED"]
    volume_lots: DecimalText | None
    failed_rules: tuple[FailedRuleView, ...] | None  # ``None`` : contrôles non lus, jamais « aucune règle »
    risk_amount: DecimalText | None
    margin_required: DecimalText | None
    ledger_equity_before: DecimalText | None
    provenance: ProvenanceView


class ComplianceStepView(ApiModel):
    decided_at: datetime
    status: Literal["ALLOWED", "DELAYED", "REJECTED"]
    not_before: datetime | None
    failed_rules: tuple[FailedRuleView, ...] | None
    provenance: ProvenanceView


class CommandStepView(ApiModel):
    """Commande émise : ses heures seulement ; ni signature, ni clé, ni identité, ni commentaire. ``signed`` vaut
    ``None`` quand rien ne l'a lu (la vue des commandes ne lit pas la charge) : jamais supposé."""

    created_at: datetime
    expires_at: datetime
    signed: bool | None
    provenance: ProvenanceView


class ExecutionStatus(StrEnum):
    PENDING = "PENDING"
    SENDING = "SENDING"
    SENT = "SENT"
    FILLED = "FILLED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    UNKNOWN = "UNKNOWN"
    FAILED = "FAILED"


class ExecutionStepView(ApiModel):
    """Exécution : l'issue écrite au journal des commandes. Du courtier, seulement si un ticket existe (booléen), jamais
    sa valeur. ``status`` à ``None`` : état inconnu, et son heure avec lui. ``UNREAD`` : rien n'a lu la présence d'un
    ticket."""

    reported_at: datetime | None
    status: ExecutionStatus | None
    broker_retcode: int | None
    fill_price: DecimalText | None
    filled_volume_lots: DecimalText | None
    slippage_points: int | None
    broker_ticket_present: StrictBool | Literal["UNREAD"]
    provenance: ProvenanceView


class SimulationChainView(ApiModel):
    """Une chaîne par intention ; une étape absente (chaîne arrêtée plus tôt) est nulle."""

    intent: IntentStepView
    risk: RiskStepView | None
    compliance: ComplianceStepView | None
    command: CommandStepView | None
    execution: ExecutionStepView | None


class SimulatedPositionView(ApiModel):
    """``None`` : non lu. Une position dont une transaction est illisible reste montrée, état et résultat inconnus."""

    trade_id: UUID
    symbol: InstrumentText | None
    side: Literal["BUY", "SELL"] | None
    # ``LOST`` : perdue avec la session, sans fermeture écrite ; ``UNCONFIRMED`` : ni ouverte ni perdue démontrée
    status: Literal["OPEN", "CLOSED", "LOST", "UNCONFIRMED"] | None
    opened_at: datetime | None
    closed_at: datetime | None
    volume_lots: DecimalText | None
    entry_price: DecimalText | None
    exit_price: DecimalText | None
    r_multiple: RText | None
    net_profit: DecimalText | None  # commission, swap et frais compris ; position fermée seulement
    provenance: ProvenanceView


class LostSessionView(ApiModel):
    """Session simulée dont des positions sont perdues ou non confirmées. ``positions_at_least`` : minimum établi ; nul,
    aucun nombre n'est établi, ce qui n'est pas zéro."""

    session_ref: SimulatedAccountText  # nom de la session simulée, déjà montré par l'écran des sessions
    standing: Literal["LOST", "UNCONFIRMED"]
    positions_at_least: Annotated[int, Field(ge=1)] | None = None
    last_reading_at: datetime | None = None
    unsettled_openings: Annotated[int, Field(ge=0)] = 0  # commandes d'ouverture sans issue certaine
    unrecorded_fills: Annotated[int, Field(ge=0)] = 0  # exécutions sans transaction écrite
    reading_mismatch: bool = False  # le dernier relevé et les transactions ne concordent pas


class SimulationChainResponse(ApiModel):
    """Chaîne d'exécution simulée, lue dans les vues de la simulation par ``serve-sim`` ; ailleurs ``NOT_DEPLOYED``,
    listes vides, aucune lecture. ``lost_sessions`` : ``None`` quand rien ne permet de le dire (section non lue ou
    journal des sessions non vérifié)."""

    meta: ResponseMeta
    availability: Availability
    chains: tuple[SimulationChainView, ...]
    positions: tuple[SimulatedPositionView, ...]
    lost_sessions: tuple[LostSessionView, ...] | None = None


EXPLORATORY_NOTE: Final = "Résultat exploratoire : ni mesure XM, ni preuve pour la porte statistique (ADR 0009)."


class ExploratoryResultView(ApiModel):
    """Un résultat du laboratoire : toujours « non admissible » ; aucun calcul d'admissibilité."""

    result_id: UUID
    experiment_id: UUID
    completed_at: datetime
    status: Literal["COMPLETED", "FUTILE", "ABORTED", "ABANDONED", "INVALIDATED"]
    decision: Literal["SUPPORTED", "NOT_SUPPORTED", "INCONCLUSIVE"]
    n_observations: Annotated[int, Field(ge=0)]
    n_unit: Literal["TRADES", "OBSERVATIONS", "TRADING_DAYS", "EVENTS"]
    trade_count: Annotated[int, Field(ge=0)] | None
    depth_trading_days: Annotated[int, Field(ge=0)] | None
    data_origins: Annotated[tuple[ViewOrigin, ...], Field(min_length=1)]
    provenance: ProvenanceView
    admissibility: Literal["NOT_ADMISSIBLE"]


class ExploratoryResultsResponse(ApiModel):
    meta: ResponseMeta
    availability: Availability
    results: tuple[ExploratoryResultView, ...]
    note: Literal["Résultat exploratoire : ni mesure XM, ni preuve pour la porte statistique (ADR 0009)."] = (
        EXPLORATORY_NOTE
    )


class DurableBlockKind(StrEnum):
    EVIDENCE_MISSING = "EVIDENCE_MISSING"
    LOSS_LOCK = "LOSS_LOCK"


class DurableBlockView(ApiModel):
    """Blocage durable : son genre seulement, jamais son motif en texte libre."""

    account_ref: ChainAccountText
    kind: DurableBlockKind
    posed_at: datetime
    first_seq: Annotated[int, Field(ge=1)]
    last_seq: Annotated[int, Field(ge=1)]
    provenance: ProvenanceView


class RefusalEngine(StrEnum):
    RISK = "RISK"
    COMPLIANCE = "COMPLIANCE"


class RefusalView(ApiModel):
    decided_at: datetime
    engine: RefusalEngine
    intent_id: UUID
    failed_rules: Annotated[tuple[FailedRuleView, ...], Field(min_length=1)] | None  # ``None`` : non lus
    provenance: ProvenanceView


class AuditEntryView(ApiModel):
    """Événement d'audit : jamais sa charge ni ses empreintes de chaîne."""

    seq: Annotated[int, Field(ge=0)]
    occurred_at: datetime
    actor: RuleText
    category: AuditCategory
    action: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.]{2,60}$")]
    subject_id: Annotated[str, Field(max_length=80)] | None
    provenance: ProvenanceView


class IncidentsResponse(ApiModel):
    """Incidents : chaque section a sa disponibilité. L'arrêt d'urgence et la boucle restent dans ``/risk`` et
    ``/observation``."""

    meta: ResponseMeta
    blocks_availability: Availability
    blocks: tuple[DurableBlockView, ...]
    refusals_availability: Availability
    refusals: tuple[RefusalView, ...]
    # intentions refusées à l'émission ou perdues selon l'audit, sans commande et absentes de ``refusals`` ;
    # ``None`` : inconnu
    unrecorded_refusals: Annotated[int, Field(ge=0)] | None = None
    # part, dans ce nombre, des intentions perdues (échues sans issue prouvée) sans refus au journal ; ``None`` :
    # comptage indisponible ; zéro : aucune perte inscrite
    lost_intents: Annotated[int, Field(ge=0)] | None = None
    audit_availability: Availability
    audit: tuple[AuditEntryView, ...]


# --- unités de compte (option O1 de l'étude multicomptes v2) : vue en lecture seule -----------------------------

ACCOUNT_UNITS_NOTE: Final = (
    "La qualification n'est pas exigée par le contrôle aujourd'hui ; elle est affichée, pas appliquée."
)


class UnitRole(StrEnum):
    COMPARISON_A = "COMPARISON_A"  # approche A, déterministe (ADR 0030)
    COMPARISON_B = "COMPARISON_B"  # approche B, hybride
    COMPARISON_C = "COMPARISON_C"  # approche C, agent décisionnaire
    ACCEPTANCE = "ACCEPTANCE"  # recette : ordres de recette seulement, jamais une statistique (ADR 0009)
    RESEARCH = "RESEARCH"  # recherche libre (ADR 0031) : jamais dans une comparaison contrôlée
    REAL = "REAL"  # ligne réelle générique : verrouillée, jamais additionnée à la démo


class UnitObservation(StrEnum):
    """État d'observation d'une unité, repris de ``/observation`` pour A ; non déployé pour les autres."""

    OBSERVED = "OBSERVED"  # dernière observation prouvée, dans son délai
    INTERRUPTED = "INTERRUPTED"  # dernière tentative non prouvée : seul le propriétaire relance
    LATE = "LATE"  # aucune observation prouvée depuis deux périodes plus la borne d'un passage
    NONE = "NONE"  # aucune observation prouvée : jamais un zéro
    NOT_DEPLOYED = "NOT_DEPLOYED"  # aucun réglage d'observation pour cette unité
    UNKNOWN = "UNKNOWN"  # lecture impossible ou état non reconnu : rien n'est démontré


class QualificationCriterion(StrEnum):
    Q1 = "Q1"  # identité et mode DÉMO vérifiés sur ce compte
    Q2 = "Q2"  # au moins une observation prouvée
    Q3 = "Q3"  # mode de marge lu : couverture
    Q4 = "Q4"  # caractéristiques des symboles du mandat lues
    Q5 = "Q5"  # décalage de l'horloge du serveur mesuré
    Q6 = "Q6"  # gardien chargé et conforme
    Q7 = "Q7"  # porte du lot 1 franchie


class EvaluationState(StrEnum):
    APPLIES = "APPLIES"  # le motif de verrouillage s'applique
    NOT_EVALUATED = "NOT_EVALUATED"  # aucune source lisible : jamais « satisfait »


class AccountUnitMandateState(StrEnum):
    UNKNOWN = "UNKNOWN"  # aucune source lisible par l'API : jamais « actif »


class RealLockMotive(StrEnum):
    """Motifs de verrouillage d'un compte réel, dans l'ordre de la chaîne (ADR 0006 et 0026)."""

    CODE_LOCK = "CODE_LOCK"  # verrou de code (constante du noyau)
    REAL_CONFIG = "REAL_CONFIG"  # configuration réelle distincte
    REAL_DOCUMENT = "REAL_DOCUMENT"  # document signé pour ce compte
    ACCOUNT_PASSWORD = "ACCOUNT_PASSWORD"  # noqa: S105 - nom d'un motif, pas une valeur ; jamais lu ici
    INSTANCE_MODE = "INSTANCE_MODE"  # mode de l'instance
    REAL_MANDATE = "REAL_MANDATE"  # mandat réel et son délai
    GLOBAL_LOSS_BUDGET = "GLOBAL_LOSS_BUDGET"  # budget global de perte
    STATISTICAL_GATE = "STATISTICAL_GATE"  # certificat de la porte statistique (mandat offensif)


class QualificationItemView(ApiModel):
    criterion: QualificationCriterion
    state: EvaluationState


class LockMotiveView(ApiModel):
    motive: RealLockMotive
    state: EvaluationState


class RealLockView(ApiModel):
    """Verrou du compte réel : aucun motif n'est jamais évalué « satisfait », la ligne reste verrouillée."""

    locked: Literal[True] = True
    motives: tuple[LockMotiveView, ...]


class AccountUnitView(ApiModel):
    """Une unité : nom logique seulement, jamais un numéro, un serveur, un montant ni un chemin."""

    account_ref: AccountRefText | None  # ``None`` pour la ligne réelle générique
    role: UnitRole
    in_performance_view: bool
    observation: UnitObservation
    qualification: tuple[QualificationItemView, ...]
    mandate_state: AccountUnitMandateState
    real_lock: RealLockView | None
    budget_consumed: None = None  # aucune source : « non disponible » à l'écran, jamais zéro


class AccountUnitsResponse(ApiModel):
    """Unités de compte A, B, C, R, Labo et la ligne réelle : liste du code, changée seulement par une PR relue."""

    meta: ResponseMeta
    units: tuple[AccountUnitView, ...]
    note: Literal[
        "La qualification n'est pas exigée par le contrôle aujourd'hui ; elle est affichée, pas appliquée."
    ] = ACCOUNT_UNITS_NOTE


class ErrorResponse(ApiModel):
    """Réponse d'erreur : un code fixe, jamais le texte d'une exception."""

    error: Literal["not_found", "method_not_allowed", "forbidden_origin", "bad_request", "internal"]


class SessionJournalProblem(StrEnum):
    """Raison pour laquelle le journal des sessions du service simulé ne donne aucune session."""

    BROKEN = "BROKEN"  # chaînage ou empreinte en écart
    TOO_LONG = "TOO_LONG"  # flux trop long pour être vérifié à la demande
    WITHHELD = "WITHHELD"  # corps retenu par la base
    UNREADABLE = "UNREADABLE"  # événement non conforme, inconnu, incomplet ou hors d'ordre


class ServiceSessionView(ApiModel):
    """Une session du service de contrôle simulé. Sans événement de fin lu, ``end_kind`` et ``ended_at`` sont nuls :
    en cours ou coupée, l'API ne tranche pas. ``limits`` : encore actives à la fin ; ``limits_touched`` : touchées
    pendant la session, même levées depuis. Nul : inconnues ; vide : aucune."""

    account_ref: SimulatedAccountText
    data_origin: Literal["SIMULATED"] = "SIMULATED"
    started_at: datetime
    stop_requested_at: datetime | None = None
    ended_at: datetime | None = None
    end_kind: EndKind | None = None
    limits: tuple[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.]{2,60}$")], ...] | None = None
    limits_touched: tuple[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.]{2,60}$")], ...] | None = None


class ServiceSessionsResponse(ApiModel):
    """Sessions du service simulé, lues dans le journal ``services.audit`` d'une base ``SIMULATION`` seulement."""

    meta: ResponseMeta
    availability: Availability
    source: Source
    problem: SessionJournalProblem | None = None
    sessions: tuple[ServiceSessionView, ...]


RESPONSE_MODELS: tuple[type[ApiModel], ...] = (
    EnvironmentResponse,
    ServicesResponse,
    IntegrityResponse,
    AccountsResponse,
    MandatesResponse,
    RiskResponse,
    SimulationsResponse,
    ObservationResponse,
    SimulationChainResponse,
    ExploratoryResultsResponse,
    IncidentsResponse,
    AccountUnitsResponse,
    ServiceSessionsResponse,
    ErrorResponse,
)

__all__ = [
    "ACCOUNT_A_LABEL",
    "ACCOUNT_UNITS_NOTE",
    "AMOUNT_NOT_AVAILABLE",
    "EXPLORATORY_NOTE",
    "HISTORICAL_LABEL",
    "RESPONSE_MODELS",
    "AccountSnapshotView",
    "AccountUnitMandateState",
    "AccountUnitView",
    "AccountUnitsResponse",
    "AccountView",
    "AccountsResponse",
    "AuditEntryView",
    "Availability",
    "ChainState",
    "ChainView",
    "ChecksumCheck",
    "CommandStepView",
    "ComplianceStepView",
    "DeclaredAccount",
    "DocumentStatus",
    "DurableBlockKind",
    "DurableBlockView",
    "EnvironmentResponse",
    "EnvironmentView",
    "ErrorResponse",
    "EvaluationState",
    "ExecutionStatus",
    "ExecutionStepView",
    "ExploratoryResultView",
    "ExploratoryResultsResponse",
    "FailedRuleView",
    "GlobalBudgetView",
    "IncidentsResponse",
    "IntegrityResponse",
    "IntentStepView",
    "KillSwitchView",
    "LimitUsageView",
    "LockMotiveView",
    "MandateRiskView",
    "MandateView",
    "MandatesResponse",
    "ObservationFreshness",
    "ObservationIssueView",
    "ObservationLevel",
    "ObservationPassStatus",
    "ObservationPassView",
    "ObservationProof",
    "ObservationReadView",
    "ObservationRefusal",
    "ObservationResponse",
    "ObservationResult",
    "ObservationSeriesView",
    "ProvenanceBasis",
    "ProvenanceView",
    "QualificationCriterion",
    "QualificationItemView",
    "QueueView",
    "QueuesView",
    "RealLockMotive",
    "RealLockView",
    "RefusalEngine",
    "RefusalView",
    "RefusedFileView",
    "ReportedStatus",
    "ResponseMeta",
    "RiskLimitsView",
    "RiskResponse",
    "RiskStepView",
    "RuleCountView",
    "ServerClockView",
    "ServiceSessionView",
    "ServiceSessionsResponse",
    "ServiceView",
    "ServicesResponse",
    "SessionJournalProblem",
    "SimulatedPositionView",
    "SimulatedSessionView",
    "SimulatedTradeView",
    "SimulationChainResponse",
    "SimulationChainView",
    "SimulationRefusal",
    "SimulationsResponse",
    "Source",
    "StrategyRefView",
    "UnitObservation",
    "UnitRole",
    "ViewOrigin",
]
