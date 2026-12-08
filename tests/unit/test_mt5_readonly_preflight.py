"""Contrôles préalables de la première lecture du compte de démo A, rejoués sur le terminal simulé (décision du
propriétaire du 2026-12-08) : « Le mot de passe investisseur est préférable ; présence d'une entrée ne prouve ni sa
nature ni sa validité. » Une connexion investisseur se reconnaît à ``account_info().trade_allowed`` faux ; des droits
de négociation actifs arrêtent la lecture juste après ``account_info``, avant toute lecture de symbole."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from tests.demo.readonly_preflight import INVESTOR_EVIDENCED, TRADING_RIGHTS_STOP, preflight
from tests.fake_broker_support import LOGIN, PASSWORD, SERVER, account, make_broker
from tests.mt5_support import demo_config, make_adapter
from traderia.mt5.adapter import Mt5Broker

pytestmark = pytest.mark.unit


class Calls:
    def __init__(self) -> None:
        self.ops: list[str] = []

    def __call__[R](self, operation: str, fn: Callable[[], R]) -> R:
        self.ops.append(operation)
        return fn()


def connected(trade_allowed: bool, **changed_after_connect: Any) -> Mt5Broker:
    """Terminal simulé relié, « Algo Trading » coupé (précondition), compte vérifié à la connexion ; puis, comme une
    modification faite à la main dans le terminal, les valeurs ``changed_after_connect`` que relit ``account_info``."""
    fake = make_broker(connect=False, account=account(trade_allowed=trade_allowed), algo_trading_enabled=False)
    adapter, sim, _ = make_adapter(fake)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    sim.account_override.update(changed_after_connect)
    return adapter


def test_active_trading_rights_stop_right_after_account_info() -> None:
    calls = Calls()
    with pytest.raises(AssertionError) as stopped:
        preflight(connected(True), demo_config(), calls)
    assert str(stopped.value).splitlines()[0] == TRADING_RIGHTS_STOP
    assert calls.ops == ["terminal_info", "account_info"]  # aucune position, aucun ordre, aucun symbole lu
    assert str(LOGIN) not in str(stopped.value) and SERVER not in str(stopped.value)  # aucun identifiant


def test_an_investor_connection_is_evidenced_and_the_reading_continues() -> None:
    calls = Calls()
    checked = preflight(connected(False), demo_config(), calls)
    assert checked.account_password_kind == INVESTOR_EVIDENCED
    assert not checked.account.trade_allowed
    assert calls.ops == ["terminal_info", "account_info"]


def test_trading_rights_are_checked_before_the_other_account_stops() -> None:
    with pytest.raises(AssertionError, match="mot de passe maître probable"):
        preflight(connected(True, leverage=500), demo_config(), Calls())  # levier faux aussi


def test_the_existing_stops_still_apply_to_an_investor_connection() -> None:
    with pytest.raises(AssertionError, match="levier"):
        preflight(connected(False, leverage=500), demo_config(), Calls())
    with pytest.raises(AssertionError, match="non démo"):
        preflight(connected(False, trade_mode=2), demo_config(), Calls())
