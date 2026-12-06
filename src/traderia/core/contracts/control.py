"""Mandat signé par le propriétaire, certificat de la porte statistique, arrêt d'urgence.

Règle non contournable : en mode REAL, un mandat dont le risque par trade dépasse le mandat de mesure (M1)
exige au moins un certificat de qualification. Le contrat vérifie la présence du certificat ; le Risk Engine
vérifie sa signature, sa validité, la version de stratégie et la provenance des données. Une signature du
propriétaire ne remplace jamais un certificat.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from .base import (
    AccountRef,
    ContractModel,
    Fraction,
    NonNegativeDecimal,
    PositiveDecimal,
    ShortText,
    Slug,
    Symbol,
    UtcDatetime,
)
from .cycles import (
    MIN_TRADES_STATISTICAL_GATE,
    FinancialCycle,
    HoldingRules,
    LossBudget,
    ProfitTargets,
    ReportingSchedule,
    SizingRules,
)
from .enums import (
    XM_ORIGINS,
    Approach,
    AssetClass,
    DataOrigin,
    KillSwitchLevel,
    KillSwitchOrigin,
    TradingMode,
)

MEASUREMENT_RISK_PER_TRADE = Decimal("0.02")  # mandat M1
HARD_MAX_RISK_PER_TRADE = Decimal("0.50")  # plafond absolu, aucun mandat ne le dépasse
MIN_TRADES_FOR_QUALIFICATION = MIN_TRADES_STATISTICAL_GATE
Ed25519Signature = Annotated[str, Field(pattern=r"^[A-Za-z0-9+/]{86}==$")]
KeyId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9\-]{2,40}$")]


class RiskLimits(ContractModel):
    risk_per_trade: Fraction
    max_open_risk_multiple: Annotated[Decimal, Field(ge=1, le=5)] = Decimal("1.5")
    max_positions: Annotated[int, Field(ge=1, le=20)] = 2
    max_trades_per_day: Annotated[int, Field(ge=1, le=200)] = 10
    pause_after_consecutive_losses: Annotated[int, Field(ge=1, le=20)] = 3
    pause_minutes: Annotated[int, Field(ge=0, le=1440)] = 30
    capital_floor: NonNegativeDecimal = Decimal("10")  # plus aucune entrée sous ce capital de trading
    max_margin_fraction: Fraction = Decimal("0.5")
    max_spread_multiple: Annotated[Decimal, Field(ge=1, le=10)] = Decimal("2")

    @model_validator(mode="after")
    def _cap(self) -> RiskLimits:
        if self.risk_per_trade > HARD_MAX_RISK_PER_TRADE:
            raise ValueError("risque par trade au-delà du plafond absolu de 50 %")
        return self


class Mandate(ContractModel):
    """Mandat signé (Ed25519) par la clé du propriétaire, conservée hors du VPS."""

    mandate_id: Slug
    version: Annotated[int, Field(ge=1)]
    mode: TradingMode
    account_refs: Annotated[tuple[AccountRef, ...], Field(min_length=1)]
    valid_from: UtcDatetime
    valid_until: UtcDatetime | None = None
    limits: RiskLimits
    cycle: FinancialCycle = FinancialCycle()
    targets: ProfitTargets = ProfitTargets()
    sizing: SizingRules = SizingRules()
    holding: HoldingRules = HoldingRules()
    reporting: ReportingSchedule = ReportingSchedule()
    loss_budget: LossBudget = LossBudget()
    allowed_asset_classes: Annotated[tuple[AssetClass, ...], Field(min_length=1)]
    allowed_symbols: tuple[Symbol, ...] | None = None  # None : univers dynamique filtré chaque jour
    allowed_approaches: Annotated[tuple[Approach, ...], Field(min_length=1)]
    allowed_strategies: tuple[Slug, ...] = ()
    qualification_certificate_ids: tuple[UUID, ...] = ()
    signed_by: KeyId
    signature: Ed25519Signature | None = None

    @property
    def offensive(self) -> bool:
        return self.limits.risk_per_trade > MEASUREMENT_RISK_PER_TRADE

    @model_validator(mode="after")
    def _coherence(self) -> Mandate:
        if self.valid_until is not None and self.valid_until <= self.valid_from:
            raise ValueError("valid_until doit suivre valid_from")
        if self.mode is TradingMode.REAL:
            if Approach.ACCEPTANCE_TEST in self.allowed_approaches:
                raise ValueError("les ordres de recette sont interdits en réel")
            if self.offensive and not self.qualification_certificate_ids:
                raise ValueError("mandat offensif réel sans certificat de la porte statistique : refusé")
            if self.loss_budget.total_usd is None:
                raise ValueError("mandat réel sans budget total de perte confirmé par le propriétaire : refusé")
            if self.cycle.virtual_reset_in_demo:
                raise ValueError("en réel, aucune remise à niveau du capital n'est automatique")
        return self


class QualificationCertificate(ContractModel):
    """Émis par l'évaluateur de la porte statistique (service de contrôle, sans IA) et signé par sa clé."""

    certificate_id: UUID
    issued_at: UtcDatetime
    expires_at: UtcDatetime
    gate_rules_version: Annotated[str, Field(pattern=r"^\d+\.\d+\.\d+$")]
    strategy_id: Slug
    strategy_version: Annotated[str, Field(pattern=r"^\d+\.\d+\.\d+$")]
    approach: Approach
    account_refs: Annotated[tuple[AccountRef, ...], Field(min_length=1)]
    data_origins: Annotated[tuple[DataOrigin, ...], Field(min_length=1)]
    window_start: UtcDatetime
    window_end: UtcDatetime
    n_trades: Annotated[int, Field(ge=1)]
    mean_net_r: Decimal
    sd_net_r: PositiveDecimal
    p_value_one_sided: Annotated[Decimal, Field(ge=0, le=1)]
    family_size: Annotated[int, Field(ge=1)]
    p_value_holm: Annotated[Decimal, Field(ge=0, le=1)]
    alpha: Annotated[Decimal, Field(gt=0, le=Decimal("0.05"))]
    random_control_mean_net_r: Decimal | None = None
    decision: Literal["PASSED", "FAILED"]
    evidence_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    signed_by: KeyId
    signature: Ed25519Signature | None = None

    @model_validator(mode="after")
    def _coherence(self) -> QualificationCertificate:
        if self.expires_at <= self.issued_at or self.window_end <= self.window_start:
            raise ValueError("dates incohérentes")
        if self.decision == "PASSED":
            if not set(self.data_origins) <= XM_ORIGINS:
                raise ValueError("la porte ne se franchit que sur des données prospectives XM")
            if self.n_trades < MIN_TRADES_FOR_QUALIFICATION:
                raise ValueError(f"au moins {MIN_TRADES_FOR_QUALIFICATION} trades")
            if self.mean_net_r <= 0 or self.p_value_holm > self.alpha:
                raise ValueError("avantage non établi au seuil fixé")
            if self.approach is Approach.ACCEPTANCE_TEST:
                raise ValueError("les ordres de recette ne qualifient rien")
        return self


class KillSwitchCommand(ContractModel):
    command_id: UUID
    issued_at: UtcDatetime
    level: KillSwitchLevel
    origin: KillSwitchOrigin
    reason: ShortText
    account_refs: tuple[AccountRef, ...] = ()  # vide = tous les comptes

    @model_validator(mode="after")
    def _coherence(self) -> KillSwitchCommand:
        if self.level is KillSwitchLevel.NONE:
            raise ValueError("le réarmement n'est pas une commande d'arrêt : il passe par la procédure propriétaire")
        return self


class KillSwitchState(ContractModel):
    level: KillSwitchLevel
    since: UtcDatetime
    origin: KillSwitchOrigin | None = None
    reason: ShortText = ""
    rearm_requires_owner: bool = True


class ShadowMandateResult(ContractModel):
    """Résultat d'un mandat ou d'une politique de cycle recalculés « en ombre » sur les trades réels d'une période de
    démo (période de reporting ou cycle financier)."""

    period_id: Slug
    mandate_id: Slug
    account_ref: AccountRef
    capital_start: PositiveDecimal
    capital_end: NonNegativeDecimal
    reached_gain_pct: Decimal
    max_drawdown_pct: NonNegativeDecimal
    trades_taken: Annotated[int, Field(ge=0)]
    stop_out_emulated: bool
    data_origin: DataOrigin
    approximation_note: ShortText = "taille différente : décisions de l'agent supposées identiques"
