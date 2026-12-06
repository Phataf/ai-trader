"""C1 : commandes de gestion signées. Aucun stop ne s'élargit ; aucune action n'augmente l'exposition."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from tests.factories import NOW, command, management, strategy
from traderia.core.contracts import ManagementAction, ManagementIntent, ManagementReason, Side, TradingMode
from traderia.core.ids import order_comment

EMERGENCY = dict(management_intent_id=None, risk_decision_id=None, compliance_decision_id=None)


def test_move_stop_closer_for_a_buy_is_accepted() -> None:
    assert management().new_stop_loss == Decimal("4540.00")


@pytest.mark.parametrize(
    ("side", "current", "new"),
    [
        (Side.BUY, "4530.10", "4520.00"),  # éloigné
        (Side.BUY, "4530.10", "4530.10"),  # inchangé
        (Side.SELL, "4560.00", "4570.00"),  # éloigné
    ],
)
def test_stop_can_never_widen(side: Side, current: str, new: str) -> None:
    with pytest.raises(ValidationError, match="élargir"):
        management(position_side=side, current_stop_loss=Decimal(current), new_stop_loss=Decimal(new))


@given(
    current=st.decimals(min_value=Decimal("1"), max_value=Decimal("10000"), places=2),
    delta=st.decimals(min_value=Decimal("-100"), max_value=Decimal("100"), places=2),
    side=st.sampled_from(Side),
)
def test_property_accepted_move_stop_always_tightens(current: Decimal, delta: Decimal, side: Side) -> None:
    new = current + delta
    if new <= 0:
        return
    try:
        cmd = management(position_side=side, current_stop_loss=current, new_stop_loss=new)
    except ValidationError:
        return
    assert cmd.new_stop_loss is not None
    assert (cmd.new_stop_loss > current) if side is Side.BUY else (cmd.new_stop_loss < current)


def test_move_stop_requires_the_current_stop() -> None:
    with pytest.raises(ValidationError, match="stop courant"):
        management(current_stop_loss=None)


def test_partial_close_must_be_smaller_than_the_position() -> None:
    partial = dict(action=ManagementAction.PARTIAL_CLOSE, new_stop_loss=None)
    assert management(**partial, close_volume_lots=Decimal("0.01")).close_volume_lots == Decimal("0.01")
    with pytest.raises(ValidationError, match="moins que le volume"):
        management(**partial, close_volume_lots=Decimal("0.02"))


def test_close_takes_no_parameter() -> None:
    with pytest.raises(ValidationError, match="new_stop_loss"):
        management(action=ManagementAction.CLOSE)
    assert management(action=ManagementAction.CLOSE, new_stop_loss=None).action is ManagementAction.CLOSE


def test_cancel_pending_targets_an_order_not_a_position() -> None:
    cancel = dict(
        action=ManagementAction.CANCEL_PENDING,
        new_stop_loss=None,
        position_side=None,
        position_volume_lots=None,
        current_stop_loss=None,
    )
    with pytest.raises(ValidationError, match="ordre en attente"):
        management(**cancel)
    assert management(**cancel, position_ticket=None, order_ticket=777).order_ticket == 777


def test_emergency_close_from_kill_switch_needs_its_command_and_only_closes() -> None:
    close = dict(EMERGENCY, reason=ManagementReason.KILL_SWITCH, action=ManagementAction.CLOSE, new_stop_loss=None)
    with pytest.raises(ValidationError, match="kill_switch_command_id"):
        management(**close)
    assert management(**close, kill_switch_command_id=uuid4()).reason is ManagementReason.KILL_SWITCH
    with pytest.raises(ValidationError, match="urgence"):
        management(**EMERGENCY, reason=ManagementReason.MISSING_STOP)


def test_intent_based_management_cites_its_chain_and_others_do_not() -> None:
    with pytest.raises(ValidationError, match="intention"):
        management(risk_decision_id=None)
    with pytest.raises(ValidationError, match="seule une gestion"):
        management(reason=ManagementReason.RISK_ENGINE)


def test_pending_expiry_leads_to_cancellation_only() -> None:
    with pytest.raises(ValidationError, match="annulation"):
        management(**EMERGENCY, reason=ManagementReason.PENDING_EXPIRY)


def test_real_management_is_locked() -> None:
    with pytest.raises(ValidationError, match="REAL_TRADING_AVAILABLE"):
        management(mode=TradingMode.REAL, account_ref="xm-real-test")


def test_management_intent_supports_cancel_pending() -> None:
    base = dict(
        intent_id=uuid4(),
        created_at=NOW,
        expires_at=NOW.replace(minute=40),
        account_ref="xm-demo-a",
        mode=TradingMode.DEMO,
        symbol="XAUUSD",
        source=strategy(),
        rationale="échéance",
    )
    ok = ManagementIntent.model_validate({**base, "action": ManagementAction.CANCEL_PENDING, "order_ticket": 9})
    assert ok.order_ticket == 9
    with pytest.raises(ValidationError):
        ManagementIntent.model_validate({**base, "action": ManagementAction.MOVE_STOP, "position_ticket": 9})


def test_order_and_management_comments_derive_from_the_command_id() -> None:
    with pytest.raises(ValidationError, match="order_comment"):
        command(comment=order_comment(uuid4()))
    with pytest.raises(ValidationError, match="order_comment"):
        management(comment=order_comment(uuid4()))
