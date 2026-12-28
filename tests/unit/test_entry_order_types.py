"""Entrées qui ne partent pas au marché : chaque service les refuse sous son propre code, sans les juger.

Le service XM ne sait relire que l'issue d'une entrée au marché. Une autre, sans réponse, garderait les entrées fermées
sans fin, et son ordre pourrait s'exécuter bien plus tard.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest

from tests.factories import NOW, intent
from traderia.control_service.outcomes import Judgement, JudgementLog, NotJudged, NotJudgedCode
from traderia.control_service.simulated_entries import MarketEntriesOnly
from traderia.core.contracts import OrderType, TradeIntent

pytestmark = pytest.mark.unit

HANDLED = NotJudgedCode.ORDER_TYPE_NOT_HANDLED
RESTING = [kind for kind in OrderType if kind is not OrderType.MARKET]


def wanted(order_type: OrderType) -> TradeIntent:
    facts: dict[str, Any] = {"order_type": order_type}
    if order_type is not OrderType.MARKET:
        facts |= {"entry_price": Decimal("4550.00"), "pending_expires_at": NOW + timedelta(hours=1)}
    return intent(**facts)


class Desk:
    """Un juge qui répond toujours la même chose, et le service XM devant lui."""

    def __init__(self) -> None:
        self.log = JudgementLog()
        self.seen: list[TradeIntent] = []
        self.judge = MarketEntriesOnly(self._answer, self.log, HANDLED).judge

    def _answer(self, asked: TradeIntent) -> Judgement:
        self.seen.append(asked)
        return NotJudged(asked.account_ref, asked.intent_id, NotJudgedCode.MANDATE_MISSING)


def test_there_are_other_kinds_of_entries() -> None:
    assert RESTING  # sinon l'essai suivant ne prouve rien


@pytest.mark.parametrize("order_type", RESTING)
def test_an_entry_that_would_rest_is_refused_under_the_code_of_the_service(order_type: OrderType) -> None:
    desk, asked = Desk(), wanted(order_type)
    assert desk.judge(asked) == NotJudged(asked.account_ref, asked.intent_id, HANDLED)
    assert desk.seen == []
    assert dict(desk.log.not_judged) == {(HANDLED, None): 1}


def test_a_market_entry_goes_to_the_judge() -> None:
    desk, asked = Desk(), wanted(OrderType.MARKET)
    answer = desk.judge(asked)
    assert desk.seen == [asked]
    assert isinstance(answer, NotJudged) and answer.code is NotJudgedCode.MANDATE_MISSING
    assert HANDLED not in {code for code, _ in desk.log.not_judged}
