"""Règles du Risk Engine, une par une (jalon 1.6) : chaque règle rend un ``CheckResult`` à identifiant stable et
refuse dès qu'une pièce manque, est périmée ou incohérente."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest

from tests.factories import NOW, intent, mandate, strategy, symbol_spec
from traderia.control.risk import rules
from traderia.control.risk.rules import RiskSettings
from traderia.core.contracts import (
    Approach,
    AssetClass,
    CalendarEvent,
    CheckResult,
    CycleKind,
    DataOrigin,
    HoldingRules,
    KillSwitchLevel,
    KillSwitchOrigin,
    KillSwitchState,
    LossBudget,
    ManagementAction,
    ManagementReason,
    MandateLedgerState,
    RiskLimits,
    StrategyHorizon,
    Tick,
    TradingMode,
    ValidationStatus,
)
from traderia.core.status_journal import StatusAnomaly, VerifiedStatus

SETTINGS = RiskSettings()
XAU = symbol_spec(asset_class=AssetClass.METAL)


def _refused(result: CheckResult, rule_id: str) -> None:
    assert result.rule_id == rule_id
    assert not result.passed
    assert result.detail


def _passed(result: CheckResult, rule_id: str) -> None:
    assert result.rule_id == rule_id
    assert result.passed, result.detail


def ledger(**over: Any) -> MandateLedgerState:
    base: dict[str, Any] = dict(
        account_ref="xm-demo-a",
        mandate_id="m1-demo",
        mandate_version=1,
        cycle_id="c-2026-w49",
        cycle_kind=CycleKind.WEEKLY,
        mandate_started_at=NOW - timedelta(days=3),
        cycle_started_at=NOW - timedelta(days=1),
        as_of=NOW,
        ledger_head_seq=4,
        capital_reference=Decimal("100"),
        capital_start=Decimal("100"),
        sizing_capital=Decimal("100"),
        margin_used=Decimal("0"),
        open_risk=Decimal("0"),
        trades_today=0,
        consecutive_losses=0,
        peak_performance_equity=Decimal("100"),
    )
    base.update(over)
    return MandateLedgerState.model_validate(base)


def tick(**over: Any) -> Tick:
    at: datetime = over.pop("time_utc", NOW - timedelta(seconds=1))
    base: dict[str, Any] = dict(
        account_ref="xm-demo-a",
        symbol="XAUUSD",
        time_msc=int(at.timestamp() * 1000),
        time_utc=at,
        bid=Decimal("4550.00"),
        ask=Decimal("4550.25"),
        flags=6,
        data_origin=DataOrigin.SIMULATED,
    )
    base.update(over)
    return Tick.model_validate(base)


def event(**over: Any) -> CalendarEvent:
    base: dict[str, Any] = dict(
        value_id=1,
        event_id=840030016,
        country_code="US",
        currency="USD",
        name="Nonfarm Payrolls",
        importance="HIGH",
        time_utc=NOW + timedelta(hours=6),
        captured_at=NOW - timedelta(hours=1),
    )
    base.update(over)
    return CalendarEvent.model_validate(base)


def status(
    value: ValidationStatus | None = ValidationStatus.DEMO_ADMITTED, *, degraded: bool = False
) -> VerifiedStatus:
    anomalies = (StatusAnomaly(seq=3, change_id=uuid4(), reason="signature invalide"),) if degraded else ()
    return VerifiedStatus(strategy_id="xau-orb", version="1.0.0", status=value, change_id=uuid4(), anomalies=anomalies)


# --- réglages bornés (Q5) -------------------------------------------------------------------------------------------


def test_settings_defaults_and_bounds() -> None:
    assert SETTINGS.price_max_age_seconds == 5
    assert SETTINGS.integrity_max_age_hours == 26  # config/storage/checkpoints.yaml, max_age_hours
    assert SETTINGS.calendar_max_age_hours == 24
    assert SETTINGS.news_min_importance == "MODERATE"  # provisoire (Q3) : le plus prudent des seuils proposés
    assert SETTINGS.clock_skew_seconds == 2
    with pytest.raises(ValueError, match="hors bornes"):
        RiskSettings(news_min_importance="NONE")
    with pytest.raises(ValueError, match="hors bornes"):
        RiskSettings(news_min_importance="CRITICAL")
    out_of_bounds: tuple[dict[str, Any], ...] = (
        {"price_max_age_seconds": 0},
        {"price_max_age_seconds": 61},
        {"integrity_max_age_hours": 27},
        {"calendar_max_age_hours": 49},
        {"clock_skew_seconds": 11},
    )
    for bad in out_of_bounds:
        with pytest.raises(ValueError, match="hors bornes"):
            RiskSettings(**bad)


def test_rule_ids_are_stable_and_unique() -> None:
    assert len(set(rules.ENTRY_RULE_IDS)) == len(rules.ENTRY_RULE_IDS)
    assert all(rule_id.startswith("risk.") for rule_id in rules.ENTRY_RULE_IDS)


# --- mandat, compte, mode -------------------------------------------------------------------------------------------


def test_mandate_in_force() -> None:
    m = mandate()
    _passed(rules.check_mandate_in_force(mandate=m, now=NOW), rules.RULE_MANDATE_IN_FORCE)
    _refused(rules.check_mandate_in_force(mandate=m, now=NOW - timedelta(seconds=1)), rules.RULE_MANDATE_IN_FORCE)
    _refused(rules.check_mandate_in_force(mandate=m, now=m.valid_until), rules.RULE_MANDATE_IN_FORCE)
    _refused(rules.check_mandate_in_force(mandate=None, now=NOW), rules.RULE_MANDATE_IN_FORCE)


def test_account_must_be_cited_by_the_mandate() -> None:
    m = mandate()
    _passed(rules.check_account(mandate=m, account_ref="xm-demo-a"), rules.RULE_ACCOUNT)
    _refused(rules.check_account(mandate=m, account_ref="xm-demo-b"), rules.RULE_ACCOUNT)


def test_mode_must_match_and_real_stays_locked() -> None:
    m = mandate()
    _passed(rules.check_mode(mandate=m, mode=TradingMode.DEMO), rules.RULE_MODE)
    _refused(rules.check_mode(mandate=m, mode=TradingMode.REAL), rules.RULE_MODE)
    _passed(rules.check_real_lock(mode=TradingMode.DEMO), rules.RULE_REAL_LOCKED)
    _refused(rules.check_real_lock(mode=TradingMode.REAL), rules.RULE_REAL_LOCKED)


def test_approach_and_strategy_allowlists() -> None:
    m = mandate(allowed_strategies=("xau-orb",))
    _passed(rules.check_approach(mandate=m, source=strategy()), rules.RULE_APPROACH)
    _refused(rules.check_approach(mandate=m, source=strategy(Approach.AGENT)), rules.RULE_APPROACH)
    _refused(rules.check_approach(mandate=m, source=strategy(strategy_id="other")), rules.RULE_APPROACH)
    _passed(rules.check_approach(mandate=mandate(), source=strategy(strategy_id="other")), rules.RULE_APPROACH)


def test_symbol_allowlist_and_asset_class() -> None:
    _passed(rules.check_symbol(mandate=mandate(), spec=XAU), rules.RULE_SYMBOL)
    _refused(rules.check_symbol(mandate=mandate(), spec=symbol_spec()), rules.RULE_SYMBOL)  # classe OTHER
    _refused(rules.check_symbol(mandate=mandate(allowed_symbols=("EURUSD",)), spec=XAU), rules.RULE_SYMBOL)
    _refused(rules.check_symbol(mandate=mandate(), spec=None), rules.RULE_SYMBOL)


def test_intent_window() -> None:
    i = intent()
    _passed(rules.check_intent_window(intent=i, now=NOW), rules.RULE_INTENT_WINDOW)
    _refused(rules.check_intent_window(intent=i, now=i.expires_at), rules.RULE_INTENT_WINDOW)
    _refused(
        rules.check_intent_window(intent=i, now=NOW - timedelta(seconds=SETTINGS.clock_skew_seconds + 1)),
        rules.RULE_INTENT_WINDOW,
    )


# --- arrêt d'urgence, intégrité, statut -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "passed"),
    [
        (KillSwitchState(level=KillSwitchLevel.NONE, since=NOW), True),
        (KillSwitchState(level=KillSwitchLevel.PAUSE_ENTRIES, since=NOW, origin=KillSwitchOrigin.OWNER_CLI), False),
        (KillSwitchState(level=KillSwitchLevel.CLOSE_ALL_AND_LOCK, since=NOW), False),
        (None, False),
    ],
)
def test_kill_switch(state: KillSwitchState | None, passed: bool) -> None:
    result = rules.check_kill_switch(state=state)
    assert result.rule_id == rules.RULE_KILL_SWITCH
    assert result.passed is passed


def test_integrity_must_be_fresh_and_allow_new_risk() -> None:
    fresh = NOW - timedelta(hours=1)
    stale = NOW - timedelta(hours=26, seconds=1)
    _passed(
        rules.check_integrity(allows_new_risk=True, checked_at=fresh, now=NOW, settings=SETTINGS), rules.RULE_INTEGRITY
    )
    _refused(
        rules.check_integrity(allows_new_risk=False, checked_at=fresh, now=NOW, settings=SETTINGS), rules.RULE_INTEGRITY
    )
    _refused(
        rules.check_integrity(allows_new_risk=True, checked_at=stale, now=NOW, settings=SETTINGS), rules.RULE_INTEGRITY
    )
    _refused(
        rules.check_integrity(allows_new_risk=None, checked_at=None, now=NOW, settings=SETTINGS), rules.RULE_INTEGRITY
    )
    future = NOW + timedelta(seconds=SETTINGS.clock_skew_seconds + 1)
    _refused(
        rules.check_integrity(allows_new_risk=True, checked_at=future, now=NOW, settings=SETTINGS), rules.RULE_INTEGRITY
    )


def test_strategy_status_is_recomputed_never_declared() -> None:
    src = strategy(declared_status=ValidationStatus.OFFENSIVE_QUALIFIED)
    m = mandate()
    _passed(
        rules.check_strategy_status(status=status(), source=src, mandate=m, certificate_verified=False),
        rules.RULE_STATUS,
    )
    for bad in (
        None,
        status(None),
        status(ValidationStatus.LAB_CANDIDATE),
        status(ValidationStatus.SUSPENDED),
        status(degraded=True),
    ):
        _refused(
            rules.check_strategy_status(status=bad, source=src, mandate=m, certificate_verified=False),
            rules.RULE_STATUS,
        )
    other = VerifiedStatus(strategy_id="other", version="1.0.0", status=ValidationStatus.DEMO_ADMITTED, change_id=None)
    _refused(
        rules.check_strategy_status(status=other, source=src, mandate=m, certificate_verified=False), rules.RULE_STATUS
    )


def test_offensive_risk_requires_a_qualified_status_and_a_verified_certificate() -> None:
    offensive = mandate(limits=RiskLimits(risk_per_trade=Decimal("0.05")))
    qualified = status(ValidationStatus.OFFENSIVE_QUALIFIED)
    src = strategy()
    _refused(
        rules.check_strategy_status(status=status(), source=src, mandate=offensive, certificate_verified=True),
        rules.RULE_STATUS,
    )
    _refused(
        rules.check_strategy_status(status=qualified, source=src, mandate=offensive, certificate_verified=False),
        rules.RULE_STATUS,
    )
    _passed(
        rules.check_strategy_status(status=qualified, source=src, mandate=offensive, certificate_verified=True),
        rules.RULE_STATUS,
    )


# --- prix, provenance, spread, calendrier ---------------------------------------------------------------------------


def test_price_must_exist_match_and_be_fresh() -> None:
    _passed(rules.check_price(tick=tick(), symbol="XAUUSD", now=NOW, settings=SETTINGS), rules.RULE_PRICE)
    _refused(rules.check_price(tick=None, symbol="XAUUSD", now=NOW, settings=SETTINGS), rules.RULE_PRICE)
    _refused(rules.check_price(tick=tick(), symbol="EURUSD", now=NOW, settings=SETTINGS), rules.RULE_PRICE)
    old = tick(time_utc=NOW - timedelta(seconds=6))
    _refused(rules.check_price(tick=old, symbol="XAUUSD", now=NOW, settings=SETTINGS), rules.RULE_PRICE)
    ahead = tick(time_utc=NOW + timedelta(seconds=3))
    _refused(rules.check_price(tick=ahead, symbol="XAUUSD", now=NOW, settings=SETTINGS), rules.RULE_PRICE)


def test_spread_refuses_until_the_reference_is_measured() -> None:
    # 25 points de spread (0,25 / 0,01).
    _refused(
        rules.check_spread(tick=tick(), spec=XAU, reference_points=None, limits=mandate().limits), rules.RULE_SPREAD
    )
    assert rules.SPREAD_REFERENCE_HYPOTHESIS == "H-XM-LIM-SPREAD-REF"
    _passed(
        rules.check_spread(tick=tick(), spec=XAU, reference_points=Decimal("13"), limits=mandate().limits),
        rules.RULE_SPREAD,
    )
    _refused(
        rules.check_spread(tick=tick(), spec=XAU, reference_points=Decimal("12"), limits=mandate().limits),
        rules.RULE_SPREAD,
    )
    _refused(
        rules.check_spread(tick=tick(), spec=XAU, reference_points=Decimal("0"), limits=mandate().limits),
        rules.RULE_SPREAD,
    )


def test_calendar_missing_or_stale_refuses_entries() -> None:
    m = mandate()
    fresh = NOW - timedelta(hours=1)
    _passed(
        rules.check_calendar(
            captured_at=fresh, events=(event(),), spec=XAU, holding=m.holding, now=NOW, settings=SETTINGS
        ),
        rules.RULE_CALENDAR,
    )
    _refused(
        rules.check_calendar(captured_at=None, events=(), spec=XAU, holding=m.holding, now=NOW, settings=SETTINGS),
        rules.RULE_CALENDAR,
    )
    _refused(
        rules.check_calendar(
            captured_at=NOW - timedelta(hours=25), events=(), spec=XAU, holding=m.holding, now=NOW, settings=SETTINGS
        ),
        rules.RULE_CALENDAR,
    )


def test_calendar_blackout_around_high_impact_events_on_the_symbol_currencies() -> None:
    m = mandate()  # news_blackout_minutes = 15
    fresh = NOW - timedelta(hours=1)
    near = event(time_utc=NOW + timedelta(minutes=10))
    just_after = event(time_utc=NOW - timedelta(minutes=14))
    elsewhere = event(time_utc=NOW + timedelta(minutes=5), currency="JPY", country_code="JP")
    minor = event(time_utc=NOW + timedelta(minutes=5), importance="LOW")
    for blocking in (near, just_after):
        _refused(
            rules.check_calendar(
                captured_at=fresh, events=(blocking,), spec=XAU, holding=m.holding, now=NOW, settings=SETTINGS
            ),
            rules.RULE_CALENDAR,
        )
    for harmless in (elsewhere, minor):
        _passed(
            rules.check_calendar(
                captured_at=fresh, events=(harmless,), spec=XAU, holding=m.holding, now=NOW, settings=SETTINGS
            ),
            rules.RULE_CALENDAR,
        )


# --- registre virtuel -----------------------------------------------------------------------------------------------


def test_capital_floor() -> None:
    limits = mandate().limits  # plancher 10
    _passed(rules.check_capital_floor(ledger=ledger(), limits=limits), rules.RULE_CAPITAL_FLOOR)
    low = ledger(cycle_realized_pnl=Decimal("-91"), mandate_net_performance=Decimal("-91"), sizing_capital=Decimal("9"))
    _refused(rules.check_capital_floor(ledger=low, limits=limits), rules.RULE_CAPITAL_FLOOR)


def test_loss_budget_total_lock_headroom_and_per_cycle() -> None:
    budget = LossBudget(total_usd=Decimal("50"), per_cycle_usd=Decimal("20"))
    _passed(
        rules.check_loss_budget(ledger=ledger(loss_budget_total=Decimal("50")), budget=budget), rules.RULE_LOSS_BUDGET
    )
    locked = ledger(
        loss_budget_total=Decimal("50"),
        mandate_net_performance=Decimal("-50"),
        cycle_realized_pnl=Decimal("-50"),
        sizing_capital=Decimal("50"),
        loss_budget_exhausted_at=NOW,
    )
    _refused(rules.check_loss_budget(ledger=locked, budget=budget), rules.RULE_LOSS_BUDGET)
    no_headroom = ledger(
        loss_budget_total=Decimal("50"),
        mandate_net_performance=Decimal("-45"),
        cycle_realized_pnl=Decimal("-15"),
        capital_start=Decimal("70"),
        sizing_capital=Decimal("55"),
        open_risk=Decimal("5"),
    )
    _refused(rules.check_loss_budget(ledger=no_headroom, budget=budget), rules.RULE_LOSS_BUDGET)
    cycle_spent = ledger(
        cycle_realized_pnl=Decimal("-20"), mandate_net_performance=Decimal("-20"), sizing_capital=Decimal("80")
    )
    _refused(rules.check_loss_budget(ledger=cycle_spent, budget=budget), rules.RULE_LOSS_BUDGET)


def test_positions_trades_and_loss_pause() -> None:
    limits = mandate().limits  # 2 positions, 10 trades par jour, pause de 30 min après 3 pertes
    _passed(rules.check_positions(open_positions=1, limits=limits), rules.RULE_MAX_POSITIONS)
    _refused(rules.check_positions(open_positions=2, limits=limits), rules.RULE_MAX_POSITIONS)
    _passed(rules.check_trades_today(ledger=ledger(trades_today=9), limits=limits), rules.RULE_TRADES_PER_DAY)
    _refused(rules.check_trades_today(ledger=ledger(trades_today=10), limits=limits), rules.RULE_TRADES_PER_DAY)
    streak = ledger(consecutive_losses=3)
    recent = NOW - timedelta(minutes=29)
    _refused(rules.check_loss_pause(ledger=streak, limits=limits, last_loss_at=recent, now=NOW), rules.RULE_LOSS_PAUSE)
    _refused(rules.check_loss_pause(ledger=streak, limits=limits, last_loss_at=None, now=NOW), rules.RULE_LOSS_PAUSE)
    _passed(
        rules.check_loss_pause(ledger=streak, limits=limits, last_loss_at=NOW - timedelta(minutes=30), now=NOW),
        rules.RULE_LOSS_PAUSE,
    )
    _passed(
        rules.check_loss_pause(ledger=ledger(consecutive_losses=2), limits=limits, last_loss_at=None, now=NOW),
        rules.RULE_LOSS_PAUSE,
    )


def test_open_risk_room() -> None:
    limits = mandate().limits  # 2 % x 1,5 = 3 % du capital de dimensionnement
    assert rules.open_risk_room(ledger=ledger(open_risk=Decimal("1")), limits=limits) == Decimal("2.000")
    _passed(rules.check_open_risk(ledger=ledger(open_risk=Decimal("1")), limits=limits), rules.RULE_OPEN_RISK)
    _refused(rules.check_open_risk(ledger=ledger(open_risk=Decimal("3")), limits=limits), rules.RULE_OPEN_RISK)


def test_news_threshold_defaults_to_moderate_and_is_a_bounded_setting() -> None:
    m = mandate()
    fresh = NOW - timedelta(hours=1)
    moderate = (event(time_utc=NOW + timedelta(minutes=5), importance="MODERATE"),)

    def check(events: tuple[CalendarEvent, ...], settings: RiskSettings = SETTINGS, spec: Any = XAU) -> CheckResult:
        return rules.check_calendar(
            captured_at=fresh, events=events, spec=spec, holding=m.holding, now=NOW, settings=settings
        )

    _refused(check(moderate), rules.RULE_CALENDAR)
    _passed(check(moderate, RiskSettings(news_min_importance="HIGH")), rules.RULE_CALENDAR)
    _refused(
        check((event(time_utc=NOW + timedelta(minutes=5), importance="LOW"),), RiskSettings(news_min_importance="LOW")),
        rules.RULE_CALENDAR,
    )


def test_unknown_importance_or_currency_mapping_refuses() -> None:
    m = mandate()
    fresh = NOW - timedelta(hours=1)
    soon = NOW + timedelta(minutes=5)

    def check(events: tuple[CalendarEvent, ...], spec: Any = XAU) -> CheckResult:
        return rules.check_calendar(
            captured_at=fresh, events=events, spec=spec, holding=m.holding, now=NOW, settings=SETTINGS
        )

    _refused(check((event(time_utc=soon, importance="NONE"),)), rules.RULE_CALENDAR)
    _refused(check((event(time_utc=soon, currency=""),)), rules.RULE_CALENDAR)
    _refused(check((), spec=symbol_spec(asset_class=AssetClass.METAL, currency_profit="")), rules.RULE_CALENDAR)
    # hors de la fenêtre, une importance inconnue ne bloque pas
    _passed(check((event(time_utc=NOW + timedelta(hours=2), importance="NONE"),)), rules.RULE_CALENDAR)


# --- détention -------------------------------------------------------------------------------------------------------


def test_declared_horizon_is_checked_against_the_registered_one() -> None:
    holding = mandate().holding
    src = strategy(horizon=StrategyHorizon.INTRADAY)
    _passed(
        rules.check_horizon(source=src, registered_horizon=StrategyHorizon.INTRADAY, holding=holding),
        rules.RULE_HORIZON,
    )
    _refused(rules.check_horizon(source=src, registered_horizon=None, holding=holding), rules.RULE_HORIZON)
    _refused(
        rules.check_horizon(source=src, registered_horizon=StrategyHorizon.SWING, holding=holding), rules.RULE_HORIZON
    )
    narrow = HoldingRules(allowed_horizons=(StrategyHorizon.SCALP,))
    _refused(
        rules.check_horizon(source=src, registered_horizon=StrategyHorizon.INTRADAY, holding=narrow), rules.RULE_HORIZON
    )


@pytest.mark.parametrize(
    ("horizon", "weekend_allowed", "passed"),
    [
        (StrategyHorizon.SCALP, False, True),
        (StrategyHorizon.INTRADAY, False, True),
        (StrategyHorizon.SWING, False, False),
        (StrategyHorizon.POSITION, False, False),
        (StrategyHorizon.SWING, True, True),
        (StrategyHorizon.POSITION, True, True),
    ],
)
def test_multi_day_horizons_are_refused_when_weekend_holding_is_not_allowed(
    horizon: StrategyHorizon, weekend_allowed: bool, passed: bool
) -> None:
    holding = HoldingRules(weekend_positions_allowed=weekend_allowed)
    wednesday = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    result = rules.check_weekend(
        horizon=horizon, holding=holding, now=wednesday, settings=SETTINGS, server_offset_seconds=7200
    )
    assert result.rule_id == rules.RULE_WEEKEND
    assert result.passed is passed


def test_closing_before_min_holding_is_allowed_only_as_a_risk_reduction() -> None:
    holding = HoldingRules()  # 120 s
    opened = NOW - timedelta(seconds=60)
    for action in (ManagementAction.CLOSE, ManagementAction.PARTIAL_CLOSE):
        _refused(
            rules.check_min_holding(action=action, risk_reduction=False, opened_at=opened, now=NOW, holding=holding),
            rules.RULE_MIN_HOLDING,
        )
        _passed(
            rules.check_min_holding(action=action, risk_reduction=True, opened_at=opened, now=NOW, holding=holding),
            rules.RULE_MIN_HOLDING,
        )
        _passed(
            rules.check_min_holding(
                action=action, risk_reduction=False, opened_at=NOW - timedelta(seconds=120), now=NOW, holding=holding
            ),
            rules.RULE_MIN_HOLDING,
        )
    # rapprocher un stop ou annuler un ordre en attente n'est jamais retenu par la détention minimale
    for action in (ManagementAction.MOVE_STOP, ManagementAction.CANCEL_PENDING):
        _passed(
            rules.check_min_holding(action=action, risk_reduction=False, opened_at=opened, now=NOW, holding=holding),
            rules.RULE_MIN_HOLDING,
        )
    # heure d'ouverture inconnue : une réduction de risque passe, le reste est refusé
    _passed(
        rules.check_min_holding(
            action=ManagementAction.CLOSE, risk_reduction=True, opened_at=None, now=NOW, holding=holding
        ),
        rules.RULE_MIN_HOLDING,
    )
    _refused(
        rules.check_min_holding(
            action=ManagementAction.CLOSE, risk_reduction=False, opened_at=None, now=NOW, holding=holding
        ),
        rules.RULE_MIN_HOLDING,
    )


def test_max_holding_deadline() -> None:
    opened = NOW - timedelta(days=2)
    assert rules.holding_deadline(opened_at=opened, holding=HoldingRules()) is None
    assert rules.holding_deadline(opened_at=opened, holding=HoldingRules(max_holding_days=1)) == opened + timedelta(
        days=1
    )
    assert rules.holding_expired(opened_at=opened, now=NOW, holding=HoldingRules(max_holding_days=1))
    assert not rules.holding_expired(opened_at=opened, now=NOW, holding=HoldingRules(max_holding_days=3))
    assert not rules.holding_expired(opened_at=opened, now=NOW, holding=HoldingRules())


# --- heure limite du vendredi (H-XM-SESSION-FRI-CUTOFF) ------------------------------------------------------------

FRIDAY = datetime(2026, 12, 11, tzinfo=UTC)
NO_WEEKEND = HoldingRules()  # weekend_positions_allowed = False


def test_friday_cutoff_is_a_named_bounded_hypothesis() -> None:
    assert rules.FRIDAY_CUTOFF_HYPOTHESIS == "H-XM-SESSION-FRI-CUTOFF"
    assert SETTINGS.friday_cutoff_utc_minute == 18 * 60  # prudent : au moins deux heures avant la clôture supposée
    assert RiskSettings(friday_cutoff_utc_minute=None).friday_cutoff_utc_minute is None  # inconnue
    for bad in (11 * 60 + 59, 20 * 60 + 1):
        with pytest.raises(ValueError, match="hors bornes"):
            RiskSettings(friday_cutoff_utc_minute=bad)


def _weekend(
    now: datetime, *, settings: RiskSettings = SETTINGS, offset: int | None = 7200, holding: HoldingRules = NO_WEEKEND
) -> CheckResult:
    return rules.check_weekend(
        horizon=StrategyHorizon.INTRADAY, holding=holding, now=now, settings=settings, server_offset_seconds=offset
    )


def test_entries_are_refused_after_the_friday_cutoff_and_over_the_weekend() -> None:
    _passed(_weekend(FRIDAY + timedelta(hours=17, minutes=59)), rules.RULE_WEEKEND)
    _refused(_weekend(FRIDAY + timedelta(hours=18)), rules.RULE_WEEKEND)
    _refused(_weekend(FRIDAY + timedelta(days=1, hours=10)), rules.RULE_WEEKEND)  # samedi
    _refused(_weekend(FRIDAY + timedelta(days=2, hours=22)), rules.RULE_WEEKEND)  # dimanche
    _passed(_weekend(FRIDAY + timedelta(days=3, hours=1)), rules.RULE_WEEKEND)  # lundi
    weekend_ok = HoldingRules(weekend_positions_allowed=True)
    _passed(_weekend(FRIDAY + timedelta(hours=20), holding=weekend_ok), rules.RULE_WEEKEND)


def test_unknown_cutoff_or_server_offset_refuses_every_friday_entry() -> None:
    morning = FRIDAY + timedelta(hours=8)
    _refused(_weekend(morning, settings=RiskSettings(friday_cutoff_utc_minute=None)), rules.RULE_WEEKEND)
    _refused(_weekend(morning, offset=None), rules.RULE_WEEKEND)
    # un autre jour, l'inconnue ne bloque rien
    _passed(_weekend(FRIDAY - timedelta(days=1), offset=None), rules.RULE_WEEKEND)


def test_open_positions_are_due_for_a_holding_rule_close_from_the_cutoff() -> None:
    def due(
        now: datetime, settings: RiskSettings = SETTINGS, offset: int | None = 7200, holding: HoldingRules = NO_WEEKEND
    ) -> bool:
        return rules.weekend_close_due(now=now, holding=holding, settings=settings, server_offset_seconds=offset)

    assert not due(FRIDAY + timedelta(hours=17, minutes=59))
    assert due(FRIDAY + timedelta(hours=18))
    assert due(FRIDAY + timedelta(days=1))
    assert not due(FRIDAY + timedelta(days=3))
    assert not due(FRIDAY + timedelta(hours=20), holding=HoldingRules(weekend_positions_allowed=True))
    # inconnue le vendredi : la fermeture (réduction de risque) est due, jamais une prise de risque
    assert due(FRIDAY + timedelta(hours=8), settings=RiskSettings(friday_cutoff_utc_minute=None))
    assert due(FRIDAY + timedelta(hours=8), offset=None)


# --- réduction de risque -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "reason",
    [
        ManagementReason.KILL_SWITCH,
        ManagementReason.RISK_ENGINE,
        ManagementReason.MISSING_STOP,
        ManagementReason.HOLDING_RULE,
    ],
)
def test_protective_reasons_are_risk_reductions(reason: ManagementReason) -> None:
    assert rules.is_risk_reduction(reason=reason, unrealized_pnl=Decimal("5"))
    assert rules.is_risk_reduction(reason=reason, unrealized_pnl=None)


def test_a_strategy_close_reduces_risk_only_at_an_unrealized_loss() -> None:
    assert rules.is_risk_reduction(reason=ManagementReason.INTENT, unrealized_pnl=Decimal("-0.01"))
    assert not rules.is_risk_reduction(reason=ManagementReason.INTENT, unrealized_pnl=Decimal("0"))
    assert not rules.is_risk_reduction(reason=ManagementReason.INTENT, unrealized_pnl=Decimal("3"))
    assert not rules.is_risk_reduction(reason=ManagementReason.INTENT, unrealized_pnl=None)


def test_profit_taking_before_min_holding_is_refused_with_its_reason() -> None:
    reduction = rules.is_risk_reduction(reason=ManagementReason.INTENT, unrealized_pnl=Decimal("3"))
    result = rules.check_min_holding(
        action=ManagementAction.CLOSE,
        risk_reduction=reduction,
        opened_at=NOW - timedelta(seconds=30),
        now=NOW,
        holding=HoldingRules(),
    )
    _refused(result, rules.RULE_MIN_HOLDING)
    assert "détention minimale" in result.detail


def test_the_weekend_close_reason_names_the_unknown() -> None:
    def reason(now: datetime, settings: RiskSettings = SETTINGS, offset: int | None = 7200) -> str | None:
        return rules.weekend_close_reason(now=now, holding=NO_WEEKEND, settings=settings, server_offset_seconds=offset)

    morning = FRIDAY + timedelta(hours=8)
    unknown_cutoff = reason(morning, settings=RiskSettings(friday_cutoff_utc_minute=None))
    assert unknown_cutoff is not None
    assert "heure limite inconnue" in unknown_cutoff
    unknown_offset = reason(morning, offset=None)
    assert unknown_offset is not None
    assert "décalage du serveur inconnu" in unknown_offset
    assert reason(morning) is None
    after = reason(FRIDAY + timedelta(hours=18))
    assert after is not None
    assert "après l'heure limite" in after
