"""Cycles financiers, objectifs de rendement, dimensionnement, détention, reporting, budget de perte et fenêtres
d'évaluation.

Six notions distinctes, qu'aucune règle ne lie rigidement entre elles (ADR 0020) :

- cycle financier (`FinancialCycle`) : période comptable du capital de mandat ; hebdomadaire, mensuelle, de durée
  personnalisée ou continue ; peut aussi s'achever à un objectif de gain ou à une limite de perte ;
- période de reporting (`ReportingSchedule`) : rythme des rapports, indépendant du cycle ;
- horizon d'une stratégie (`StrategyHorizon`) : propriété de la stratégie, choisie par l'agent dans son mandat ;
- durée de détention d'une position (`HoldingRules`) : la fin d'un cycle, d'une semaine ou d'un mois ne ferme jamais une
  position ; seuls la stratégie, le stop, le mandat, les horaires de marché, les règles de détention et l'arrêt
  d'urgence la ferment ;
- période de qualification statistique (`EvaluationWindows`) : fenêtres fixes en jours de trading, en trades ou en
  heures, jamais exprimées en cycles ;
- budget de perte (`LossBudget`) : montant total que le propriétaire accepte de perdre, toutes périodes confondues.

Les objectifs de rendement sont des seuils de mesure et de proposition, jamais des obligations : aucune règle ne
permet d'augmenter le risque, la fréquence ou l'exposition pour atteindre un objectif ou parce qu'une échéance approche.
Aucun de ces objets n'autorise un dépôt, un retrait, un transfert ou un renouvellement automatique du capital : en fin
de cycle ou à l'objectif, le système propose ; le propriétaire décide et agit hors du système.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from .base import AccountRef, ContractModel, Fraction, PositiveDecimal, ShortText, Slug, UtcDatetime
from .enums import CycleKind, CyclePolicy, ProfitOption, ReportingFrequency, SizingBase, StrategyHorizon

MIN_TRADES_STATISTICAL_GATE = 150


class FinancialCycle(ContractModel):
    """Période comptable du capital de mandat. Sa durée ne modifie ni la détention des positions, ni les fenêtres
    d'évaluation, ni la porte statistique."""

    kind: CycleKind = CycleKind.CONTINUOUS
    length_days: Annotated[int, Field(ge=1, le=366)] | None = None  # jours calendaires, pour CUSTOM seulement
    starts_at: UtcDatetime | None = None  # None : premier jour de trading suivant la validité du mandat
    # fin anticipée du cycle à cet objectif de gain, mesuré depuis le début du cycle ; aucune position n'est fermée
    end_on_gain_pct: PositiveDecimal | None = None
    end_on_loss_pct: Annotated[Decimal, Field(gt=0, le=100)] | None = None  # fin anticipée à cette perte
    capital_reference: PositiveDecimal = Decimal("100")
    capital_policy: CyclePolicy = CyclePolicy.FIXED
    secure_fraction: Fraction | None = None
    # démo seulement : le registre virtuel repart de la référence au cycle suivant ; jamais un mouvement de fonds, et
    # jamais un effacement des pertes historiques ni du budget de perte consommé (ADR 0025)
    virtual_reset_in_demo: bool = False
    # après une fin de cycle sur limite de perte : reprise des entrées au cycle suivant, ou seulement sur décision du
    # propriétaire (nouveau mandat signé). Le budget global de perte, lui, ne permet jamais de reprise automatique.
    resume_after_loss_limit: Literal["NEXT_CYCLE", "OWNER"] = "OWNER"

    @model_validator(mode="after")
    def _coherence(self) -> FinancialCycle:
        if (self.kind is CycleKind.CUSTOM) != (self.length_days is not None):
            raise ValueError("length_days est requis pour un cycle CUSTOM et interdit pour les autres")
        if self.capital_policy is CyclePolicy.SECURING and self.secure_fraction is None:
            raise ValueError("la sécurisation précise secure_fraction")
        if self.kind is CycleKind.CONTINUOUS and self.virtual_reset_in_demo:
            raise ValueError("un fonctionnement continu ne remet jamais le capital à niveau")
        if self.kind is CycleKind.CONTINUOUS and self.resume_after_loss_limit == "NEXT_CYCLE":
            raise ValueError(
                "un fonctionnement continu n'a pas de cycle suivant : reprise sur décision du propriétaire"
            )
        return self


class ProfitTargets(ContractModel):
    """Seuils de rendement configurables : mesurés, signalés et suivis de propositions, jamais imposés au trading."""

    thresholds_pct: Annotated[tuple[PositiveDecimal, ...], Field(min_length=1, max_length=10)] = (
        Decimal("25"),
        Decimal("50"),
        Decimal("100"),
        Decimal("200"),
    )
    measured_from: Literal["CYCLE_START", "CAPITAL_REFERENCE"] = "CYCLE_START"
    on_target: ProfitOption = ProfitOption.CONTINUE  # action appliquée en attendant votre décision
    reduce_factor: Fraction = Decimal("0.5")
    secure_fraction: Fraction = Decimal("0.5")
    # suspension temporaire : reprise automatique au bout de pause_hours ; l'objectif atteint ne bloque jamais l'agent
    # jusqu'à une intervention du propriétaire (ADR 0028)
    pause_hours: Annotated[int, Field(ge=1, le=168)] | None = None

    @model_validator(mode="after")
    def _coherence(self) -> ProfitTargets:
        t = self.thresholds_pct
        if list(t) != sorted(set(t)):
            raise ValueError("seuils strictement croissants et sans doublon")
        if self.on_target is ProfitOption.PROPOSE_WITHDRAWAL:
            raise ValueError("un retrait ne s'applique jamais automatiquement : il se propose au propriétaire")
        if (self.on_target is ProfitOption.PAUSE_NEW_ENTRIES) != (self.pause_hours is not None):
            raise ValueError("pause_hours est exigé pour PAUSE_NEW_ENTRIES et interdit sinon")
        return self


class SizingRules(ContractModel):
    """Capital servant au dimensionnement. Une forte hausse du capital n'augmente pas d'elle-même les tailles au-delà
    du plafond ; relever le plafond exige un nouveau mandat signé."""

    base: SizingBase = SizingBase.CAPPED_CAPITAL
    cap_multiple: Annotated[Decimal, Field(ge=1, le=10)] = Decimal("1")  # plafond = référence x multiple


class HoldingRules(ContractModel):
    allowed_horizons: Annotated[tuple[StrategyHorizon, ...], Field(min_length=1)] = (
        StrategyHorizon.SCALP,
        StrategyHorizon.INTRADAY,
        StrategyHorizon.SWING,
        StrategyHorizon.POSITION,
    )
    weekend_positions_allowed: bool = False
    max_holding_days: Annotated[int, Field(ge=0, le=365)] | None = None  # None : règle de la stratégie
    min_holding_seconds: Annotated[int, Field(ge=0, le=3600)] = 120  # scalping : jamais d'exploitation de latence
    news_blackout_minutes: Annotated[int, Field(ge=0, le=240)] = 15


class ReportingSchedule(ContractModel):
    daily_summary: bool = True
    reports: Annotated[tuple[ReportingFrequency, ...], Field(min_length=1)] = (
        ReportingFrequency.WEEKLY,
        ReportingFrequency.MONTHLY,
    )
    timezone: Annotated[str, Field(pattern=r"^[A-Za-z_]+(/[A-Za-z_]+)*$")] = "UTC"


class LossBudget(ContractModel):
    """Budget de perte fixé par le propriétaire. Le total est obligatoire avant tout mandat réel. Sa consommation se
    calcule sur le registre en ajout seul (ADR 0025) ; une fin de cycle ou une remise à niveau virtuelle ne la remet
    jamais à zéro ; une fois le total atteint, les entrées sont verrouillées jusqu'à un nouveau mandat signé."""

    total_usd: PositiveDecimal | None = None
    per_cycle_usd: PositiveDecimal | None = None

    @model_validator(mode="after")
    def _coherence(self) -> LossBudget:
        if self.total_usd is not None and self.per_cycle_usd is not None and self.per_cycle_usd > self.total_usd:
            raise ValueError("la perte par cycle ne peut dépasser le budget total")
        return self


class EvaluationWindows(ContractModel):
    """Fenêtres d'évaluation fixes, en jours de trading, en trades ou en heures. Elles ne s'expriment jamais en
    cycles : passer d'un cycle hebdomadaire à un cycle mensuel ou continu ne les modifie pas."""

    technical_gate_trading_days: Annotated[int, Field(ge=20)] = 20  # quatre semaines de marché consécutives
    canary_min_real_trades: Annotated[int, Field(ge=50)] = 50
    statistical_gate_min_trades: Annotated[int, Field(ge=MIN_TRADES_STATISTICAL_GATE)] = MIN_TRADES_STATISTICAL_GATE
    approach_comparison_min_trades: Annotated[int, Field(ge=150)] = 150
    futility_check_trades: Annotated[int, Field(ge=50)] = 100
    source_evaluation_trading_days: Annotated[int, Field(ge=20)] = 40  # huit semaines de marché
    underperformance_review_trading_days: Annotated[int, Field(ge=5)] = 20
    mandate_increase_delay_hours: Annotated[int, Field(ge=24)] = 24


DEFAULT_EVALUATION_WINDOWS = EvaluationWindows()


class TargetEvent(ContractModel):
    """Objectif atteint : constat, action appliquée selon le mandat et options proposées au propriétaire.

    L'objectif se détecte sur l'équité valorisée au marché (``capital_value``) ; la part latente reste distincte et
    n'est jamais présentée comme acquise ni retirable (``withdrawable_at_most`` exclut le latent)."""

    event_id: UUID
    at: UtcDatetime
    mandate_id: Slug
    account_ref: AccountRef
    cycle_id: Slug
    threshold_pct: PositiveDecimal
    capital_value: PositiveDecimal  # équité valorisée au marché
    balance_value: Decimal  # part réalisée (solde du registre)
    unrealized_value: Decimal  # part latente, non acquise
    capital_reference: PositiveDecimal
    applied_action: ProfitOption
    options: Annotated[tuple[ProfitOption, ...], Field(min_length=1)]
    recommended: ProfitOption | None = None
    rationale: ShortText

    @model_validator(mode="after")
    def _coherence(self) -> TargetEvent:
        if self.applied_action is ProfitOption.PROPOSE_WITHDRAWAL:
            raise ValueError("le système ne retire jamais de fonds : le retrait reste une proposition")
        if self.capital_value != self.balance_value + self.unrealized_value:
            raise ValueError("équité = part réalisée + part latente")
        return self

    @property
    def withdrawable_at_most(self) -> Decimal:
        """Gain réalisé au-dessus de la référence : plafond indicatif d'une proposition de retrait, latent exclu."""
        return max(Decimal("0"), self.balance_value - self.capital_reference)
