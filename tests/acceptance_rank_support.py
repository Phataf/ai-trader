"""Faits fictifs pour la pièce qui propose l'ordre d'un rang signé : aucune valeur n'est celle d'un plan ou d'un compte.

Provenance ``SIMULATED`` partout. Rien n'ouvre de base, de terminal ni de plan signé.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from tests.factories import symbol_spec
from tests.phase_plan_support import START, rank
from traderia.core.contracts import DataOrigin, RecetteRank, StrategyHorizon, SymbolSpec, Tick, TradingMode
from traderia.strategies.acceptance_rank import RankFacts, RankSettings
from traderia.strategies.composition import IntentContext

ACCOUNT = "xm-demo-r"
SYMBOL = "EURUSD"
POINT = Decimal("0.00001")
BID, ASK = Decimal("1.09990"), Decimal("1.10000")
OPENS = START + timedelta(hours=1)  # fenêtre du rang 1 de ``phase_plan_support``
CLOSES = OPENS + timedelta(minutes=30)
AT = OPENS + timedelta(minutes=10)
SETTINGS = RankSettings(
    quote_max_age_seconds=5, clock_skew_seconds=1, intent_lifetime_seconds=30, seconds_between_intents=60
)


def context(account_ref: str = ACCOUNT) -> IntentContext:
    return IntentContext(account_ref, TradingMode.DEMO, DataOrigin.SIMULATED)


def signed(number: int = 1, **over: Any) -> RecetteRank:
    """Rang ouvert de 01:00 à 01:30 après ``START`` : stop 50 points, objectif 500, tolérance 5."""
    window: dict[str, Any] = dict(window_start=OPENS, window_end=CLOSES)
    return RecetteRank.model_validate(rank(number, **{**window, **over}))


def spec(**over: Any) -> SymbolSpec:
    base: dict[str, Any] = dict(account_ref=ACCOUNT, symbol=SYMBOL, digits=5, point=POINT, tick_size=POINT)
    base.update(over)
    return symbol_spec(**base)


def quote(at: datetime = AT, **over: Any) -> Tick:
    base: dict[str, Any] = dict(
        account_ref=ACCOUNT,
        symbol=SYMBOL,
        time_msc=int(at.timestamp() * 1000),
        time_utc=at,
        bid=BID,
        ask=ASK,
        flags=0,
        data_origin=DataOrigin.SIMULATED,
    )
    base.update(over)
    return Tick.model_validate(base)


def facts(at: datetime = AT, **over: Any) -> RankFacts:
    """Un seul rang ouvert, un prix frais, un compte libre, aucune intention avant."""
    base: dict[str, Any] = dict(
        campaign_id="recette-a",
        phase_id="phase-1",
        horizon=StrategyHorizon.SCALP,
        open_ranks=(signed(),),
        spec=spec(),
        quote=quote(at),
        quote_written_at=at,
        account_busy=False,
        last_intent_at=None,
    )
    base.update(over)
    return RankFacts(**base)
