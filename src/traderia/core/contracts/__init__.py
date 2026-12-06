"""Contrats d'interface entre composants (version 1).

Maturité : orders, account, market, control, cycles, guardian, events = v1, figés au jalon 1.0 du lot 1 ;
models, sources, lab = brouillons v0, figés au début des lots 2 et 3.
Toute modification d'un contrat figé passe par une ADR et une montée de version.
"""

from __future__ import annotations

from .account import AccountSnapshot, MandateLedgerState, PositionState
from .base import ContractModel, UtcDatetime
from .control import (
    HARD_MAX_RISK_PER_TRADE,
    MEASUREMENT_RISK_PER_TRADE,
    MIN_TRADES_FOR_QUALIFICATION,
    KillSwitchCommand,
    KillSwitchState,
    Mandate,
    QualificationCertificate,
    RiskLimits,
    ShadowMandateResult,
)
from .cycles import (
    DEFAULT_EVALUATION_WINDOWS,
    EvaluationWindows,
    FinancialCycle,
    HoldingRules,
    LossBudget,
    ProfitTargets,
    ReportingSchedule,
    SizingRules,
    TargetEvent,
)
from .enums import (
    Approach,
    AssetClass,
    CommandStatus,
    ComplianceStatus,
    CycleKind,
    CyclePolicy,
    DataOrigin,
    KillSwitchLevel,
    KillSwitchOrigin,
    ManagementAction,
    OrderType,
    ProfitOption,
    ReportingFrequency,
    RiskDecisionStatus,
    Severity,
    Side,
    SizingBase,
    StrategyHorizon,
    TradingMode,
    ValidationStatus,
)
from .events import Alert, AuditEvent
from .guardian import GuardianEvent, GuardianStatus, Heartbeat, LockFile
from .lab import ExperimentResult, ExperimentSpec, KnowledgeEntry, StrategySpec
from .market import Bar, CalendarEvent, ServerClockSample, SpreadSample, SymbolSpec, Tick
from .models import ChatMessage, ModelRegistryEntry, ModelRequest, ModelResponse
from .orders import (
    CheckResult,
    ComplianceDecision,
    ExecutionReport,
    ManagementIntent,
    OrderCommand,
    RiskDecision,
    StrategyRef,
    TradeIntent,
)
from .sources import LicenceRights, SourceContribution, SourceDescriptor, SourceItem

FROZEN_V1: tuple[type[ContractModel], ...] = (
    StrategyRef,
    TradeIntent,
    CheckResult,
    RiskDecision,
    ComplianceDecision,
    OrderCommand,
    ExecutionReport,
    ManagementIntent,
    PositionState,
    AccountSnapshot,
    MandateLedgerState,
    SymbolSpec,
    Tick,
    Bar,
    SpreadSample,
    CalendarEvent,
    ServerClockSample,
    RiskLimits,
    FinancialCycle,
    ProfitTargets,
    SizingRules,
    HoldingRules,
    ReportingSchedule,
    LossBudget,
    EvaluationWindows,
    TargetEvent,
    Mandate,
    QualificationCertificate,
    KillSwitchCommand,
    KillSwitchState,
    ShadowMandateResult,
    Heartbeat,
    LockFile,
    GuardianEvent,
    GuardianStatus,
    AuditEvent,
    Alert,
)
DRAFT_V0: tuple[type[ContractModel], ...] = (
    ModelRegistryEntry,
    ChatMessage,
    ModelRequest,
    ModelResponse,
    LicenceRights,
    SourceDescriptor,
    SourceItem,
    SourceContribution,
    ExperimentSpec,
    ExperimentResult,
    StrategySpec,
    KnowledgeEntry,
)

__all__ = [m.__name__ for m in FROZEN_V1 + DRAFT_V0] + [
    "ContractModel",
    "UtcDatetime",
    "FROZEN_V1",
    "DRAFT_V0",
    "HARD_MAX_RISK_PER_TRADE",
    "MEASUREMENT_RISK_PER_TRADE",
    "MIN_TRADES_FOR_QUALIFICATION",
    "DEFAULT_EVALUATION_WINDOWS",
    "Approach",
    "AssetClass",
    "CommandStatus",
    "ComplianceStatus",
    "CycleKind",
    "CyclePolicy",
    "DataOrigin",
    "KillSwitchLevel",
    "KillSwitchOrigin",
    "ManagementAction",
    "OrderType",
    "ProfitOption",
    "ReportingFrequency",
    "RiskDecisionStatus",
    "Severity",
    "Side",
    "SizingBase",
    "StrategyHorizon",
    "TradingMode",
    "ValidationStatus",
]
