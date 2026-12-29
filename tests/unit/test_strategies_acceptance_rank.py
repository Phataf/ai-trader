"""Ordre d'un rang signé (ADR 0049, amendement 2 ; ADR 0059) : une intention au plus, aux distances du rang.

Données fictives, provenance SIMULATED. Ces essais sont techniques : un ordre de recette ne cherche aucun gain et n'est
jamais présenté comme une mesure XM."""

from __future__ import annotations

from dataclasses import MISSING, fields, replace
from datetime import datetime, timedelta
from decimal import Context, Decimal, localcontext
from typing import Any

import pytest

from tests.acceptance_rank_support import (
    ACCOUNT,
    ASK,
    AT,
    BID,
    CLOSES,
    OPENS,
    POINT,
    SETTINGS,
    context,
    facts,
    quote,
    signed,
    spec,
)
from traderia.core.contracts import (
    Approach,
    DataOrigin,
    OrderType,
    Side,
    StrategyHorizon,
    TradeIntent,
    TradingMode,
    ValidationStatus,
)
from traderia.strategies.acceptance_rank import RankFacts, RankOrders, RankSettings
from traderia.strategies.composition import CompositionError, IntentContext

pytestmark = pytest.mark.unit

D = Decimal
ONE_SECOND = timedelta(seconds=1)


def proposed(given: RankFacts | None = None, *, at: datetime = AT, orders: RankOrders | None = None) -> TradeIntent:
    found = (orders or RankOrders(context(), SETTINGS)).propose(given or facts(at), now=at)
    assert found.reason == ""
    assert found.intent is not None
    return found.intent


def refused(given: RankFacts | None, *, at: datetime = AT) -> str:
    found = RankOrders(context(), SETTINGS).propose(given, now=at)
    assert found.intent is None
    assert found.reason != ""
    return found.reason


# --- un seul rang possible --------------------------------------------------------------------------------------------


def test_no_open_rank_gives_nothing() -> None:
    assert refused(facts(open_ranks=())) == "aucun rang ouvert"
    assert refused(facts(open_ranks=(), spec=None, quote=None)) == "aucun rang ouvert"


@pytest.mark.parametrize("second", [{"side": Side.SELL}, {"symbol": "GBPUSD"}])
def test_two_open_ranks_give_nothing(second: dict[str, Any]) -> None:
    ranks = (signed(1), signed(2, **second))
    assert refused(facts(open_ranks=ranks)) == "plusieurs rangs ouverts : 1, 2"
    assert refused(facts(open_ranks=ranks, spec=None, quote=None)) == "plusieurs rangs ouverts : 1, 2"


def test_unreadable_facts_give_nothing() -> None:
    assert refused(None) == "lecture impossible"


@pytest.mark.parametrize("missing", ["spec", "quote"])
def test_an_open_rank_without_its_price_or_its_symbol_gives_nothing(missing: str) -> None:
    absent: dict[str, Any] = {missing: None}
    assert refused(facts(**absent)) == "prix ou caractéristiques du symbole absents"


# --- distances --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("side", "tolerance", "stop", "target"),
    [
        (Side.BUY, 5, "1.09953", "1.10497"),
        (Side.BUY, 4, "1.09952", "1.10498"),
        (Side.BUY, 1, "1.09951", "1.10499"),
        (Side.SELL, 5, "1.10037", "1.09493"),
        (Side.SELL, 4, "1.10038", "1.09492"),
        (Side.SELL, 1, "1.10039", "1.09491"),
    ],
)
def test_levels_aim_at_the_middle_of_the_tolerance(side: Side, tolerance: int, stop: str, target: str) -> None:
    """À l'achat, les distances partent de la demande ; à la vente, de l'offre. L'arrondi va vers le prix."""
    intent = proposed(facts(open_ranks=(signed(side=side, distance_tolerance_points=tolerance),)))
    assert (intent.side, intent.stop_loss, intent.take_profit) == (side, D(stop), D(target))


@pytest.mark.parametrize("side", [Side.BUY, Side.SELL])
@pytest.mark.parametrize("step_points", [1, 2, 5])
def test_the_stop_is_never_farther_than_the_signed_distance(side: Side, step_points: int) -> None:
    step = step_points * POINT
    intent = proposed(facts(open_ranks=(signed(side=side),), spec=spec(tick_size=step)))
    away, reference = (1, ASK) if side is Side.BUY else (-1, BID)
    assert intent.take_profit is not None
    stop_points = away * (reference - intent.stop_loss) / POINT
    target_points = away * (intent.take_profit - reference) / POINT
    assert 45 <= stop_points <= 50
    assert 495 <= target_points <= 500
    assert intent.stop_loss % step == 0
    assert intent.take_profit % step == 0


@pytest.mark.parametrize(
    "distances",
    [
        {"stop_distance_points": 50, "target_distance_points": None, "distance_tolerance_points": 5},
        {"stop_distance_points": 45, "target_distance_points": 502, "distance_tolerance_points": 4},  # stop seul
        {"stop_distance_points": 42, "target_distance_points": 505, "distance_tolerance_points": 4},  # objectif seul
    ],
)
def test_a_quotation_step_too_wide_for_the_tolerance_gives_nothing(distances: dict[str, Any]) -> None:
    wide = spec(tick_size=10 * POINT)
    assert "pas de cotation" in refused(facts(open_ranks=(signed(**distances),), spec=wide))


def test_a_level_below_zero_gives_nothing() -> None:
    cheap = quote(bid=D("0.00010"), ask=D("0.00020"))  # stop voulu 47 points sous 20 points
    assert "niveau sous zéro" in refused(facts(quote=cheap))


def test_a_rank_without_target_gives_no_target() -> None:
    intent = proposed(facts(open_ranks=(signed(target_distance_points=None),)))
    assert (intent.stop_loss, intent.take_profit) == (D("1.09953"), None)


def test_the_decimal_context_of_the_caller_changes_nothing() -> None:
    expected = proposed()
    with localcontext(Context(prec=4)):
        assert proposed() == expected


# --- ce que porte l'intention -----------------------------------------------------------------------------------------


def test_the_intent_is_a_demo_acceptance_order_and_carries_no_size() -> None:
    intent = proposed()
    assert (intent.source.approach, intent.source.strategy_id) == (Approach.ACCEPTANCE_TEST, "technical-acceptance")
    assert intent.source.declared_status is ValidationStatus.DRAFT
    assert (intent.mode, intent.data_origin) == (TradingMode.DEMO, DataOrigin.SIMULATED)
    assert (intent.account_ref, intent.symbol, intent.order_type) == (ACCOUNT, "EURUSD", OrderType.MARKET)
    assert intent.requested_risk_fraction is None
    assert all(word in intent.rationale for word in ("recette-a", "phase-1", "rang 1"))


@pytest.mark.parametrize("horizon", [StrategyHorizon.SCALP, StrategyHorizon.INTRADAY])
def test_the_horizon_is_the_one_of_the_plan(horizon: StrategyHorizon) -> None:
    assert proposed(facts(horizon=horizon)).source.horizon is horizon


def test_a_rank_above_the_minimum_volume_gives_nothing() -> None:
    assert "volume" in refused(facts(open_ranks=(signed(volume_lots=D("0.02")),)))


@pytest.mark.parametrize("planned", [{"close_after_seconds": 300}, {"tightened_stop_distance_points": 20}])
def test_a_planned_exit_gives_nothing(planned: dict[str, Any]) -> None:
    assert "sortie prévue" in refused(facts(open_ranks=(signed(**planned),)))


# --- fenêtre, rythme, compte ------------------------------------------------------------------------------------------


def test_the_window_is_checked_again() -> None:
    for inside in (OPENS, CLOSES - ONE_SECOND):
        assert proposed(at=inside).created_at == inside
    for outside in (OPENS - ONE_SECOND, CLOSES, CLOSES + ONE_SECOND):
        assert "fenêtre" in refused(facts(outside), at=outside)


def test_the_intent_ends_with_the_window() -> None:
    assert proposed().expires_at == AT + timedelta(seconds=30)
    late = CLOSES - timedelta(seconds=10)
    assert proposed(at=late).expires_at == CLOSES


def test_a_busy_account_gives_nothing() -> None:
    assert "compte occupé" in refused(facts(account_busy=True))


def test_one_intent_a_minute() -> None:
    assert proposed(facts(last_intent_at=AT - timedelta(seconds=60))).created_at == AT
    for last in (AT - timedelta(seconds=59), AT, AT + ONE_SECOND):  # la dernière : datée du futur
        assert "trop tôt" in refused(facts(last_intent_at=last))


def test_a_restart_in_the_same_minute_keeps_the_same_identifier() -> None:
    first = proposed()
    again = AT + timedelta(seconds=59)
    assert proposed(at=again).intent_id == first.intent_id
    others = [
        proposed(at=AT + timedelta(seconds=60)),
        proposed(facts(open_ranks=(signed(2),))),
        proposed(facts(phase_id="phase-2")),
        proposed(facts(campaign_id="recette-b")),
        proposed(
            facts(spec=spec(account_ref="sim-s01"), quote=quote(account_ref="sim-s01")),
            orders=RankOrders(context("sim-s01"), SETTINGS),
        ),
    ]
    assert len({first.intent_id, *(intent.intent_id for intent in others)}) == 6


# --- prix douteux -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"quote": quote(AT - timedelta(seconds=6))}, "cotation périmée"),
        ({"quote": quote(AT + timedelta(seconds=2))}, "cotation périmée"),
        ({"quote_written_at": AT - timedelta(seconds=6)}, "écrit depuis trop longtemps"),
        ({"quote_written_at": AT + timedelta(seconds=2)}, "écrit depuis trop longtemps"),
        ({"quote": quote(account_ref="xm-demo-b")}, "autre compte"),
        ({"spec": spec(account_ref="xm-demo-b")}, "autre compte"),
        ({"quote": quote(symbol="GBPUSD")}, "autre symbole"),
        ({"spec": spec(symbol="GBPUSD")}, "autre symbole"),
        ({"quote": quote(data_origin=DataOrigin.EXTERNAL_HISTORICAL)}, "autre provenance"),
        ({"spec": spec().model_copy(update={"data_origin": DataOrigin.EXTERNAL_HISTORICAL})}, "autre provenance"),
    ],
)
def test_a_doubtful_quote_gives_nothing(over: dict[str, Any], reason: str) -> None:
    assert reason in refused(facts(**over))


@pytest.mark.parametrize("seconds", [-5, 1])
def test_a_quote_at_the_edge_of_its_age_is_taken(seconds: int) -> None:
    moment = AT + timedelta(seconds=seconds)
    assert proposed(facts(quote=quote(moment), quote_written_at=moment)).created_at == AT


# --- composition ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("over", "field"),
    [
        ({"quote_max_age_seconds": 0}, "quote_max_age_seconds"),
        ({"clock_skew_seconds": -1}, "clock_skew_seconds"),
        ({"intent_lifetime_seconds": 0}, "intent_lifetime_seconds"),
        ({"seconds_between_intents": 0}, "seconds_between_intents"),
        ({"quote_max_age_seconds": True}, "quote_max_age_seconds"),
        ({"quote_max_age_seconds": 2.5}, "quote_max_age_seconds"),
        ({"intent_lifetime_seconds": 61}, "deux intentions vivantes"),
    ],
)
def test_wrong_settings_are_refused(over: dict[str, Any], field: str) -> None:
    with pytest.raises(ValueError, match=field):
        replace(SETTINGS, **over)


def test_the_settings_have_no_default_value() -> None:
    assert [field.name for field in fields(RankSettings) if field.default is not MISSING] == []


@pytest.mark.parametrize("field", ["quote_written_at", "last_intent_at"])
def test_a_moment_without_its_time_zone_is_refused(field: str) -> None:
    with pytest.raises(ValueError, match=field):
        facts(**{field: AT.replace(tzinfo=None)})


def test_real_mode_is_impossible() -> None:
    with pytest.raises(CompositionError, match="réel"):
        IntentContext(ACCOUNT, TradingMode.REAL, DataOrigin.SIMULATED)


def test_the_reference_binds_the_settings_not_the_plan() -> None:
    first = proposed()
    other_rank = proposed(facts(open_ranks=(signed(2),), phase_id="phase-2"))
    slower = proposed(orders=RankOrders(context(), replace(SETTINGS, seconds_between_intents=120)))
    assert other_rank.source == first.source
    assert slower.source.config_sha256 != first.source.config_sha256
    assert slower.source.artifact_sha256 == first.source.artifact_sha256
