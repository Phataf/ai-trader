"""Contrôles préalables de la première lecture du compte de démo A, rejoués sur le terminal simulé (décision du
propriétaire du 2026-12-08) : « Le mot de passe investisseur est préférable ; présence d'une entrée ne prouve ni sa
nature ni sa validité. » Deux faits distincts : (a) la capacité constatée, ``account_info().trade_allowed`` faux, soit
des droits de négociation inactifs ; (b) le mode d'authentification, que l'API MT5 ne prouve pas : déclaré par le
propriétaire. Des droits inactifs ne prouvent jamais un mot de passe investisseur. Des droits de négociation actifs
arrêtent la lecture juste après ``account_info``, avant toute lecture de symbole."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from tests.demo import readonly_preflight
from tests.demo.readonly_preflight import (
    AUTHENTICATION_NOT_PROVEN,
    TRADING_RIGHTS_INACTIVE,
    TRADING_RIGHTS_STOP,
    Preflight,
    preflight,
)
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


def test_inactive_rights_are_observed_and_the_authentication_mode_is_not_claimed() -> None:
    calls = Calls()
    checked = preflight(connected(False), demo_config(), calls)
    assert checked.trading_capacity == TRADING_RIGHTS_INACTIVE == "droits de négociation inactifs constatés"
    assert checked.authentication_mode == AUTHENTICATION_NOT_PROVEN
    assert AUTHENTICATION_NOT_PROVEN == "non prouvé par l'API, déclaré par le propriétaire"
    assert not checked.account.trade_allowed
    assert calls.ops == ["terminal_info", "account_info"]


def test_no_field_or_message_claims_proof_of_an_investor_password() -> None:
    assert not hasattr(readonly_preflight, "INVESTOR_EVIDENCED")
    checked = preflight(connected(False), demo_config(), Calls())
    names = [f for f in Preflight.__dataclass_fields__]
    messages = [v for k, v in vars(readonly_preflight).items() if isinstance(v, str) and not k.startswith("__")]
    values = [checked.trading_capacity, checked.authentication_mode]
    for text in (*names, *messages, *values):
        lowered = text.lower()
        assert "investor" not in lowered, text
        assert "investisseur" not in lowered, text
        assert "evidenc" not in lowered, text


def test_trading_rights_are_checked_before_the_other_account_stops() -> None:
    with pytest.raises(AssertionError, match="mot de passe maître probable"):
        preflight(connected(True, leverage=500), demo_config(), Calls())  # levier faux aussi


def test_the_existing_stops_still_apply_when_trading_rights_are_inactive() -> None:
    with pytest.raises(AssertionError, match="levier"):
        preflight(connected(False, leverage=500), demo_config(), Calls())
    with pytest.raises(AssertionError, match="non démo"):
        preflight(connected(False, trade_mode=2), demo_config(), Calls())
