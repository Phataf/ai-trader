"""Un échec passager du calcul de la marge ne fait pas perdre la session.

Ce calcul ne sert qu'aux entrées : une fermeture n'a pas à l'attendre, ni à attendre une reconnexion (ADR 0058, § 5). La
lecture suivante, positions ou compte, juge le terminal. Vrais : l'adaptateur, la lecture vérifiée du compte, la
signature d'une fermeture. Fictif : le paquet MetaTrader5.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from tests.fake_broker_support import FX, LOGIN, PASSWORD, SERVER, make_broker, quote
from tests.mt5_support import make_adapter
from tests.unit.test_runtime_exit_sending import Bench
from traderia.core.contracts.enums import Side
from traderia.core.ports import BrokerOrderType
from traderia.mt5.errors import TRANSIENT_ERRORS, ErrorKind, Mt5Error, Mt5LastError

pytestmark = pytest.mark.unit

FAILED = Mt5LastError.RES_E_INTERNAL_FAIL_RECEIVE
PRICE = Decimal("1.10010")


class Terminal:
    """Une position ouverte, et le calcul de la marge qui échoue une fois."""

    def __init__(self, code: int = FAILED) -> None:
        fake = make_broker(connect=False)
        self.adapter, self.sim, _ = make_adapter(fake)
        self.adapter.connect(LOGIN, SERVER, PASSWORD)
        quote(fake, "1.10000", "1.10010")
        self.ticket = fake.inject_position(FX, Side.BUY, Decimal("0.10"))
        self.epoch = self.adapter.session_epoch
        self.sim.fail_next("order_calc_margin", int(code))

    def margin(self) -> Decimal:
        return self.adapter.calc_margin(BrokerOrderType.BUY, FX, Decimal(1), PRICE)

    @property
    def held(self) -> bool:
        return self.adapter.session_open and self.adapter.verified and self.adapter.session_epoch == self.epoch


@pytest.fixture
def terminal() -> Terminal:
    return Terminal()


@pytest.mark.parametrize("code", sorted(TRANSIENT_ERRORS), ids=lambda code: Mt5LastError(code).name)
def test_the_session_outlives_a_failed_margin(code: int) -> None:
    terminal = Terminal(code)
    with pytest.raises(Mt5Error) as caught:
        terminal.margin()
    assert (caught.value.kind, caught.value.code) == (ErrorKind.TRANSIENT, code)
    assert terminal.held
    assert [one.ticket for one in terminal.adapter.positions()] == [terminal.ticket]
    assert terminal.margin() > 0  # la suivante réussit, sans nouvelle session


def test_the_next_reading_still_finds_a_lost_terminal(terminal: Terminal) -> None:
    with pytest.raises(Mt5Error):
        terminal.margin()
    terminal.sim.fail_next("positions_get", int(FAILED))
    with pytest.raises(Mt5Error):
        terminal.adapter.positions()
    assert not terminal.adapter.session_open


def test_a_close_leaves_after_the_failed_margin(terminal: Terminal, monkeypatch: pytest.MonkeyPatch) -> None:
    """La fermeture relit ses positions par la même session : perdue, elle la retiendrait."""
    bench = Bench()
    known = bench.broker.positions

    def by_the_terminal(**filters: Any) -> Any:
        terminal.adapter.positions()
        return known(**filters)

    monkeypatch.setattr(bench.broker, "positions", by_the_terminal)
    with pytest.raises(Mt5Error):
        terminal.margin()
    assert bench.act() is True
    assert bench.sent == [bench.issuer.command] and terminal.held
