"""Chaîne d'ordre : intention -> décision de risque -> décision de conformité -> commande signée -> compte rendu.

Seule la passerelle d'exécution transforme une ``OrderCommand`` ou une ``ManagementCommand`` en requête MT5. Une
intention ne contient jamais de taille définitive : le Risk Engine la calcule. Sémantique « au plus une fois » : une
commande dont l'issue est incertaine passe en UNKNOWN et n'est jamais renvoyée automatiquement.

Les commandes sont signées en HMAC-SHA256 par le service de contrôle (``key_id`` désigne la clé, ADR 0023). Tant que
``REAL_TRADING_AVAILABLE`` est faux (ADR 0026), aucune commande en mode REAL ne peut être construite.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, ClassVar, Final
from uuid import UUID

from pydantic import Field, model_validator

from ..ids import order_comment
from ..safety import REAL_TRADING_AVAILABLE
from .base import (
    AccountRef,
    ContractModel,
    Fraction,
    HmacSignature,
    KeyId,
    Login,
    LongText,
    Magic,
    OrderComment,
    PositiveDecimal,
    Probability,
    ServerName,
    Sha256Hex,
    ShortText,
    Slug,
    Symbol,
    Ticket,
    UtcDatetime,
    Version,
)
from .enums import (
    Approach,
    CommandStatus,
    ComplianceStatus,
    DataOrigin,
    ManagementAction,
    ManagementReason,
    OrderType,
    RiskDecisionStatus,
    Side,
    StrategyHorizon,
    TradingMode,
    ValidationStatus,
    execution_origin_allowed,
)

RefList = Annotated[tuple[Annotated[str, Field(max_length=120)], ...], Field(max_length=30)]

MAX_COMMAND_TTL: Final = timedelta(minutes=5)
"""Une commande signée vit au plus 5 minutes : au-delà, la passerelle la refuse (EXPIRED)."""
MAX_PENDING_LIFETIME: Final = timedelta(days=31)
"""Un ordre en attente expire toujours, au plus 31 jours après la commande ; jamais d'ordre sans échéance."""


def _refuse_real(mode: TradingMode) -> None:
    if mode is TradingMode.REAL and not REAL_TRADING_AVAILABLE:
        raise ValueError("commande en mode réel refusée : REAL_TRADING_AVAILABLE = False (ADR 0026)")


def _check_comment(command_id: UUID, comment: str) -> None:
    """Le commentaire posé au courtier dérive de ``command_id`` : c'est lui qui permet, après une issue incertaine
    (UNKNOWN) ou un redémarrage, de retrouver l'ordre et ses transactions sans jamais renvoyer la commande."""
    if comment != order_comment(command_id):
        raise ValueError("le commentaire d'ordre doit être order_comment(command_id) (réconciliation)")


class StrategyRef(ContractModel):
    """Référence à l'artefact exact d'une stratégie. ``declared_status`` est une déclaration de l'émetteur, jamais une
    preuve : le Risk Engine le recalcule depuis le registre et les certificats (ADR 0022, C7)."""

    approach: Approach
    strategy_id: Slug
    strategy_version: Version
    artifact_sha256: Sha256Hex  # empreinte du code de la stratégie tel qu'il s'exécute
    config_sha256: Sha256Hex  # empreinte canonique de ses paramètres
    declared_status: ValidationStatus
    horizon: StrategyHorizon = StrategyHorizon.INTRADAY  # vérifié par le Risk Engine contre les règles de détention


def _check_levels(side: Side, entry: Decimal | None, stop: Decimal, target: Decimal | None) -> None:
    """Stop et objectif du bon côté. Au marché, le prix d'entrée est inconnu : l'objectif doit au moins être du côté
    opposé au stop (la passerelle vérifie ensuite le stop contre le prix courant et la distance minimale du symbole)."""
    if entry is None:
        if target is not None and (target <= stop if side is Side.BUY else target >= stop):
            raise ValueError("l'objectif doit être du côté opposé au stop")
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

    CONTRACT_VERSION: ClassVar[int] = 2  # ADR 0034 : SIMULATED admis en démo ; forme inchangée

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
    pending_expires_at: UtcDatetime | None = None  # obligatoire pour LIMIT et STOP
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
        if self.order_type is OrderType.MARKET:
            if self.entry_price is not None:
                raise ValueError("un ordre au marché n'a pas de prix d'entrée")
            if self.pending_expires_at is not None:
                raise ValueError("un ordre au marché n'a pas d'échéance d'ordre en attente")
        else:
            if self.entry_price is None:
                raise ValueError("un ordre limite ou stop exige un prix d'entrée")
            _check_pending_expiry(self.created_at, self.expires_at, self.pending_expires_at)
        _check_levels(self.side, self.entry_price, self.stop_loss, self.take_profit)
        if not execution_origin_allowed(self.mode, self.data_origin):
            raise ValueError("data_origin incohérent avec le mode (démo : XM_DEMO ou SIMULATED ; réel : XM_REAL)")
        if self.source.approach is Approach.ACCEPTANCE_TEST and self.mode is TradingMode.REAL:
            raise ValueError("les ordres de recette sont interdits en réel")
        return self


def _check_pending_expiry(created_at: datetime, expires_at: datetime, pending_expires_at: datetime | None) -> None:
    if pending_expires_at is None:
        raise ValueError("un ordre en attente exige pending_expires_at (jamais d'ordre sans échéance)")
    if not expires_at < pending_expires_at:
        raise ValueError("pending_expires_at doit suivre l'échéance de la commande")
    if pending_expires_at - created_at > MAX_PENDING_LIFETIME:
        raise ValueError("un ordre en attente expire au plus 31 jours après sa création")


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


def _check_command_window(created_at: datetime, expires_at: datetime) -> None:
    if not created_at < expires_at:
        raise ValueError("expires_at doit suivre created_at")
    if expires_at - created_at > MAX_COMMAND_TTL:
        raise ValueError("une commande signée vit au plus 5 minutes")


class OrderCommand(ContractModel):
    """Commande d'ouverture signée (HMAC) par le service de contrôle ; la passerelle vérifie la signature avant tout
    envoi, avec la clé désignée par ``key_id``."""

    command_id: UUID  # clé d'idempotence
    intent_id: UUID
    risk_decision_id: UUID
    compliance_decision_id: UUID
    created_at: UtcDatetime
    expires_at: UtcDatetime  # au-delà, la passerelle n'envoie plus (EXPIRED)
    account_ref: AccountRef
    mode: TradingMode
    expected_login: Login
    expected_server: ServerName
    symbol: Symbol
    side: Side
    order_type: OrderType
    volume_lots: PositiveDecimal
    price: PositiveDecimal | None = None
    stop_loss: PositiveDecimal
    take_profit: PositiveDecimal | None = None
    # ordre en attente : échéance côté serveur (ORDER_TIME_SPECIFIED) si le symbole l'accepte, sinon annulation par
    # le système (ManagementCommand CANCEL_PENDING, raison PENDING_EXPIRY)
    pending_expires_at: UtcDatetime | None = None
    max_deviation_points: Annotated[int, Field(ge=0, le=1000)]
    magic: Magic
    comment: OrderComment
    key_id: KeyId
    signature: HmacSignature | None = None

    @model_validator(mode="after")
    def _coherence(self) -> OrderCommand:
        _refuse_real(self.mode)
        _check_command_window(self.created_at, self.expires_at)
        _check_comment(self.command_id, self.comment)
        if self.order_type is OrderType.MARKET:
            if self.price is not None:
                raise ValueError("un ordre au marché n'a pas de prix")
            if self.pending_expires_at is not None:
                raise ValueError("un ordre au marché n'a pas d'échéance d'ordre en attente")
        else:
            if self.price is None:
                raise ValueError("un ordre limite ou stop exige un prix")
            _check_pending_expiry(self.created_at, self.expires_at, self.pending_expires_at)
        _check_levels(self.side, self.price, self.stop_loss, self.take_profit)
        return self


class ExecutionReport(ContractModel):
    CONTRACT_VERSION: ClassVar[int] = 2  # ADR 0034 : SIMULATED admis en démo ; forme inchangée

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
        if not execution_origin_allowed(self.mode, self.data_origin):
            raise ValueError("data_origin incohérent avec le mode (démo : XM_DEMO ou SIMULATED ; réel : XM_REAL)")
        filled = self.status in (CommandStatus.FILLED, CommandStatus.PARTIALLY_FILLED)
        if filled and (self.fill_price is None or self.filled_volume_lots is None):
            raise ValueError("une exécution précise prix et volume")
        return self


def _check_management_parameters(
    action: ManagementAction,
    position_ticket: int | None,
    order_ticket: int | None,
    new_stop_loss: Decimal | None,
    close_volume_lots: Decimal | None,
) -> None:
    on_position = action is not ManagementAction.CANCEL_PENDING
    if on_position and (position_ticket is None or order_ticket is not None):
        raise ValueError(f"{action.value} vise une position (position_ticket) et aucun ordre")
    if not on_position and (order_ticket is None or position_ticket is not None):
        raise ValueError("CANCEL_PENDING vise un ordre en attente (order_ticket) et aucune position")
    wants_stop = action is ManagementAction.MOVE_STOP
    wants_volume = action is ManagementAction.PARTIAL_CLOSE
    if wants_stop != (new_stop_loss is not None):
        raise ValueError("new_stop_loss est exigé pour MOVE_STOP et interdit pour les autres actions")
    if wants_volume != (close_volume_lots is not None):
        raise ValueError("close_volume_lots est exigé pour PARTIAL_CLOSE et interdit pour les autres actions")


class ManagementIntent(ContractModel):
    """Gestion d'une position ouverte ou d'un ordre en attente. Le Risk Engine refuse tout stop éloigné et tout ajout
    à une position ; il n'existe aucune action qui augmente l'exposition."""

    intent_id: UUID
    created_at: UtcDatetime
    expires_at: UtcDatetime
    account_ref: AccountRef
    mode: TradingMode
    action: ManagementAction
    position_ticket: Ticket | None = None
    order_ticket: Ticket | None = None
    symbol: Symbol
    new_stop_loss: PositiveDecimal | None = None
    close_volume_lots: PositiveDecimal | None = None
    source: StrategyRef
    rationale: LongText

    @model_validator(mode="after")
    def _coherence(self) -> ManagementIntent:
        if self.expires_at <= self.created_at:
            raise ValueError("expires_at doit suivre created_at")
        _check_management_parameters(
            self.action, self.position_ticket, self.order_ticket, self.new_stop_loss, self.close_volume_lots
        )
        return self


class ManagementCommand(ContractModel):
    """Commande de gestion signée (HMAC) : rapprocher un stop, fermer en partie ou en totalité, annuler un ordre en
    attente, y compris pour les fermetures d'urgence (C1, ADR 0022).

    La commande porte l'état sur lequel le contrôle s'est fondé (côté, volume, stop courant). La passerelle relit la
    position au terminal juste avant l'envoi et refuse si l'état diffère, ou si le nouveau stop n'est pas strictement
    plus proche du prix que le stop **lu au terminal** : elle ne fait confiance ni à l'émetteur ni à sa propre base.
    Le gardien MQL5 ne passe pas par ce contrat : il agit seul quand Python est indisponible, en fermant ou réduisant,
    jamais en ouvrant ni en élargissant un stop (ADR 0027).
    """

    command_id: UUID  # clé d'idempotence
    reason: ManagementReason
    management_intent_id: UUID | None = None  # obligatoire si reason = INTENT
    risk_decision_id: UUID | None = None  # obligatoire si reason = INTENT
    compliance_decision_id: UUID | None = None  # obligatoire si reason = INTENT
    kill_switch_command_id: UUID | None = None  # obligatoire si reason = KILL_SWITCH
    created_at: UtcDatetime
    expires_at: UtcDatetime
    account_ref: AccountRef
    mode: TradingMode
    expected_login: Login
    expected_server: ServerName
    action: ManagementAction
    symbol: Symbol
    position_ticket: Ticket | None = None
    order_ticket: Ticket | None = None
    position_side: Side | None = None  # côté de la position visée, tel que lu par le contrôle
    position_volume_lots: PositiveDecimal | None = None  # volume de la position visée, tel que lu par le contrôle
    current_stop_loss: PositiveDecimal | None = None  # stop de la position, tel que lu par le contrôle
    new_stop_loss: PositiveDecimal | None = None
    close_volume_lots: PositiveDecimal | None = None
    max_deviation_points: Annotated[int, Field(ge=0, le=1000)] = 0
    magic: Magic
    comment: OrderComment
    key_id: KeyId
    signature: HmacSignature | None = None

    @model_validator(mode="after")
    def _coherence(self) -> ManagementCommand:
        _refuse_real(self.mode)
        _check_command_window(self.created_at, self.expires_at)
        _check_comment(self.command_id, self.comment)
        _check_management_parameters(
            self.action, self.position_ticket, self.order_ticket, self.new_stop_loss, self.close_volume_lots
        )
        intent_refs = (self.management_intent_id, self.risk_decision_id, self.compliance_decision_id)
        if self.reason is ManagementReason.INTENT:
            if None in intent_refs:
                raise ValueError("une gestion issue d'une intention cite l'intention et ses deux décisions")
        elif any(ref is not None for ref in intent_refs):
            raise ValueError("seule une gestion issue d'une intention cite une intention et ses décisions")
        if (self.reason is ManagementReason.KILL_SWITCH) != (self.kill_switch_command_id is not None):
            raise ValueError("kill_switch_command_id est exigé pour KILL_SWITCH et interdit sinon")
        if self.reason in (ManagementReason.KILL_SWITCH, ManagementReason.MISSING_STOP) and self.action not in (
            ManagementAction.CLOSE,
            ManagementAction.CANCEL_PENDING,
        ):
            raise ValueError("une fermeture d'urgence ferme une position ou annule un ordre, rien d'autre")
        if self.reason is ManagementReason.PENDING_EXPIRY and self.action is not ManagementAction.CANCEL_PENDING:
            raise ValueError("l'échéance d'un ordre en attente donne lieu à son annulation")
        if self.action is ManagementAction.CANCEL_PENDING:
            if any(v is not None for v in (self.position_side, self.position_volume_lots, self.current_stop_loss)):
                raise ValueError("CANCEL_PENDING ne décrit aucune position")
            return self
        if self.position_side is None or self.position_volume_lots is None:
            raise ValueError("une gestion de position précise le côté et le volume lus par le contrôle")
        if self.action is ManagementAction.MOVE_STOP:
            self._check_stop_only_tightens()
        if self.action is ManagementAction.PARTIAL_CLOSE:
            assert self.close_volume_lots is not None  # noqa: S101 (vérifié ci-dessus)
            if self.close_volume_lots >= self.position_volume_lots:
                raise ValueError("une fermeture partielle porte sur moins que le volume de la position")
        return self

    def _check_stop_only_tightens(self) -> None:
        if self.current_stop_loss is None:
            raise ValueError("MOVE_STOP précise le stop courant : un stop absent se traite par MISSING_STOP")
        assert self.new_stop_loss is not None  # noqa: S101 (vérifié par _check_management_parameters)
        tighter = (
            self.new_stop_loss > self.current_stop_loss
            if self.position_side is Side.BUY
            else self.new_stop_loss < self.current_stop_loss
        )
        if not tighter:
            raise ValueError("un stop ne peut que se rapprocher du prix, jamais s'élargir")
