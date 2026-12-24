"""Entrées du service simulé : une seule stratégie déclarée, et des ouvertures au marché seulement.

La règle « au marché seulement » protège l'arrêt : aucune annulation signée d'un ordre d'ouverture en attente n'est
écrite, donc aucun ne doit pouvoir exister.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest

from tests.factories import NOW, intent, strategy
from tests.simulation_support import KEYS, SESSION, declared
from traderia.control_service.outcomes import Judgement, JudgementLog, NotJudged, NotJudgedCode
from traderia.control_service.simulated_entries import DeclaredStrategy, MarketEntriesOnly
from traderia.core.contracts import DataOrigin, OrderType, StrategyHorizon, TradeIntent

pytestmark = pytest.mark.unit

SOURCE = strategy()
NOT_SIMULATED = (NotJudgedCode.ORDER_TYPE_NOT_SIMULATED, None)


class Judge:
    """Rend un refus reconnaissable, et retient ce qu'il a vu."""

    def __init__(self) -> None:
        self.seen: list[UUID] = []
        self.log = JudgementLog()

    def judge(self, wanted: TradeIntent) -> Judgement:
        self.seen.append(wanted.intent_id)
        answer = NotJudged(wanted.account_ref, wanted.intent_id, NotJudgedCode.MANDATE_MISSING)
        self.log.record(answer)
        return answer


def wanted(order_type: OrderType = OrderType.MARKET) -> TradeIntent:
    facts: dict[str, Any] = {"account_ref": SESSION, "order_type": order_type, "data_origin": DataOrigin.SIMULATED}
    if order_type is not OrderType.MARKET:
        facts |= {"entry_price": Decimal("4550.00"), "pending_expires_at": NOW + timedelta(hours=1)}
    return intent(**facts)


def test_a_market_entry_is_judged_and_the_answer_is_the_judges() -> None:
    judge, asked = Judge(), wanted()
    answer = MarketEntriesOnly(judge.judge, judge.log).judge(asked)
    assert judge.seen == [asked.intent_id]
    assert isinstance(answer, NotJudged)
    assert answer.code is NotJudgedCode.MANDATE_MISSING
    assert NOT_SIMULATED not in judge.log.not_judged


@pytest.mark.parametrize("order_type", [kind for kind in OrderType if kind is not OrderType.MARKET])
def test_an_entry_that_would_rest_is_refused_without_being_judged(order_type: OrderType) -> None:
    judge, asked = Judge(), wanted(order_type)
    answer = MarketEntriesOnly(judge.judge, judge.log).judge(asked)
    assert answer == NotJudged(SESSION, asked.intent_id, NotJudgedCode.ORDER_TYPE_NOT_SIMULATED)
    assert judge.seen == []


def test_the_refusal_is_counted_with_the_judges_own() -> None:
    judge = Judge()
    entries = MarketEntriesOnly(judge.judge, judge.log)
    entries.judge(wanted(OrderType.LIMIT))
    entries.judge(wanted(OrderType.STOP))
    assert judge.log.not_judged[NOT_SIMULATED] == 2


def test_the_status_and_the_horizon_come_from_one_declaration() -> None:
    declaration = declared(SOURCE)
    known = DeclaredStrategy(declaration)
    assert known.verified_status(SOURCE.strategy_id, SOURCE.strategy_version, KEYS) is declaration
    assert known.registered_horizon(SOURCE.strategy_id, SOURCE.strategy_version) is SOURCE.horizon


def test_the_horizon_follows_the_declaration_and_not_the_intent() -> None:
    known = DeclaredStrategy(declared(SOURCE, horizon=StrategyHorizon.SWING))
    assert known.registered_horizon(SOURCE.strategy_id, SOURCE.strategy_version) is StrategyHorizon.SWING


@pytest.mark.parametrize(("strategy_id", "version"), [("autre", None), (None, "9.9.9")])
def test_another_strategy_or_version_has_neither_status_nor_horizon(
    strategy_id: str | None, version: str | None
) -> None:
    known = DeclaredStrategy(declared(SOURCE))
    asked = (strategy_id or SOURCE.strategy_id, version or SOURCE.strategy_version)
    assert known.verified_status(*asked, KEYS) is None
    assert known.registered_horizon(*asked) is None
