"""L'ordre proposé pour un rang, jugé par la règle qui fait foi (``entry_verdict``, ADR 0049, amendement 2).

La pièce qui propose et la règle qui juge ne partagent aucun code : ces essais montrent qu'elles s'accordent, et de
combien le prix peut bouger entre les deux. Plan, prix et compte fictifs, provenance SIMULATED."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from tests.acceptance_rank_support import ASK, AT, BID, POINT, SETTINGS, context, facts, quote, spec
from tests.phase_plan_support import plan, rank, recette_mandate
from traderia.control.phase_plan import EntryRequest, EntryVerdict, PhaseCounts, PhaseJournal, entry_verdict
from traderia.core.contracts import RecettePhasePlan, Side
from traderia.strategies.acceptance_rank import RankOrders

pytestmark = pytest.mark.unit

ACCOUNT = "xm-demo-a"  # le compte du plan et du mandat de ``phase_plan_support``
JOURNAL = PhaseJournal(
    phase=PhaseCounts(),
    campaign=PhaseCounts(),
    consumed_ranks=frozenset(),
    phase_loss_usd=Decimal(0),
    campaign_loss_usd=Decimal(0),
    open_positions=0,
    phase_trading_days=1,
    ceilings_posted=frozenset(),
)


def one_open_rank(side: Side, **over: Any) -> RecettePhasePlan:
    return plan(ranks=(rank(1, side=side, **over), rank(2)))


def judged(signed_plan: RecettePhasePlan, *, moved_points: int) -> EntryVerdict:
    """Propose au prix de ``AT``, puis juge le même ordre après un mouvement du prix."""
    first = signed_plan.ranks[0]
    symbol = spec(account_ref=ACCOUNT)
    given = facts(horizon=signed_plan.horizon, open_ranks=(first,), spec=symbol, quote=quote(account_ref=ACCOUNT))
    intent = RankOrders(context(ACCOUNT), SETTINGS).propose(given, now=AT).intent
    assert intent is not None
    reference = (ASK if first.side is Side.BUY else BID) + moved_points * POINT
    request = EntryRequest(
        account_ref=intent.account_ref,
        symbol=intent.symbol,
        side=intent.side,
        order_type=intent.order_type,
        reference_price=reference,
        point=symbol.point,
        stop_loss=intent.stop_loss,
        take_profit=intent.take_profit,
        volume_lots=symbol.volume_min,
        symbol_min_lots=symbol.volume_min,
        stop_loss_usd=Decimal(2),
    )
    return entry_verdict(signed_plan, request, JOURNAL, mandate=recette_mandate(), registered=[signed_plan], now=AT)


@pytest.mark.parametrize("side", [Side.BUY, Side.SELL])
@pytest.mark.parametrize("target", [500, None])
def test_a_still_price_is_admitted(side: Side, target: int | None) -> None:
    verdict = judged(one_open_rank(side, target_distance_points=target), moved_points=0)
    assert (verdict.rank, verdict.refusals) == (1, ())


@pytest.mark.parametrize("side", [Side.BUY, Side.SELL])
@pytest.mark.parametrize(("tolerance", "moved"), [(4, 2), (4, -2), (5, 2), (5, -2), (1, 0)])
def test_a_move_of_half_the_tolerance_is_admitted(side: Side, tolerance: int, moved: int) -> None:
    verdict = judged(one_open_rank(side, distance_tolerance_points=tolerance), moved_points=moved)
    assert (verdict.rank, verdict.refusals) == (1, ())


@pytest.mark.parametrize("side", [Side.BUY, Side.SELL])
@pytest.mark.parametrize(("tolerance", "moved"), [(4, 3), (4, -3), (5, 3), (5, -3), (1, 1), (1, -1)])
def test_one_point_more_is_refused_and_the_rank_stays_free(side: Side, tolerance: int, moved: int) -> None:
    verdict = judged(one_open_rank(side, distance_tolerance_points=tolerance), moved_points=moved)
    assert verdict.rank is None
    assert verdict.refusals == ("aucun rang du plan ne correspond à cette intention",)
    assert verdict.ceilings == frozenset()
