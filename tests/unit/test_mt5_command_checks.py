"""Vérification d'une commande avant l'envoi (jalon 1.7.2, AC1-11) : signature, compte, serveur, mode.

La passerelle ne croit ni l'émetteur ni sa base : elle vérifie la signature, compare la commande à la configuration du
terminal, puis compare cette configuration au compte lu dans le terminal. Valeurs fictives, aucun terminal.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest

from tests.dispatch_support import ENTRIES, REDUCTIONS, Command, closing, entry
from tests.factories import HMAC_KEY, HMAC_KEY_ID
from tests.mt5_support import demo_config
from traderia.control.keys import HmacKeyRing
from traderia.core.contracts.enums import TradingMode
from traderia.core.ports import BrokerAccountInfo, BrokerDisconnectedError, BrokerTerminalInfo
from traderia.mt5.command_checks import CommandVerifier

pytestmark = pytest.mark.unit

RING = HmacKeyRing(HMAC_KEY_ID, {HMAC_KEY_ID: HMAC_KEY})
EXPECTED = demo_config(
    account_ref="xm-demo-a", secret_ref="xm-demo-a.password", login=12345678, server="Demo-Server-Test"
)
ACCOUNT = BrokerAccountInfo(
    login=12345678,
    server="Demo-Server-Test",
    currency="USD",
    leverage=100,
    trade_mode_raw=0,
    margin_mode_raw=2,
    balance=Decimal(100),
    equity=Decimal(100),
    margin=Decimal(0),
    free_margin=Decimal(100),
    margin_level_pct=None,
    margin_so_call_pct=Decimal(100),
    margin_so_so_pct=Decimal(50),
    trade_allowed=True,
    trade_expert=True,
    limit_orders=0,
)
ALL = [*ENTRIES, *REDUCTIONS]


class Terminal:
    def __init__(self, *, algo_trading: bool = True, mute: bool = False, **account: Any) -> None:
        self.account = replace(ACCOUNT, **account)
        self.terminal = BrokerTerminalInfo(connected=True, trade_allowed=algo_trading, build=5000)
        self.mute = mute
        self.reads = 0

    def account_info(self) -> BrokerAccountInfo:
        self.reads += 1
        if self.mute:
            raise BrokerDisconnectedError("terminal muet")
        return self.account

    def terminal_info(self) -> BrokerTerminalInfo:
        self.reads += 1
        return self.terminal


def verifier(terminal: Terminal) -> CommandVerifier:
    return CommandVerifier(
        keyring=RING, expected=EXPECTED, account_info=terminal.account_info, terminal_info=terminal.terminal_info
    )


@pytest.mark.parametrize("make", ALL)
def test_a_genuine_command_for_this_account_passes(make: Callable[[], Command]) -> None:
    assert verifier(Terminal())(RING.sign(make())) == ()


# --- signature -------------------------------------------------------------------------------------------------------


def changed_after_signing(command: Command) -> Command:
    return RING.sign(command).model_copy(update={"magic": 102})


def unsigned(command: Command) -> Command:
    return command


def signed_with_another_key(command: Command) -> Command:
    return HmacKeyRing(HMAC_KEY_ID, {HMAC_KEY_ID: b"z" * 32}).sign(command)


def signed_with_a_retired_key(command: Command) -> Command:
    retired = "order-hmac-2026-01"
    return HmacKeyRing(retired, {retired: HMAC_KEY}).sign(command.model_copy(update={"key_id": retired}))


@pytest.mark.parametrize("alter", [changed_after_signing, unsigned, signed_with_another_key, signed_with_a_retired_key])
@pytest.mark.parametrize("make", ALL)
def test_a_bad_signature_is_refused_without_reading_the_terminal(
    make: Callable[[], Command], alter: Callable[[Command], Command]
) -> None:
    terminal = Terminal()
    assert verifier(terminal)(alter(make())) == ("SIGNATURE_INVALID",)  # rien d'autre n'est cru ni lu
    assert terminal.reads == 0


# --- compte, serveur, mode -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"account_ref": "xm-demo-b"}, "COMMAND_ACCOUNT_MISMATCH"),
        ({"expected_login": 5}, "COMMAND_LOGIN_MISMATCH"),
        ({"expected_server": "Other-Server"}, "COMMAND_SERVER_MISMATCH"),
        ({"mode": TradingMode.REAL}, "COMMAND_MODE_MISMATCH"),
    ],
)
@pytest.mark.parametrize("make", ALL)
def test_a_signed_command_for_another_target_is_refused(
    make: Callable[[], Command], change: dict[str, Any], reason: str
) -> None:
    # model_copy contourne la validation : la passerelle ne se fie pas à ce que le contrat a pu refuser en amont
    assert reason in verifier(Terminal())(RING.sign(make().model_copy(update=change)))


@pytest.mark.parametrize(
    ("observed", "reason"),
    [
        ({"login": 5}, "ACCOUNT_LOGIN_MISMATCH"),
        ({"server": "Other-Server"}, "ACCOUNT_SERVER_MISMATCH"),
        ({"trade_mode_raw": 2}, "ACCOUNT_REAL_REFUSED"),
        ({"trade_mode_raw": 1}, "ACCOUNT_CONTEST_REFUSED"),
        ({"trade_mode_raw": 77}, "ACCOUNT_MODE_UNKNOWN"),
    ],
)
@pytest.mark.parametrize("make", ALL)
def test_another_account_in_the_terminal_refuses_everything(
    make: Callable[[], Command], observed: dict[str, Any], reason: str
) -> None:
    assert reason in verifier(Terminal(**observed))(RING.sign(make()))


@pytest.mark.parametrize(
    "observed",
    [
        {"leverage": 50},
        {"currency": "EUR"},
        {"margin_mode_raw": 0},
        {"trade_allowed": False},
        {"trade_expert": False},
        {"algo_trading": False},
    ],
)
def test_other_differences_refuse_an_entry_but_never_an_exit(observed: dict[str, Any]) -> None:
    # une sortie sur le bon compte part toujours : si elle est impossible, c'est le serveur qui le dit
    check = verifier(Terminal(**observed))
    assert check(RING.sign(entry())) != ()
    for make in REDUCTIONS:
        assert check(RING.sign(make())) == ()


def test_a_mute_terminal_is_never_a_conforming_account() -> None:
    with pytest.raises(BrokerDisconnectedError):
        verifier(Terminal(mute=True))(RING.sign(closing()))


def test_no_account_number_in_the_reasons() -> None:
    reasons = verifier(Terminal(login=5))(RING.sign(entry().model_copy(update={"expected_login": 6})))
    assert reasons and not any(char.isdigit() for reason in reasons for char in reason)
