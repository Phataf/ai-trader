"""Un échec passager de la liste des ordres en attente ne fait plus perdre la session.

Une fermeture n'a pas besoin de cette liste (ADR 0058, § 5, point 9). La lecture suivante juge le terminal. Vrais :
l'adaptateur, la lecture du compte, la signature d'une fermeture. Fictif : le paquet MetaTrader5.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from tests.factories import NOW
from tests.fake_broker_support import FX, LOGIN, PASSWORD, SERVER, make_broker, quote
from tests.mt5_support import ACCOUNT_REF, make_adapter
from tests.unit.test_runtime_exit_sending import Bench
from traderia.core.contracts.enums import Side
from traderia.core.ports import FixedClock
from traderia.mt5.errors import TRANSIENT_ERRORS, ErrorKind, Mt5Error, Mt5LastError
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_reading import AccountReader, UnprovenListError

pytestmark = pytest.mark.unit

FAILED = Mt5LastError.RES_E_INTERNAL_FAIL_RECEIVE


class Terminal:
    """Une position ouverte, et la liste des ordres qui échoue une fois."""

    def __init__(self, code: int = FAILED) -> None:
        fake = make_broker(connect=False)
        self.adapter, self.sim, _ = make_adapter(fake)
        self.adapter.connect(LOGIN, SERVER, PASSWORD)
        quote(fake, "1.10000", "1.10010")
        self.ticket = fake.inject_position(FX, Side.BUY, Decimal("0.10"))
        self.epoch = self.adapter.session_epoch
        self.sim.fail_next("orders_get", int(code))
        self.reader = AccountReader(
            self.adapter,
            account_ref=ACCOUNT_REF,
            lease=lambda: 1,
            entries=tuple,
            clock=FixedClock(NOW),
            monotonic=lambda: 1000.0,
            failures=XmFailures(account_ref=ACCOUNT_REF, lease_taken=lambda: False),
        )

    @property
    def held(self) -> bool:
        return self.adapter.session_open and self.adapter.verified and self.adapter.session_epoch == self.epoch


@pytest.fixture
def terminal() -> Terminal:
    return Terminal()


@pytest.mark.parametrize("code", sorted(TRANSIENT_ERRORS), ids=lambda code: Mt5LastError(code).name)
def test_the_session_outlives_a_failed_list(code: int) -> None:
    terminal = Terminal(code)
    with pytest.raises(Mt5Error) as caught:
        terminal.adapter.open_orders()
    assert (caught.value.kind, caught.value.code) == (ErrorKind.TRANSIENT, code)
    assert terminal.held
    assert [one.ticket for one in terminal.adapter.positions()] == [terminal.ticket]


def test_the_next_reading_still_finds_a_lost_terminal(terminal: Terminal) -> None:
    with pytest.raises(Mt5Error):
        terminal.adapter.open_orders()
    terminal.sim.fail_next("positions_get", int(FAILED))
    with pytest.raises(Mt5Error):
        terminal.adapter.positions()
    assert not terminal.adapter.session_open


def test_the_account_is_read_and_attested_without_the_list(terminal: Terminal) -> None:
    found = terminal.reader.read()
    assert [one.ticket for one in found.positions] == [terminal.ticket]
    assert isinstance(found.orders_error, Mt5Error) and found.orders_missing
    assert terminal.held


def test_the_account_is_not_read_when_the_terminal_is_lost_right_after(terminal: Terminal) -> None:
    terminal.sim.fail_next("account_info", int(FAILED))
    with pytest.raises(UnprovenListError):
        terminal.reader.read()
    assert not terminal.adapter.session_open


def test_another_account_in_the_terminal_is_still_found_out(terminal: Terminal) -> None:
    """La session n'est plus vérifiée de nouveau après cet échec : l'attestation de chaque lecture y suffit."""
    terminal.sim.account_override["login"] = LOGIN + 1
    with pytest.raises(UnprovenListError):
        terminal.reader.read()
    assert not terminal.adapter.session_open


def test_a_close_leaves_after_the_failed_list(terminal: Terminal, monkeypatch: pytest.MonkeyPatch) -> None:
    bench = Bench()
    monkeypatch.setattr(bench.broker, "open_orders", terminal.adapter.open_orders)
    assert bench.act() is True
    assert bench.sent == [bench.issuer.command] and terminal.held
