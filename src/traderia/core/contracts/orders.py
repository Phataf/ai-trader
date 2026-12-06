"""Chaîne d'ordre : intention -> décision de risque -> décision de conformité -> commande signée -> compte rendu.

Seule la passerelle d'exécution transforme une OrderCommand en ordre MT5. Une intention ne contient jamais de
taille définitive : le Risk Engine la calcule. Sémantique « au plus une fois » : une commande dont l'issue est
incertaine passe en UNKNOWN et n'est jamais renvoyée automatiquement.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import Field, model_validator

from .base import (
    AccountRef,
    ContractModel,
    Fraction,
    LongText,
    PositiveDecimal,
    Probability,
    ShortText,
    Slug,
    Symbol,
    UtcDatetime,
)
from .enums import (
    XM_ORIGINS,
    Approach,
    CommandStatus,
    ComplianceStatus,
    DataOrigin,
    ManagementAction,
    OrderType,
    RiskDecisionStatus,
    Side,
    StrategyHorizon,
    TradingMode,
    ValidationStatus,
)

Version = Annotated[str, Field(pattern=r"^\d+\.\d+\.\d+$")]
RefList = Annotated[tuple[Annotated[str, Field(max_length=120)], ...], Field(max_length=30)]


class StrategyRef(ContractModel):
    approach: Approach
    strategy_id: Slug
    strategy_version: Version
    validation_status: ValidationStatus
    horizon: StrategyHorizon = StrategyHorizon.INTRADAY  # vérifié par le Risk Engine contre les règles de détention


def _check_levels(side: Side, entry: Decimal | None, stop: Decimal, target: Decimal | None) -> None:
    if entry is None:
        return
    if side is Side.BUY:
        if not stop < entry:
            raise ValueError("achat : le stop doit être sous le prix d'entrée")
        if target is not None and not target > entry:
            raise ValueError("achat : l'objectif doit être au-dessus du prix d'entrée")
    else:
        if not stop > entry:
            raise ValueError("vente : le stop doit être au-dessus du prix d'entrée")
        if target is not None and not target < entry:
            raise ValueError("vente : l'objectif doit être sous le prix d'entrée")


class TradeIntent(ContractModel):
    """Proposition d'ouverture émise par une stratégie ou par l'agent. Ne vaut jamais ordre."""

    intent_id: UUID
    created_at: UtcDatetime
    expires_at: UtcDatetime
    account_ref: AccountRef
    mode: TradingMode
    symbol: Symbol
    side: Side
    order_type: OrderType
    entry_price: PositiveDecimal | None = None  # obligatoire pour LIMIT et STOP, absent pour MARKET
    stop_loss: PositiveDecimal  # toujours obligatoire
    take_profit: PositiveDecimal | None = None
    requested_risk_fraction: Fraction | None = None  # souhait du proposant ; le Risk Engine décide
    source: StrategyRef
    rationale: LongText
    evidence_refs: RefList = ()
    model_refs: RefList = ()
    estimated_win_probability: Probability | None = None
    data_origin: DataOrigin

    @model_validator(mode="after")
    def _coherence(self) -> TradeIntent:
        if self.expires_at <= self.created_at:
            raise ValueError("expires_at doit suivre created_at")
        if self.order_type is OrderType.MARKET and self.entry_price is not None:
            raise ValueError("un ordre au marché n'a pas de prix d'entrée")
        if self.order_type is not OrderType.MARKET and self.entry_price is None:
            raise ValueError("un ordre limite ou stop exige un prix d'entrée")
        _check_levels(self.side, self.entry_price, self.stop_loss, self.take_profit)
        if self.data_origin not in XM_ORIGINS:
            raise ValueError("une intention en direct repose sur des données XM")
        expected = DataOrigin.XM_REAL if self.mode is TradingMode.REAL else DataOrigin.XM_DEMO
        if self.data_origin is not expected:
            raise ValueError("data_origin incohérent avec le mode")
        if self.source.approach is Approach.ACCEPTANCE_TEST and self.mode is TradingMode.REAL:
            raise ValueError("les ordres de recette sont interdits en réel")
        return self


class CheckResult(ContractModel):
    rule_id: Slug
    passed: bool
    detail: ShortText = ""


class RiskDecision(ContractModel):
    decision_id: UUID
    intent_id: UUID
    decided_at: UtcDatetime
    status: RiskDecisionStatus
    mandate_id: Slug
    mandate_version: Annotated[int, Field(ge=1)]
    volume_lots: PositiveDecimal | None = None
    risk_amount: PositiveDecimal | None = None
    risk_fraction: Fraction | None = None
    margin_required: PositiveDecimal | None = None
    ledger_equity_before: PositiveDecimal
    checks: Annotated[tuple[CheckResult, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _coherence(self) -> RiskDecision:
        failed = [c for c in self.checks if not c.passed]
        if self.status is RiskDecisionStatus.REJECTED:
            if not failed:
                raise ValueError("un refus cite au moins une règle non respectée")
            if self.volume_lots is not None:
                raise ValueError("un refus n'a pas de volume")
        else:
            if failed:
                raise ValueError("une approbation ne peut contenir de règle non respectée")
            if None in (self.volume_lots, self.risk_amount, self.risk_fraction, self.margin_required):
                raise ValueError("une approbation précise volume, risque, fraction et marge")
        return self


class ComplianceDecision(ContractModel):
    decision_id: UUID
    intent_id: UUID
    decided_at: UtcDatetime
    status: ComplianceStatus
    not_before: UtcDatetime | None = None
    checks: Annotated[tuple[CheckResult, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _coherence(self) -> ComplianceDecision:
        failed = [c for c in self.checks if not c.passed]
        if self.status is ComplianceStatus.REJECTED and not failed:
            raise ValueError("un refus cite au moins une règle non respectée")
        if self.status is ComplianceStatus.ALLOWED and failed:
            raise ValueError("une autorisation ne peut contenir de règle non respectée")
        if self.status is ComplianceStatus.DELAYED and self.not_before is None:
            raise ValueError("un report précise not_before")
        return self


class OrderCommand(ContractModel):
    """Commande signée (HMAC) par le service de contrôle ; la passerelle vérifie la signature avant tout envoi."""

    command_id: UUID  # clé d'idempotence
    intent_id: UUID
    risk_decision_id: UUID
    compliance_decision_id: UUID
    created_at: UtcDatetime
    expires_at: UtcDatetime
    account_ref: AccountRef
    mode: TradingMode
    expected_login: Annotated[int, Field(gt=0)]
    expected_server: Annotated[str, Field(min_length=1, max_length=64)]
    symbol: Symbol
    side: Side
    order_type: OrderType
    volume_lots: PositiveDecimal
    price: PositiveDecimal | None = None
    stop_loss: PositiveDecimal
    take_profit: PositiveDecimal | None = None
    max_deviation_points: Annotated[int, Field(ge=0, le=1000)]
    magic: Annotated[int, Field(ge=0, lt=2**63)]
    comment: Annotated[str, Field(pattern=r"^tia:[A-Z2-7]{12}$")]
    signature: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None

    @model_validator(mode="after")
    def _coherence(self) -> OrderCommand:
        if self.expires_at <= self.created_at:
            raise ValueError("expires_at doit suivre created_at")
        if self.order_type is OrderType.MARKET and self.price is not None:
            raise ValueError("un ordre au marché n'a pas de prix")
        if self.order_type is not OrderType.MARKET and self.price is None:
            raise ValueError("un ordre limite ou stop exige un prix")
        _check_levels(self.side, self.price, self.stop_loss, self.take_profit)
        return self


class ExecutionReport(ContractModel):
    report_id: UUID
    command_id: UUID
    reported_at: UtcDatetime
    account_ref: AccountRef
    mode: TradingMode
    status: CommandStatus
    broker_retcode: int | None = None
    broker_comment: Annotated[str, Field(max_length=200)] | None = None
    order_ticket: int | None = None
    deal_ticket: int | None = None
    position_ticket: int | None = None
    requested_price: PositiveDecimal | None = None
    fill_price: PositiveDecimal | None = None
    filled_volume_lots: PositiveDecimal | None = None
    slippage_points: int | None = None
    latency_ms: Annotated[int, Field(ge=0)] | None = None
    data_origin: DataOrigin

    @model_validator(mode="after")
    def _coherence(self) -> ExecutionReport:
        expected = DataOrigin.XM_REAL if self.mode is TradingMode.REAL else DataOrigin.XM_DEMO
        if self.data_origin is not expected:
            raise ValueError("data_origin incohérent avec le mode")
        filled = self.status in (CommandStatus.FILLED, CommandStatus.PARTIALLY_FILLED)
        if filled and (self.fill_price is None or self.filled_volume_lots is None):
            raise ValueError("une exécution précise prix et volume")
        return self


class ManagementIntent(ContractModel):
    """Gestion d'une position ouverte. Le Risk Engine refuse tout stop éloigné et tout ajout à une position."""

    intent_id: UUID
    created_at: UtcDatetime
    expires_at: UtcDatetime
    account_ref: AccountRef
    mode: TradingMode
    position_ticket: Annotated[int, Field(gt=0)]
    symbol: Symbol
    action: ManagementAction
    new_stop_loss: PositiveDecimal | None = None
    close_volume_lots: PositiveDecimal | None = None
    source: StrategyRef
    rationale: LongText

    @model_validator(mode="after")
    def _coherence(self) -> ManagementIntent:
        if self.expires_at <= self.created_at:
            raise ValueError("expires_at doit suivre created_at")
        if self.action is ManagementAction.MOVE_STOP and (self.new_stop_loss is None or self.close_volume_lots):
            raise ValueError("MOVE_STOP exige new_stop_loss et rien d'autre")
        if self.action is ManagementAction.PARTIAL_CLOSE and (self.close_volume_lots is None or self.new_stop_loss):
            raise ValueError("PARTIAL_CLOSE exige close_volume_lots et rien d'autre")
        if self.action is ManagementAction.CLOSE and (self.new_stop_loss or self.close_volume_lots):
            raise ValueError("CLOSE ne prend aucun paramètre")
        return self
