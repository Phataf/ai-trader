"""Les entrées refusées sans jugement sur un compte XM : prix en pause, prix que rien ne borne."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from typing import cast

import pytest

from tests.factories import NOW, intent, symbol_spec
from tests.unit.test_compliance_rules import risk
from tests.unit.test_control_commands import compliance
from traderia.control_service.outcomes import Judged, Judgement, JudgementLog, NotJudged, NotJudgedCode, ReadPiece
from traderia.control_service.xm_entry_refusals import BoundedEntriesOnly, PricedEntriesOnly
from traderia.core.contracts import SymbolSpec, TradeIntent
from traderia.core.contracts.enums import ExecutionMode, OrderType
from traderia.core.contracts.market import EXECUTION_MODE_BY_RAW

pytestmark = pytest.mark.unit

A = "xm-demo-a"
CODE, UNREAD = NotJudgedCode.PRICE_NOT_BOUNDED, NotJudgedCode.READ_FAILED
BOUNDED = {ExecutionMode.INSTANT, ExecutionMode.REQUEST}
UNLISTED = 9  # une valeur que MetaTrader ne documente pas


def spec_in(raw: int) -> SymbolSpec:
    mode = EXECUTION_MODE_BY_RAW.get(raw, ExecutionMode.UNKNOWN)
    return symbol_spec(execution_mode_raw=raw, execution_mode=mode)


class Judge:
    """Accepte tout, et compte ce qu'on lui demande."""

    def __init__(self) -> None:
        self.asked: list[TradeIntent] = []

    def __call__(self, wanted: TradeIntent) -> Judgement:
        self.asked.append(wanted)
        return Judged(A, risk(wanted.intent_id), compliance(wanted.intent_id))


def bounded(spec: Callable[[str], SymbolSpec | None]) -> tuple[BoundedEntriesOnly, Judge, JudgementLog]:
    judge, log = Judge(), JudgementLog()
    return BoundedEntriesOnly(judge, log, spec=spec), judge, log


def paused_when(answer: bool) -> tuple[PricedEntriesOnly, Judge, JudgementLog]:
    judge, log = Judge(), JudgementLog()
    return PricedEntriesOnly(judge, log, paused=lambda _symbol: answer), judge, log


def refused(judgement: Judgement) -> tuple[NotJudgedCode, object]:
    assert isinstance(judgement, NotJudged)
    return judgement.code, judgement.cause


@pytest.mark.parametrize("raw", sorted({*EXECUTION_MODE_BY_RAW, UNLISTED}))
def test_only_a_bounded_mode_reaches_the_judge(raw: int) -> None:
    layer, judge, log = bounded(lambda _symbol: spec_in(raw))
    wanted = intent()
    answer = layer.judge(wanted)
    if spec_in(raw).execution_mode in BOUNDED:
        assert isinstance(answer, Judged) and judge.asked == [wanted]
        assert not log.not_judged  # le juge compte ses propres réponses
        return
    assert refused(answer) == (CODE, None) and judge.asked == []
    assert dict(log.not_judged) == {(CODE, None): 1}


def test_the_mode_is_read_for_the_symbol_of_the_intent() -> None:
    asked: list[str] = []

    def spec(symbol: str) -> SymbolSpec:
        asked.append(symbol)
        return spec_in(1)

    layer, _, _ = bounded(spec)
    layer.judge(wanted := intent())
    assert asked == [wanted.symbol]


def test_unread_characteristics_refuse_as_a_missing_reading() -> None:
    layer, judge, log = bounded(lambda _symbol: None)
    assert refused(layer.judge(intent())) == (UNREAD, ReadPiece.BROKER)
    assert judge.asked == [] and dict(log.not_judged) == {(UNREAD, ReadPiece.BROKER): 1}


def test_a_limit_entry_is_refused_even_in_a_bounded_mode() -> None:
    """La règle de l'ADR 0050 entière, pas le mode seul : ``MarketEntriesOnly`` peut disparaître un jour."""
    layer, judge, _ = bounded(lambda _symbol: spec_in(1))
    limit = intent(
        order_type=OrderType.LIMIT, entry_price=Decimal("4550.00"), pending_expires_at=NOW + timedelta(hours=1)
    )
    assert refused(layer.judge(limit)) == (CODE, None) and judge.asked == []


def test_a_paused_price_refuses_the_entry() -> None:
    layer, judge, log = paused_when(True)
    assert refused(layer.judge(intent())) == (UNREAD, ReadPiece.BROKER)
    assert judge.asked == [] and dict(log.not_judged) == {(UNREAD, ReadPiece.BROKER): 1}


def test_a_live_price_leaves_the_judgement_as_it_is() -> None:
    layer, judge, log = paused_when(False)
    wanted = intent()
    answer = cast(Judged, layer.judge(wanted))
    assert answer.risk.intent_id == wanted.intent_id and judge.asked == [wanted] and not log.not_judged
