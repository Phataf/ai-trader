"""Risque restant sur les positions et les ordres en attente : toute inconnue refuse, rien ne vaut zéro par défaut."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest

from tests.factories import NOW, symbol_spec
from traderia.control.risk.sizing import SizedEntry, SizingRequest, size_entry
from traderia.core.contracts import PositionState, Side
from traderia.cycles.exposure import Exposure, ExposureCode, ExposureUnknownError, open_risk

pytestmark = pytest.mark.unit

D = Decimal
ACCOUNT = "xm-demo-a"
GOLD = symbol_spec()  # 0,01 de mouvement par lot vaut 1 USD
SPECS = {"XAUUSD": GOLD}
FREE = {"XAUUSD": D(0)}


def exposure(**over: Any) -> Exposure:
    base = Exposure(symbol="XAUUSD", side=Side.BUY, volume_lots=D("0.10"), entry=D(2000), stop=D(1990))
    return replace(base, **over)


def risk(*items: Exposure, specs: Any = None, costs: Any = None) -> Decimal:
    return open_risk(
        items, account_ref=ACCOUNT, specs=SPECS if specs is None else specs, costs=FREE if costs is None else costs
    )


def test_nothing_open_is_no_risk() -> None:
    assert risk() == 0


def test_the_loss_at_the_stop_for_both_sides() -> None:
    assert risk(exposure()) == D(100)  # 10,00 = 1000 ticks, 0,10 lot
    assert risk(exposure(side=Side.SELL, stop=D(2010))) == D(100)
    assert risk(exposure(), exposure(volume_lots=D("0.05"))) == D(150)


def test_the_cost_and_the_swap_already_due_are_added() -> None:
    assert risk(exposure(), costs={"XAUUSD": D(7)}) == D("100.7")
    assert risk(exposure(swap=D("-2"))) == D(102)
    assert risk(exposure(swap=D(2))) == D(100)  # un swap encaissé ne réduit rien


def test_a_stop_beyond_the_entry_never_frees_risk_for_another_position() -> None:
    locked = exposure(stop=D(2010))
    assert risk(locked) == 0
    assert risk(locked, exposure()) == D(100)


def test_a_locked_gain_smaller_than_the_cost_still_loses() -> None:
    assert risk(exposure(stop=D("2000.01")), costs={"XAUUSD": D(7)}) == D("0.6")


def refused(code: ExposureCode, *items: Exposure, specs: Any = None, costs: Any = None) -> None:
    with pytest.raises(ExposureUnknownError) as caught:
        risk(*items, specs=specs, costs=costs)
    assert caught.value.code is code


def test_every_unknown_refuses() -> None:
    refused(ExposureCode.NO_STOP, exposure(stop=None))
    refused(ExposureCode.NO_TERMS, exposure(), specs={})
    refused(ExposureCode.NO_TERMS, exposure(), specs={"XAUUSD": symbol_spec(symbol="XAGUSD")})
    refused(ExposureCode.NO_TERMS, exposure(), specs={"XAUUSD": symbol_spec(account_ref="xm-demo-b")})
    refused(ExposureCode.NO_TICK_VALUE, exposure(), specs={"XAUUSD": symbol_spec(tick_value=D(0))})
    refused(ExposureCode.NO_COST, exposure(), costs={})
    refused(ExposureCode.NO_COST, exposure(), costs={"XAUUSD": D(-1)})


def test_one_unknown_among_known_ones_refuses_everything() -> None:
    refused(ExposureCode.NO_STOP, exposure(), exposure(stop=None))


def test_a_position_read_at_the_broker_becomes_an_exposure() -> None:
    read = PositionState(
        position_ticket=7,
        symbol="XAUUSD",
        side=Side.SELL,
        volume_lots=D("0.1"),
        open_price=D(2000),
        stop_loss=D(2010),
        opened_at=NOW,
        magic=1,
        profit=D(3),
        swap=D("-0.5"),
    )
    assert Exposure.of(read) == exposure(side=Side.SELL, stop=D(2010), swap=D("-0.5"))


def test_the_open_risk_of_a_fresh_entry_is_the_amount_the_risk_engine_approved() -> None:
    """Même formule que la taille : sinon le plafond du risque ouvert ne mesurerait pas ce qui a été approuvé."""
    sized = size_entry(
        SizingRequest(
            spec=GOLD,
            side=Side.BUY,
            entry=D(2000),
            stop=D("1993.37"),
            sizing_capital=D(10000),
            trading_capital=D(10000),
            risk_fraction=D("0.02"),
            max_margin_fraction=D("0.5"),
            margin_used=D(0),
            margin_per_lot=D(1000),
            cost_per_lot=D(7),
        )
    )
    assert isinstance(sized, SizedEntry)
    opened = exposure(volume_lots=sized.volume_lots, stop=D("1993.37"))
    assert risk(opened, costs={"XAUUSD": D(7)}) == sized.risk_amount
