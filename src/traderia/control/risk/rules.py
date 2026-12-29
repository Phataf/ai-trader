"""Règles d'entrée du Risk Engine (jalon 1.6) : une fonction pure par règle, un ``rule_id`` stable par règle.

Chaque règle rend un ``CheckResult`` ; une pièce absente, périmée ou incohérente donne un refus motivé, jamais une
valeur supposée. Ces règles ne valent que pour les **entrées** : réductions, fermetures et rapprochements de stop
suivent le chemin de gestion, permis en pause comme en intégrité dégradée.

Aucune règle ne lit un objectif, une échéance de cycle ou un historique de gains pour relâcher une limite
(règle absolue 12) ; aucune n'accède au courtier, à la base ou à l'horloge système (``now`` est injecté).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final

from traderia.control.simulation import NO_ADMISSION, SimulationStatus
from traderia.core.contracts import (
    CalendarEvent,
    CheckResult,
    DataOrigin,
    HoldingRules,
    KillSwitchLevel,
    KillSwitchState,
    LossBudget,
    ManagementAction,
    ManagementReason,
    Mandate,
    MandateLedgerState,
    RiskLimits,
    StrategyHorizon,
    StrategyRef,
    SymbolSpec,
    Tick,
    TradeIntent,
    TradingMode,
    ValidationStatus,
)
from traderia.core.provenance import EnvironmentKind, environment_refusal, expected_xm_origin
from traderia.core.safety import RealTradingLockedError, ensure_real_trading_unlocked
from traderia.core.status_journal import VerifiedStatus

ZERO: Final = Decimal("0")

RULE_MANDATE_IN_FORCE: Final = "risk.mandate.in_force"
RULE_ACCOUNT: Final = "risk.mandate.account"
RULE_MODE: Final = "risk.mandate.mode"
RULE_REAL_LOCKED: Final = "risk.mode.real_locked"
RULE_APPROACH: Final = "risk.mandate.approach"
RULE_SYMBOL: Final = "risk.mandate.symbol"
RULE_INTENT_WINDOW: Final = "risk.intent.window"
RULE_KILL_SWITCH: Final = "risk.kill_switch"
RULE_INTEGRITY: Final = "risk.integrity"
RULE_STATUS: Final = "risk.strategy.status"
RULE_PRICE: Final = "risk.data.price"
RULE_PROVENANCE: Final = "risk.data.provenance"
RULE_SPREAD: Final = "risk.market.spread"
RULE_CALENDAR: Final = "risk.market.calendar"
RULE_CAPITAL_FLOOR: Final = "risk.ledger.capital_floor"
RULE_LOSS_BUDGET: Final = "risk.ledger.loss_budget"
RULE_MAX_POSITIONS: Final = "risk.ledger.max_positions"
RULE_TRADES_PER_DAY: Final = "risk.ledger.trades_per_day"
RULE_LOSS_PAUSE: Final = "risk.ledger.loss_pause"
RULE_OPEN_RISK: Final = "risk.ledger.open_risk"
RULE_HORIZON: Final = "risk.holding.horizon"
RULE_WEEKEND: Final = "risk.holding.weekend"
RULE_MIN_HOLDING: Final = "risk.holding.min_holding"

ENTRY_RULE_IDS: Final = (
    RULE_MANDATE_IN_FORCE,
    RULE_ACCOUNT,
    RULE_MODE,
    RULE_REAL_LOCKED,
    RULE_APPROACH,
    RULE_SYMBOL,
    RULE_INTENT_WINDOW,
    RULE_KILL_SWITCH,
    RULE_INTEGRITY,
    RULE_STATUS,
    RULE_PRICE,
    RULE_PROVENANCE,
    RULE_SPREAD,
    RULE_CALENDAR,
    RULE_CAPITAL_FLOOR,
    RULE_LOSS_BUDGET,
    RULE_MAX_POSITIONS,
    RULE_TRADES_PER_DAY,
    RULE_LOSS_PAUSE,
    RULE_OPEN_RISK,
    RULE_HORIZON,
    RULE_WEEKEND,
)
MANAGEMENT_RULE_IDS: Final = (RULE_MIN_HOLDING,)

# Hypothèse nommée (docs/runbook/xm-facts.md) : référence du spread par symbole, à mesurer en démo. Tant qu'elle
# n'est pas mesurée, toute entrée est refusée (réponse de la coordination à la question 4).
SPREAD_REFERENCE_HYPOTHESIS: Final = "H-XM-LIM-SPREAD-REF"
# Rang des importances du calendrier MetaTrader. NONE signifie « non renseignée » : elle est traitée comme inconnue,
# donc bloquante dans la fenêtre. Le seuil est un réglage borné (RiskSettings.news_min_importance), PROVISOIRE : le
# propriétaire le fixera avec la règle du calendrier (question 3).
IMPORTANCE_RANK: Final = {"NONE": 0, "LOW": 1, "MODERATE": 2, "HIGH": 3}
NEWS_THRESHOLDS: Final = frozenset({"LOW", "MODERATE", "HIGH"})
# Hypothèse nommée (docs/runbook/xm-facts.md), à mesurer en démo : heure limite du vendredi, en UTC, au-delà de
# laquelle aucune entrée n'est prise et les positions sont fermées quand le mandat interdit le week-end. La valeur par
# défaut (18:00 UTC) laisse au moins deux heures avant la clôture hebdomadaire supposée, donc plus que la détention
# minimale maximale (3 600 s). À revoir quand les séances seront collectées (H-SYM-01).
FRIDAY_CUTOFF_HYPOTHESIS: Final = "H-XM-SESSION-FRI-CUTOFF"
FRIDAY: Final = 4  # datetime.weekday()
PROTECTIVE_REASONS: Final = frozenset(
    {
        ManagementReason.KILL_SWITCH,
        ManagementReason.RISK_ENGINE,  # dont la protection de marge (proximité du stop-out, niveau de marge)
        ManagementReason.MISSING_STOP,
        ManagementReason.HOLDING_RULE,
        ManagementReason.PENDING_EXPIRY,
    }
)
MULTI_DAY_HORIZONS: Final = frozenset({StrategyHorizon.SWING, StrategyHorizon.POSITION})
CLOSING_ACTIONS: Final = frozenset({ManagementAction.CLOSE, ManagementAction.PARTIAL_CLOSE})
ENTRY_STATUSES: Final = frozenset({ValidationStatus.DEMO_ADMITTED, ValidationStatus.OFFENSIVE_QUALIFIED})
# Décision du propriétaire (2026-12-27) : positions et ordres en attente d'un compte, comptés ensemble, quel que soit le
# mandat signé. Au-delà, toutes les fermetures dues ensemble ne partiraient pas dans la minute.
MAX_ACCOUNT_POSITIONS: Final = 6


@dataclass(frozen=True, slots=True)
class RiskSettings:
    """Réglages de fraîcheur bornés (question 5). Les bornes interdisent de relâcher un réglage hors de sa plage ;
    ``integrity_max_age_hours`` ne peut dépasser ``max_age_hours`` de ``config/storage/checkpoints.yaml`` (26)."""

    price_max_age_seconds: int = 5
    integrity_max_age_hours: int = 26
    calendar_max_age_hours: int = 24
    clock_skew_seconds: int = 2
    news_min_importance: str = "MODERATE"  # provisoire (question 3) ; MODERATE est le « MEDIUM » du calendrier MT5
    friday_cutoff_utc_minute: int | None = 18 * 60  # H-XM-SESSION-FRI-CUTOFF ; None : inconnue
    max_account_positions: int = MAX_ACCOUNT_POSITIONS  # un réglage l'abaisse, aucun ne le relève

    def __post_init__(self) -> None:
        cutoff = self.friday_cutoff_utc_minute
        if cutoff is not None and not 12 * 60 <= cutoff <= 20 * 60:
            raise ValueError(f"friday_cutoff_utc_minute={cutoff} hors bornes [720, 1200]")
        if self.news_min_importance not in NEWS_THRESHOLDS:
            raise ValueError(f"news_min_importance={self.news_min_importance} hors bornes {sorted(NEWS_THRESHOLDS)}")
        bounds = {
            "price_max_age_seconds": (1, 60),
            "integrity_max_age_hours": (1, 26),
            "calendar_max_age_hours": (1, 48),
            "clock_skew_seconds": (0, 10),
            "max_account_positions": (1, MAX_ACCOUNT_POSITIONS),
        }
        for name, (low, high) in bounds.items():
            value = getattr(self, name)
            if not low <= value <= high:
                raise ValueError(f"{name}={value} hors bornes [{low}, {high}]")


def _ok(rule_id: str) -> CheckResult:
    return CheckResult(rule_id=rule_id, passed=True)


def _no(rule_id: str, detail: str) -> CheckResult:
    return CheckResult(rule_id=rule_id, passed=False, detail=detail)


def _freshness(
    rule_id: str, *, at: datetime, now: datetime, max_age: timedelta, skew: timedelta, what: str
) -> CheckResult:
    if at > now + skew:
        return _no(rule_id, f"{what} daté dans le futur au-delà de la tolérance d'horloge")
    if now - at > max_age:
        return _no(rule_id, f"{what} périmé")
    return _ok(rule_id)


# --- mandat, compte, mode -------------------------------------------------------------------------------------------


def check_mandate_in_force(*, mandate: Mandate | None, now: datetime) -> CheckResult:
    if mandate is None:
        return _no(RULE_MANDATE_IN_FORCE, "aucun mandat vérifié en vigueur")
    if not mandate.valid_from <= now < mandate.valid_until:
        return _no(RULE_MANDATE_IN_FORCE, "mandat hors de sa période de validité")
    return _ok(RULE_MANDATE_IN_FORCE)


def check_account(*, mandate: Mandate, account_ref: str) -> CheckResult:
    if account_ref not in mandate.account_refs:
        return _no(RULE_ACCOUNT, "compte non cité par le mandat")
    return _ok(RULE_ACCOUNT)


def check_mode(*, mandate: Mandate, mode: TradingMode) -> CheckResult:
    if mode is not mandate.mode:
        return _no(RULE_MODE, "mode de l'intention différent de celui du mandat")
    return _ok(RULE_MODE)


def check_real_lock(*, mode: TradingMode) -> CheckResult:
    if mode is TradingMode.REAL:
        try:
            ensure_real_trading_unlocked()
        except RealTradingLockedError as error:
            return _no(RULE_REAL_LOCKED, str(error))
    return _ok(RULE_REAL_LOCKED)


def check_approach(*, mandate: Mandate, source: StrategyRef) -> CheckResult:
    if source.approach not in mandate.allowed_approaches:
        return _no(RULE_APPROACH, f"approche {source.approach.value} non permise par le mandat")
    if mandate.allowed_strategies and source.strategy_id not in mandate.allowed_strategies:
        return _no(RULE_APPROACH, "stratégie absente de la liste du mandat")
    return _ok(RULE_APPROACH)


def check_symbol(*, mandate: Mandate, spec: SymbolSpec | None) -> CheckResult:
    if spec is None:
        return _no(RULE_SYMBOL, "caractéristiques du symbole indisponibles")
    if mandate.allowed_symbols is not None and spec.symbol not in mandate.allowed_symbols:
        return _no(RULE_SYMBOL, "symbole absent de la liste du mandat")
    if spec.asset_class not in mandate.allowed_asset_classes:
        return _no(RULE_SYMBOL, f"classe d'actifs {spec.asset_class.value} non permise par le mandat")
    return _ok(RULE_SYMBOL)


def check_intent_window(*, intent: TradeIntent, now: datetime, settings: RiskSettings | None = None) -> CheckResult:
    skew = timedelta(seconds=(settings or RiskSettings()).clock_skew_seconds)
    if now >= intent.expires_at:
        return _no(RULE_INTENT_WINDOW, "intention échue")
    if now < intent.created_at - skew:
        return _no(RULE_INTENT_WINDOW, "intention datée dans le futur au-delà de la tolérance d'horloge")
    return _ok(RULE_INTENT_WINDOW)


# --- arrêt d'urgence, intégrité, statut -----------------------------------------------------------------------------


def check_kill_switch(*, state: KillSwitchState | None) -> CheckResult:
    if state is None:
        return _no(RULE_KILL_SWITCH, "état de l'arrêt d'urgence indisponible")
    if state.level is not KillSwitchLevel.NONE:
        return _no(RULE_KILL_SWITCH, f"arrêt d'urgence {state.level.value}")
    return _ok(RULE_KILL_SWITCH)


def check_integrity(
    *, allows_new_risk: bool | None, checked_at: datetime | None, now: datetime, settings: RiskSettings
) -> CheckResult:
    if allows_new_risk is None or checked_at is None:
        return _no(RULE_INTEGRITY, "rapport d'intégrité indisponible")
    if not allows_new_risk:
        return _no(RULE_INTEGRITY, "le rapport d'intégrité interdit toute nouvelle prise de risque")
    return _freshness(
        RULE_INTEGRITY,
        at=checked_at,
        now=now,
        max_age=timedelta(hours=settings.integrity_max_age_hours),
        skew=timedelta(seconds=settings.clock_skew_seconds),
        what="rapport d'intégrité",
    )


def check_strategy_status(
    *,
    status: VerifiedStatus | SimulationStatus | None,
    source: StrategyRef,
    mandate: Mandate,
    certificate_verified: bool,
    intent_origin: DataOrigin | None = None,
    account_ref: str | None = None,
) -> CheckResult:
    """Statut recalculé depuis le journal vérifié ; ``source.declared_status`` n'est jamais cru (ADR 0022, C7).

    ``intent_origin`` et ``account_ref`` : provenance et compte de l'intention. Seul le statut de simulation les lit ;
    absents, il refuse."""
    if isinstance(status, SimulationStatus):
        return _simulation_status(status, source, mandate, intent_origin=intent_origin, account_ref=account_ref)
    return _journal_status(status, source, mandate, certificate_verified=certificate_verified)


def _journal_status(
    status: VerifiedStatus | None, source: StrategyRef, mandate: Mandate, *, certificate_verified: bool
) -> CheckResult:
    if status is None:
        return _no(RULE_STATUS, "statut vérifié indisponible")
    if (status.strategy_id, status.version) != (source.strategy_id, source.strategy_version):
        return _no(RULE_STATUS, "statut vérifié d'une autre stratégie ou version")
    if status.degraded or status.entry_block:
        cause = "intégrité du journal des statuts dégradée" if status.degraded else "preuve d'admission retirée"
        return _no(RULE_STATUS, f"{cause} : entrées bloquées (ADR 0036)")
    if status.status not in ENTRY_STATUSES:
        shown = "aucun" if status.status is None else status.status.value
        return _no(RULE_STATUS, f"statut vérifié {shown} : aucune entrée")
    if mandate.offensive:
        return _offensive_status(status.status, certificate_verified=certificate_verified)
    return _ok(RULE_STATUS)


def _simulation_status(
    status: SimulationStatus,
    source: StrategyRef,
    mandate: Mandate,
    *,
    intent_origin: DataOrigin | None,
    account_ref: str | None,
) -> CheckResult:
    """Stratégie non admise, déclarée pour une session simulée. Jamais offensif, quel que soit le certificat."""
    ours = status.scope.account_ref
    if intent_origin is not DataOrigin.SIMULATED:
        return _no(RULE_STATUS, "statut de simulation : intention d'une autre provenance")
    if account_ref != ours or mandate.account_refs != (ours,):
        return _no(RULE_STATUS, "statut de simulation : intention ou mandat d'un autre compte")
    if not status.names(source):
        return _no(RULE_STATUS, "stratégie différente de celle déclarée pour la simulation")
    if mandate.offensive:
        return _no(RULE_STATUS, "risque offensif sous le statut de simulation")
    return CheckResult(rule_id=RULE_STATUS, passed=True, detail=NO_ADMISSION)


def _offensive_status(status: ValidationStatus | None, *, certificate_verified: bool) -> CheckResult:
    if status is not ValidationStatus.OFFENSIVE_QUALIFIED:
        return _no(RULE_STATUS, "risque offensif sans statut OFFENSIVE_QUALIFIED vérifié")
    if not certificate_verified:
        return _no(RULE_STATUS, "risque offensif sans certificat vérifié de la porte statistique")
    return _ok(RULE_STATUS)


# --- prix, provenance, spread, calendrier ---------------------------------------------------------------------------


def check_price(*, tick: Tick | None, symbol: str, now: datetime, settings: RiskSettings) -> CheckResult:
    if tick is None:
        return _no(RULE_PRICE, "aucun prix")
    if tick.symbol != symbol:
        return _no(RULE_PRICE, "prix d'un autre symbole")
    return _freshness(
        RULE_PRICE,
        at=tick.time_utc,
        now=now,
        max_age=timedelta(seconds=settings.price_max_age_seconds),
        skew=timedelta(seconds=settings.clock_skew_seconds),
        what="prix",
    )


def check_provenance(
    *, tick_origin: DataOrigin, intent_origin: DataOrigin, mode: TradingMode, environment: EnvironmentKind
) -> CheckResult:
    """Le prix, l'intention, le mode et la base doivent concorder : une donnée simulée ne passe jamais pour XM."""
    if tick_origin is not intent_origin:
        return _no(RULE_PROVENANCE, "provenance du prix différente de celle de l'intention")
    refusal = environment_refusal(tick_origin, environment)
    if refusal is not None:
        return _no(RULE_PROVENANCE, refusal)
    if tick_origin is DataOrigin.SIMULATED:
        if mode is not TradingMode.DEMO:
            return _no(RULE_PROVENANCE, "donnée simulée hors démo")
    elif tick_origin is not expected_xm_origin(mode):
        return _no(RULE_PROVENANCE, "provenance XM incohérente avec le mode")
    return _ok(RULE_PROVENANCE)


def check_spread(*, tick: Tick, spec: SymbolSpec, reference_points: Decimal | None, limits: RiskLimits) -> CheckResult:
    if reference_points is None or reference_points <= ZERO:
        return _no(RULE_SPREAD, f"référence du spread non mesurée ({SPREAD_REFERENCE_HYPOTHESIS})")
    spread_points = (tick.ask - tick.bid) / spec.point
    ceiling = reference_points * limits.max_spread_multiple
    if spread_points > ceiling:
        return _no(RULE_SPREAD, f"spread {spread_points} points au-delà de {ceiling}")
    return _ok(RULE_SPREAD)


def check_calendar(
    *,
    captured_at: datetime | None,
    events: Iterable[CalendarEvent],
    spec: SymbolSpec,
    holding: HoldingRules,
    now: datetime,
    settings: RiskSettings,
) -> CheckResult:
    """Calendrier absent ou périmé : entrées refusées (réponse à la question 3) ; annonce importante sur une devise du
    symbole à moins de ``news_blackout_minutes`` : entrée refusée."""
    if captured_at is None:
        return _no(RULE_CALENDAR, "calendrier économique indisponible")
    fresh = _freshness(
        RULE_CALENDAR,
        at=captured_at,
        now=now,
        max_age=timedelta(hours=settings.calendar_max_age_hours),
        skew=timedelta(seconds=settings.clock_skew_seconds),
        what="calendrier économique",
    )
    if not fresh.passed:
        return fresh
    currencies = {spec.currency_base, spec.currency_profit, spec.currency_margin}
    if "" in currencies:
        return _no(RULE_CALENDAR, "devises du symbole inconnues : fenêtre d'annonces incalculable")
    refusal = _blackout_refusal(
        events,
        currencies=currencies,
        window=timedelta(minutes=holding.news_blackout_minutes),
        threshold=IMPORTANCE_RANK[settings.news_min_importance],
        now=now,
    )
    return _ok(RULE_CALENDAR) if refusal is None else _no(RULE_CALENDAR, refusal)


def _blackout_refusal(
    events: Iterable[CalendarEvent], *, currencies: set[str], window: timedelta, threshold: int, now: datetime
) -> str | None:
    for item in events:
        if abs(item.time_utc - now) > window:
            continue
        if not item.currency:
            return "annonce sans devise dans la fenêtre d'exclusion"
        if item.currency not in currencies:
            continue
        if item.importance == "NONE":
            return f"annonce {item.currency} d'importance inconnue dans la fenêtre d'exclusion"
        if IMPORTANCE_RANK[item.importance] >= threshold:
            return f"fenêtre d'exclusion : annonce {item.currency} {item.importance}"
    return None


# --- registre virtuel -----------------------------------------------------------------------------------------------


def check_capital_floor(*, ledger: MandateLedgerState, limits: RiskLimits) -> CheckResult:
    if ledger.trading_capital < limits.capital_floor:
        return _no(RULE_CAPITAL_FLOOR, "capital de trading sous le plancher du mandat")
    return _ok(RULE_CAPITAL_FLOOR)


def cycle_loss_consumed(ledger: MandateLedgerState) -> Decimal:
    """Perte du cycle en cours : réalisé, plus la dégradation latente depuis le début du cycle ; un gain latent ne
    compense rien."""
    latent_change = ledger.unrealized_pnl - ledger.unrealized_carried_in
    return max(ZERO, -(ledger.cycle_performance_realized + min(ZERO, latent_change)))


def check_loss_budget(*, ledger: MandateLedgerState, budget: LossBudget) -> CheckResult:
    if ledger.entries_locked_by_loss_budget:
        return _no(RULE_LOSS_BUDGET, "budget total de perte atteint : entrées verrouillées jusqu'à un nouveau mandat")
    if budget.total_usd is not None and ledger.loss_budget_total is None:
        return _no(RULE_LOSS_BUDGET, "budget total du mandat absent du registre")
    headroom = ledger.loss_budget_headroom
    if headroom is not None and headroom <= ZERO:
        return _no(RULE_LOSS_BUDGET, "aucune marge sur le budget total de perte, stops ouverts compris")
    per_cycle = budget.per_cycle_usd
    if per_cycle is not None and per_cycle - cycle_loss_consumed(ledger) - ledger.open_risk <= ZERO:
        return _no(RULE_LOSS_BUDGET, "aucune marge sur le budget de perte du cycle, stops ouverts compris")
    return _ok(RULE_LOSS_BUDGET)


def check_positions(*, open_positions: int, limits: RiskLimits, settings: RiskSettings | None = None) -> CheckResult:
    """Le plus petit des deux nombres, celui du mandat et celui du compte. ``open_positions`` compte ensemble toutes les
    positions du compte, même ouvertes à la main, et tous ses ordres en attente."""
    if open_positions >= limits.max_positions:
        return _no(RULE_MAX_POSITIONS, "nombre maximal de positions atteint")
    ceiling = (settings or RiskSettings()).max_account_positions
    if open_positions >= ceiling:
        return _no(RULE_MAX_POSITIONS, f"plafond du compte atteint : {ceiling} positions et ordres en attente au plus")
    return _ok(RULE_MAX_POSITIONS)


def check_trades_today(*, ledger: MandateLedgerState, limits: RiskLimits) -> CheckResult:
    if ledger.trades_today >= limits.max_trades_per_day:
        return _no(RULE_TRADES_PER_DAY, "nombre maximal de trades du jour atteint")
    return _ok(RULE_TRADES_PER_DAY)


def check_loss_pause(
    *, ledger: MandateLedgerState, limits: RiskLimits, last_loss_at: datetime | None, now: datetime
) -> CheckResult:
    if ledger.consecutive_losses < limits.pause_after_consecutive_losses:
        return _ok(RULE_LOSS_PAUSE)
    if last_loss_at is None:
        return _no(RULE_LOSS_PAUSE, "série de pertes atteinte, heure de la dernière perte inconnue")
    if now < last_loss_at + timedelta(minutes=limits.pause_minutes):
        return _no(RULE_LOSS_PAUSE, "pause après pertes consécutives en cours")
    return _ok(RULE_LOSS_PAUSE)


def open_risk_room(*, ledger: MandateLedgerState, limits: RiskLimits) -> Decimal:
    """Risque encore permis sur l'ensemble des positions : multiple du risque par trade, moins le risque ouvert."""
    return limits.max_open_risk_multiple * limits.risk_per_trade * ledger.sizing_capital - ledger.open_risk


def check_open_risk(*, ledger: MandateLedgerState, limits: RiskLimits) -> CheckResult:
    if open_risk_room(ledger=ledger, limits=limits) <= ZERO:
        return _no(RULE_OPEN_RISK, "risque ouvert déjà au plafond du mandat")
    return _ok(RULE_OPEN_RISK)


# --- détention -------------------------------------------------------------------------------------------------------


def check_horizon(
    *, source: StrategyRef, registered_horizon: StrategyHorizon | None, holding: HoldingRules
) -> CheckResult:
    """L'horizon déclaré par l'émetteur n'est jamais cru seul : il doit égaler celui du registre, puis être permis."""
    if registered_horizon is None:
        return _no(RULE_HORIZON, "horizon enregistré de la stratégie inconnu")
    if source.horizon is not registered_horizon:
        return _no(RULE_HORIZON, "horizon déclaré différent de l'horizon enregistré")
    if source.horizon not in holding.allowed_horizons:
        return _no(RULE_HORIZON, f"horizon {source.horizon.value} non permis par le mandat")
    return _ok(RULE_HORIZON)


def _weekend_phase(*, now: datetime, settings: RiskSettings, server_offset_seconds: int | None) -> str | None:
    """Motif d'interdiction lié au week-end à l'instant ``now`` (UTC), ou ``None`` hors de toute interdiction."""
    day = now.weekday()
    if day > FRIDAY:
        return "week-end"
    if day < FRIDAY:
        return None
    cutoff = settings.friday_cutoff_utc_minute
    if cutoff is None:
        return f"vendredi : heure limite inconnue ({FRIDAY_CUTOFF_HYPOTHESIS})"
    if server_offset_seconds is None:
        return "vendredi : décalage du serveur inconnu"
    if now.hour * 60 + now.minute >= cutoff:
        return f"vendredi après l'heure limite ({FRIDAY_CUTOFF_HYPOTHESIS})"
    return None


def check_weekend(
    *,
    horizon: StrategyHorizon,
    holding: HoldingRules,
    now: datetime,
    settings: RiskSettings,
    server_offset_seconds: int | None,
) -> CheckResult:
    """Sans détention le week-end : un horizon de plusieurs jours est refusé ; aucune entrée après l'heure limite du
    vendredi ni pendant le week-end ; heure limite ou décalage du serveur inconnu, aucune entrée le vendredi.
    ``max_holding_days`` est un plafond, jamais une durée imposée : il n'entre pas dans cette règle."""
    if holding.weekend_positions_allowed:
        return _ok(RULE_WEEKEND)
    if horizon in MULTI_DAY_HORIZONS:
        return _no(RULE_WEEKEND, f"horizon {horizon.value} sans détention permise le week-end")
    phase = _weekend_phase(now=now, settings=settings, server_offset_seconds=server_offset_seconds)
    return _ok(RULE_WEEKEND) if phase is None else _no(RULE_WEEKEND, phase)


def weekend_close_reason(
    *, now: datetime, holding: HoldingRules, settings: RiskSettings, server_offset_seconds: int | None
) -> str | None:
    """Gestion : motif de la fermeture ``HOLDING_RULE`` due pour les positions ouvertes dès l'heure limite du vendredi,
    et dès le vendredi 00:00 UTC si elle ou le décalage du serveur est inconnu (une fermeture réduit le risque) ;
    ``None`` si aucune fermeture n'est due. Le motif est journalisé pour que le propriétaire voie pourquoi."""
    if holding.weekend_positions_allowed:
        return None
    return _weekend_phase(now=now, settings=settings, server_offset_seconds=server_offset_seconds)


def weekend_close_due(
    *, now: datetime, holding: HoldingRules, settings: RiskSettings, server_offset_seconds: int | None
) -> bool:
    reason = weekend_close_reason(
        now=now, holding=holding, settings=settings, server_offset_seconds=server_offset_seconds
    )
    return reason is not None


def is_risk_reduction(*, reason: ManagementReason, unrealized_pnl: Decimal | None) -> bool:
    """Fermeture qui réduit le risque : motif protecteur, ou fermeture par une stratégie d'une position en perte
    latente. Une prise de bénéfice d'une stratégie n'en est pas une (pas d'exploitation de latence)."""
    if reason in PROTECTIVE_REASONS:
        return True
    return unrealized_pnl is not None and unrealized_pnl < ZERO


def check_min_holding(
    *,
    action: ManagementAction,
    risk_reduction: bool,
    opened_at: datetime | None,
    now: datetime,
    holding: HoldingRules,
) -> CheckResult:
    """Gestion : une fermeture avant ``min_holding_seconds`` ne passe que comme réduction de risque, et n'est alors
    jamais refusée. Rapprocher un stop ou annuler un ordre en attente n'est pas retenu par cette règle."""
    if action not in CLOSING_ACTIONS or risk_reduction:
        return _ok(RULE_MIN_HOLDING)
    if opened_at is None:
        return _no(RULE_MIN_HOLDING, "heure d'ouverture inconnue : seule une réduction de risque peut fermer")
    if now - opened_at < timedelta(seconds=holding.min_holding_seconds):
        return _no(RULE_MIN_HOLDING, "fermeture avant la détention minimale hors réduction de risque")
    return _ok(RULE_MIN_HOLDING)


def holding_deadline(*, opened_at: datetime, holding: HoldingRules) -> datetime | None:
    """Échéance de détention du mandat (``None`` : règle de la stratégie)."""
    if holding.max_holding_days is None:
        return None
    return opened_at + timedelta(days=holding.max_holding_days)


def holding_expired(*, opened_at: datetime, now: datetime, holding: HoldingRules) -> bool:
    """Échéance atteinte : la gestion émet une fermeture ``HOLDING_RULE`` (réduction de risque)."""
    deadline = holding_deadline(opened_at=opened_at, holding=holding)
    return deadline is not None and now >= deadline
