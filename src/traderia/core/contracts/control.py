"""Mandat du propriétaire, certificat de la porte statistique, arrêt d'urgence, mandats en ombre.

Règle non contournable : en mode REAL, un mandat dont le risque par trade dépasse le mandat de mesure (M1)
exige au moins un certificat de qualification. Le contrat vérifie la présence du certificat ; le Risk Engine
vérifie sa signature, sa validité, la version de stratégie et la provenance des données. Une signature du
propriétaire ne remplace jamais un certificat.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, ClassVar, Final, Literal
from uuid import UUID

from pydantic import Field, model_validator

from .base import (
    AccountRef,
    ContractModel,
    Fraction,
    NonNegativeDecimal,
    PositiveDecimal,
    Sha256Hex,
    ShortText,
    Slug,
    Symbol,
    UtcDatetime,
    Version,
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
    CycleKind,
    DataOrigin,
    KillSwitchLevel,
    KillSwitchOrigin,
    ProfitOption,
    SizingBase,
    StrategyHorizon,
    TradingMode,
)
from .guardian import GuardianRules
from .orders import StrategyRef

MEASUREMENT_RISK_PER_TRADE = Decimal("0.02")  # mandat M1
HARD_MAX_RISK_PER_TRADE = Decimal("0.50")  # plafond absolu, aucun mandat ne le dépasse
MIN_TRADES_FOR_QUALIFICATION = MIN_TRADES_STATISTICAL_GATE
MAX_MANDATE_VALIDITY: Final = timedelta(days=366)
MAX_CERTIFICATE_VALIDITY: Final = timedelta(days=90)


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
    """Mandat du propriétaire. Il circule dans une ``SignedEnvelope`` Ed25519 (clé du propriétaire, conservée hors du
    VPS) : l'enveloppe porte la clé, la date déclarée et la signature (ADR 0023).

    Anti-rejeu : ``(mandate_id, version)`` croît strictement ; chaque version cite celle qu'elle remplace ; le registre
    des versions (jalon 1.1) refuse une version inférieure ou égale à la dernière acceptée, et une même version au
    contenu différent. Tout changement qui n'est pas un pur resserrement (``mandate_change_is_tightening``) ne
    s'applique que 24 heures après l'enregistrement du document par le VPS.

    Version 2 (ADR 0051) : les règles du gardien portent ``qualified_ea_version``. Une enveloppe signée avant ce
    changement n'est plus enregistrée ; un registre déjà écrit se relit.
    """

    CONTRACT_VERSION: ClassVar[int] = 2

    mandate_id: Slug
    version: Annotated[int, Field(ge=1)]
    supersedes_version: Annotated[int, Field(ge=1)] | None = None
    issued_at: UtcDatetime  # date de rédaction déclarée par le propriétaire (informative)
    mode: TradingMode
    account_refs: Annotated[tuple[AccountRef, ...], Field(min_length=1)]
    valid_from: UtcDatetime
    valid_until: UtcDatetime  # tout mandat expire : au plus 366 jours après valid_from
    limits: RiskLimits
    cycle: FinancialCycle = FinancialCycle()
    targets: ProfitTargets = ProfitTargets()
    sizing: SizingRules = SizingRules()
    holding: HoldingRules = HoldingRules()
    reporting: ReportingSchedule = ReportingSchedule()
    loss_budget: LossBudget = LossBudget()
    guardian: GuardianRules = GuardianRules()  # paramètres du gardien MQL5 (ADR 0027)
    allowed_asset_classes: Annotated[tuple[AssetClass, ...], Field(min_length=1)]
    allowed_symbols: tuple[Symbol, ...] | None = None  # None : univers dynamique filtré chaque jour
    allowed_approaches: Annotated[tuple[Approach, ...], Field(min_length=1)]
    allowed_strategies: tuple[Slug, ...] = ()
    qualification_certificate_ids: tuple[UUID, ...] = ()

    @property
    def offensive(self) -> bool:
        return self.limits.risk_per_trade > MEASUREMENT_RISK_PER_TRADE

    @model_validator(mode="after")
    def _coherence(self) -> Mandate:
        if self.valid_until <= self.valid_from:
            raise ValueError("valid_until doit suivre valid_from")
        if self.valid_until - self.valid_from > MAX_MANDATE_VALIDITY:
            raise ValueError("un mandat vaut au plus 366 jours")
        if self.issued_at > self.valid_until:
            raise ValueError("un mandat ne peut être émis après sa fin de validité")
        if (self.version == 1) != (self.supersedes_version is None):
            raise ValueError("seule la version 1 ne remplace aucune version")
        if self.supersedes_version is not None and self.supersedes_version != self.version - 1:
            raise ValueError("une version remplace exactement la version précédente")
        if self.targets.on_target is ProfitOption.WAIT_NEXT_PERIOD and self.cycle.kind is CycleKind.CONTINUOUS:
            raise ValueError("un fonctionnement continu n'a pas de période suivante à attendre")
        if self.mode is TradingMode.REAL:
            if Approach.ACCEPTANCE_TEST in self.allowed_approaches:
                raise ValueError("les ordres de recette sont interdits en réel")
            if self.offensive and not self.qualification_certificate_ids:
                raise ValueError("mandat offensif réel sans certificat de la porte statistique : refusé")
            if self.loss_budget.total_usd is None:
                raise ValueError("mandat réel sans budget total de perte confirmé par le propriétaire : refusé")
            if self.cycle.virtual_reset_in_demo:
                raise ValueError("en réel, aucune remise à niveau du capital n'est automatique")
            if len(self.account_refs) != 1:
                raise ValueError("un mandat réel vise un seul compte : son budget de perte n'est jamais démultiplié")
        return self


def _subset[T](new: tuple[T, ...] | None, old: tuple[T, ...] | None) -> bool:
    """``None`` signifie « tout » : passer de « tout » à une liste est un resserrement, l'inverse non."""
    if new is None:
        return old is None
    return old is None or set(new) <= set(old)


def _not_above(new: Decimal | int | None, old: Decimal | int | None) -> bool:
    """``None`` signifie « sans plafond »."""
    if new is None:
        return old is None
    return old is None or new <= old


_LOWER_IS_TIGHTER: Final = (
    "risk_per_trade",
    "max_open_risk_multiple",
    "max_positions",
    "max_trades_per_day",
    "max_margin_fraction",
    "max_spread_multiple",
    "pause_after_consecutive_losses",
)
_HIGHER_IS_TIGHTER: Final = ("pause_minutes", "capital_floor")
_IGNORED_FIELDS: Final = frozenset({"version", "supersedes_version", "issued_at", "qualification_certificate_ids"})


def mandate_change_is_tightening(previous: Mandate, new: Mandate) -> bool:
    """Vrai si ``new`` ne fait que resserrer ``previous`` (application immédiate). Tout autre changement, y compris
    un changement de cycle, d'objectifs ou de reporting, est traité comme une hausse : délai de 24 heures (ADR 0008 et
    0023). La comparaison est volontairement prudente : dans le doute, il y a délai."""
    if (new.mandate_id, new.mode) != (previous.mandate_id, previous.mode):
        return False
    a, b = previous.limits, new.limits
    checks = [
        *(getattr(b, f) <= getattr(a, f) for f in _LOWER_IS_TIGHTER),
        *(getattr(b, f) >= getattr(a, f) for f in _HIGHER_IS_TIGHTER),
        _subset(new.account_refs, previous.account_refs),
        _subset(new.allowed_asset_classes, previous.allowed_asset_classes),
        _subset(new.allowed_symbols, previous.allowed_symbols),
        _subset(new.allowed_approaches, previous.allowed_approaches),
        _subset(new.allowed_strategies or None, previous.allowed_strategies or None),
        _subset(new.holding.allowed_horizons, previous.holding.allowed_horizons),
        previous.holding.weekend_positions_allowed or not new.holding.weekend_positions_allowed,
        _not_above(new.holding.max_holding_days, previous.holding.max_holding_days),
        new.holding.min_holding_seconds >= previous.holding.min_holding_seconds,
        new.holding.news_blackout_minutes >= previous.holding.news_blackout_minutes,
        new.sizing.base is previous.sizing.base and new.sizing.cap_multiple <= previous.sizing.cap_multiple,
        _not_above(new.loss_budget.total_usd, previous.loss_budget.total_usd),
        _not_above(new.loss_budget.per_cycle_usd, previous.loss_budget.per_cycle_usd),
        new.valid_from >= previous.valid_from and new.valid_until <= previous.valid_until,
        (new.cycle, new.targets, new.reporting, new.guardian)
        == (previous.cycle, previous.targets, previous.reporting, previous.guardian),
    ]
    compared = {"limits", "account_refs", "allowed_asset_classes", "allowed_symbols", "allowed_approaches"}
    compared |= {"allowed_strategies", "holding", "sizing", "loss_budget", "valid_from", "valid_until"}
    compared |= {"cycle", "targets", "reporting", "guardian", "mandate_id", "mode"} | _IGNORED_FIELDS
    if set(Mandate.model_fields) - compared:  # pragma: no cover - garde-fou pour un futur champ non classé
        return False
    return all(checks)


class QualificationCertificate(ContractModel):
    """Émis par l'évaluateur de la porte statistique (service de contrôle, sans IA) et signé par sa clé, dans une
    ``SignedEnvelope``. Il qualifie un **artefact** exact (code et configuration), sur des instruments, des horizons
    et un niveau de risque donnés, avec des hypothèses de coûts nommées (C7, ADR 0022)."""

    certificate_id: UUID
    issued_at: UtcDatetime
    expires_at: UtcDatetime
    gate_rules_version: Version
    strategy_id: Slug
    strategy_version: Version
    strategy_artifact_sha256: Sha256Hex
    strategy_config_sha256: Sha256Hex
    approach: Approach
    symbols: Annotated[tuple[Symbol, ...], Field(min_length=1)]
    horizons: Annotated[tuple[StrategyHorizon, ...], Field(min_length=1)]
    account_refs: Annotated[tuple[AccountRef, ...], Field(min_length=1)]
    max_risk_per_trade: Fraction  # caractéristique du mandat qualifié : un mandat plus risqué n'est pas couvert
    sizing_base: SizingBase
    max_cap_multiple: Annotated[Decimal, Field(ge=1, le=10)]
    cost_model_version: Version
    cost_model_sha256: Sha256Hex
    mean_cost_r: NonNegativeDecimal  # coût moyen par trade, en R, inclus dans mean_net_r
    data_origins: Annotated[tuple[DataOrigin, ...], Field(min_length=1)]
    window_start: UtcDatetime
    window_end: UtcDatetime
    n_trades: Annotated[int, Field(ge=1)]
    mean_net_r: Decimal
    sd_net_r: PositiveDecimal
    edge_lower_bound_r: Decimal  # borne basse unilatérale de l'avantage au seuil alpha
    p_value_one_sided: Annotated[Decimal, Field(ge=0, le=1)]
    family_size: Annotated[int, Field(ge=1)]
    p_value_holm: Annotated[Decimal, Field(ge=0, le=1)]
    alpha: Annotated[Decimal, Field(gt=0, le=Decimal("0.05"))]
    random_control_mean_net_r: Decimal | None = None
    kelly_fraction_lower: Fraction | None = None
    decision: Literal["PASSED", "FAILED"]
    evidence_sha256: Sha256Hex  # empreinte des TradeRecord utilisés et de leurs révisions

    @model_validator(mode="after")
    def _coherence(self) -> QualificationCertificate:
        if self.expires_at <= self.issued_at or self.window_end <= self.window_start:
            raise ValueError("dates incohérentes")
        if self.expires_at - self.issued_at > MAX_CERTIFICATE_VALIDITY:
            raise ValueError("un certificat vaut au plus 90 jours")
        if self.window_end > self.issued_at:
            raise ValueError("la fenêtre d'évaluation précède l'émission du certificat")
        if self.p_value_holm < self.p_value_one_sided:
            raise ValueError("la correction de Holm ne diminue jamais une valeur p")
        if self.edge_lower_bound_r > self.mean_net_r:
            raise ValueError("la borne basse ne dépasse pas la moyenne")
        if self.max_risk_per_trade > HARD_MAX_RISK_PER_TRADE:
            raise ValueError("risque qualifié au-delà du plafond absolu")
        if self.decision == "PASSED":
            if not set(self.data_origins) <= XM_ORIGINS:
                raise ValueError("la porte ne se franchit que sur des données prospectives XM")
            if self.n_trades < MIN_TRADES_FOR_QUALIFICATION:
                raise ValueError(f"au moins {MIN_TRADES_FOR_QUALIFICATION} trades")
            if self.mean_net_r <= 0 or self.p_value_holm > self.alpha or self.edge_lower_bound_r <= 0:
                raise ValueError("avantage non établi au seuil fixé")
            if self.random_control_mean_net_r is None or self.mean_net_r <= self.random_control_mean_net_r:
                raise ValueError("une stratégie qualifiée fait mieux que le témoin au hasard")
            if self.approach is Approach.ACCEPTANCE_TEST:
                raise ValueError("les ordres de recette ne qualifient rien")
        return self

    def covers(
        self, strategy: StrategyRef, symbol: str, risk_per_trade: Decimal, at: datetime, *, sizing: SizingRules
    ) -> bool:
        """Vrai si ce certificat (déjà vérifié par sa signature) couvre exactement cette stratégie, ce symbole, ce
        risque, ces règles de dimensionnement et cet instant. Le statut déclaré par l'émetteur de l'intention
        n'intervient pas."""
        return (
            self.decision == "PASSED"
            and self.issued_at <= at < self.expires_at
            and strategy.strategy_id == self.strategy_id
            and strategy.strategy_version == self.strategy_version
            and strategy.artifact_sha256 == self.strategy_artifact_sha256
            and strategy.config_sha256 == self.strategy_config_sha256
            and strategy.approach is self.approach
            and strategy.horizon in self.horizons
            and symbol in self.symbols
            and risk_per_trade <= self.max_risk_per_trade
            and sizing.base is self.sizing_base
            and sizing.cap_multiple <= self.max_cap_multiple
        )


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


# --- Budget global de perte du réel (ADR 0030) ---------------------------------------------------------------------


class GlobalLossBudget(ContractModel):
    """Plafond global de perte du propriétaire sur **tous** les mandats réels, présents et futurs. Il circule dans une
    ``SignedEnvelope`` signée par une clé ``owner-*`` (ADR 0023 et 0030).

    Il n'énumère aucun mandat : un mandat réel créé plus tard est couvert d'office, et créer plusieurs mandats ne
    contourne jamais la limite. Anti-rejeu comme un mandat : ``(budget_id, version)`` croît strictement ; une baisse
    du total s'applique immédiatement, toute autre modification après 24 heures (``mandate_increase_delay_hours``).
    Aucune version ne remet à zéro la consommation constatée (``GlobalLossBudgetState``)."""

    budget_id: Slug
    version: Annotated[int, Field(ge=1)]
    supersedes_version: Annotated[int, Field(ge=1)] | None = None
    issued_at: UtcDatetime  # date de rédaction déclarée par le propriétaire (informative)
    valid_from: UtcDatetime
    total_usd: PositiveDecimal

    @model_validator(mode="after")
    def _coherence(self) -> GlobalLossBudget:
        if (self.version == 1) != (self.supersedes_version is None):
            raise ValueError("seule la version 1 ne remplace aucune version")
        if self.supersedes_version is not None and self.supersedes_version != self.version - 1:
            raise ValueError("une version remplace exactement la version précédente")
        return self


def global_loss_budget_change_is_tightening(previous: GlobalLossBudget, new: GlobalLossBudget) -> bool:
    """Vrai si ``new`` ne fait que baisser le plafond (application immédiate) ; sinon délai de 24 heures."""
    return (
        new.budget_id == previous.budget_id
        and new.total_usd <= previous.total_usd
        and new.valid_from >= previous.valid_from
    )


def real_loss_budget_refusals(global_budget: GlobalLossBudget | None, mandates: Sequence[Mandate]) -> tuple[str, ...]:
    """Motifs de refus de l'ensemble des mandats réels **actifs ou en attente** face au budget global (vide = admis).

    Règles (ADR 0030) : un mandat réel exige un budget global signé ; chaque budget de mandat tient dans le plafond ;
    la somme des budgets des mandats réels tient dans le plafond (aucune démultiplication par création de mandats) ;
    un compte réel ne porte qu'un mandat réel à la fois. Les mandats de démo ne sont pas concernés : chaque expérience
    de démo garde son propre budget, indépendant des autres."""
    real = [m for m in mandates if m.mode is TradingMode.REAL]
    if not real:
        return ()
    if global_budget is None:
        return ("mandat réel sans budget global de perte signé par le propriétaire",)
    reasons: list[str] = []
    totals = [m.loss_budget.total_usd for m in real]
    if any(t is None for t in totals):
        reasons.append("mandat réel sans budget total de perte")
    known = [t for t in totals if t is not None]
    if any(t > global_budget.total_usd for t in known):
        reasons.append("un budget de mandat dépasse le budget global de perte")
    if sum(known, Decimal("0")) > global_budget.total_usd:
        reasons.append("la somme des budgets des mandats réels dépasse le budget global de perte")
    accounts = [a for m in real for a in m.account_refs]
    if len(accounts) != len(set(accounts)):
        reasons.append("un compte réel porte plusieurs mandats réels")
    return tuple(reasons)


class MandateLossConsumption(ContractModel):
    """Consommation du budget de perte d'un mandat réel, lue dans son registre (``MandateLedgerState``)."""

    mandate_id: Slug
    account_ref: AccountRef
    loss_budget_consumed: NonNegativeDecimal
    open_risk: NonNegativeDecimal = Decimal("0")  # positions encore ouvertes, même après la fin du mandat
    active: bool  # un mandat expiré, remplacé ou arrêté reste compté : ses pertes ne s'effacent jamais


class GlobalLossBudgetState(ContractModel):
    """État du budget global de perte du réel, tenu par le Risk Engine (sans IA).

    Consommation globale = **somme** des consommations de chaque mandat réel depuis l'ouverture du budget, mandats
    clos compris : les gains d'un mandat ne compensent jamais les pertes d'un autre (règle prudente). Une fois le
    plafond atteint, le verrou ``exhausted_at`` bloque toute nouvelle entrée sur tous les comptes réels ; seul un
    nouveau budget signé, après le délai de 24 heures d'une hausse, peut le lever."""

    budget_id: Slug
    budget_version: Annotated[int, Field(ge=1)]
    as_of: UtcDatetime
    total_usd: PositiveDecimal
    mandates: tuple[MandateLossConsumption, ...] = ()
    exhausted_at: UtcDatetime | None = None

    @property
    def consumed(self) -> Decimal:
        return sum((m.loss_budget_consumed for m in self.mandates), Decimal("0"))

    @property
    def remaining(self) -> Decimal:
        return self.total_usd - self.consumed

    @property
    def headroom(self) -> Decimal:
        """Ce qui reste si tous les stops ouverts sur les comptes réels étaient touchés."""
        return self.remaining - sum((m.open_risk for m in self.mandates), Decimal("0"))

    @property
    def entries_locked(self) -> bool:
        return self.exhausted_at is not None

    @model_validator(mode="after")
    def _coherence(self) -> GlobalLossBudgetState:
        keys = [(m.mandate_id, m.account_ref) for m in self.mandates]
        if len(keys) != len(set(keys)):
            raise ValueError("un mandat n'est compté qu'une fois dans le budget global")
        if self.consumed >= self.total_usd and self.exhausted_at is None:
            raise ValueError("budget global atteint : le verrou exhausted_at est obligatoire")
        if self.exhausted_at is not None and self.exhausted_at > self.as_of:
            raise ValueError("verrou du budget global postérieur à as_of")
        return self
