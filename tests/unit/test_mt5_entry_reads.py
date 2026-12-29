"""Le bloc des lectures faites pour une entrée : leur échec passager ne coûte jamais la session (ADR 0058, § 5).

La passe des faits lit l'historique du compte, le symbole, son prix et sa marge **pour les seules entrées**. Raté, un de
ces appels refuse l'entrée ; il ne fait pas attendre une fermeture derrière une reconnexion.

- Le premier échec passager arrête le bloc : les lectures d'entrée suivantes échouent sans appeler le terminal. Un
  terminal figé ne fait donc attendre qu'une fois.
- Positions, compte et terminal jugent le terminal : leur échec déclare la session perdue, même dans le bloc.
- Hors du bloc, et dans celui d'une sortie, rien ne change.

Vrais : l'adaptateur, son quota, la signature d'une fermeture. Fictif : le paquet MetaTrader5.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest

from tests.control_path_support import RING
from tests.fake_broker_support import FX, LOGIN, PASSWORD, SERVER, make_broker, quote
from tests.mt5_support import make_adapter
from tests.unit.test_mt5_exit_reads import Spy, holding
from tests.unit.test_runtime_exit_sending import Bench
from traderia.core.contracts.enums import Side
from traderia.core.ports import BrokerDisconnectedError, BrokerOrderType, BrokerSymbolError
from traderia.mt5.adapter import ExitReadsError, Mt5Broker
from traderia.mt5.errors import ErrorKind, Mt5Error, Mt5LastError

pytestmark = pytest.mark.unit

FAILED = Mt5LastError.RES_E_INTERNAL_FAIL_RECEIVE
Read = Callable[[Mt5Broker], object]

FOR_AN_ENTRY: dict[str, Read] = {
    "history_deals_get": lambda adapter: adapter.history_deals(0, 2**33),
    "symbol_info": lambda adapter: adapter.symbol_info(FX),
    "symbol_info_tick": lambda adapter: adapter.last_tick(FX),
    "order_calc_margin": lambda adapter: adapter.calc_margin(BrokerOrderType.BUY, FX, Decimal(1), Decimal("1.10010")),
}
JUDGES: dict[str, Read] = {
    "positions_get": lambda adapter: adapter.positions(),
    "account_info": lambda adapter: adapter.account_info(),
    "terminal_info": lambda adapter: adapter.terminal_info(),
}
SHARED = ["history_deals_get", "symbol_info", "symbol_info_tick"]
"""Celles que les sorties emploient aussi. La marge, elle, ne sert jamais une sortie."""


class Terminal:
    def __init__(self) -> None:
        fake = make_broker(connect=False)
        self.adapter, self.sim, self.time = make_adapter(fake)
        self.adapter.connect(LOGIN, SERVER, PASSWORD)
        quote(fake, "1.10000", "1.10010")
        self.ticket = fake.inject_position(FX, Side.BUY, Decimal("0.10"))
        self.epoch = self.adapter.session_epoch

    def fails(self, function: str, code: int = FAILED) -> None:
        self.sim.fail_next(function, int(code))

    @property
    def held(self) -> bool:
        return self.adapter.session_open and self.adapter.verified and self.adapter.session_epoch == self.epoch


@pytest.fixture
def terminal() -> Terminal:
    return Terminal()


# --- dans le bloc -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", FOR_AN_ENTRY)
def test_a_failed_read_for_an_entry_keeps_the_session(name: str, terminal: Terminal) -> None:
    terminal.fails(name)
    with terminal.adapter.entry_reads(), pytest.raises(Mt5Error) as caught:
        FOR_AN_ENTRY[name](terminal.adapter)
    assert (caught.value.kind, caught.value.code) == (ErrorKind.TRANSIENT, FAILED)
    assert terminal.held
    assert [one.ticket for one in terminal.adapter.positions()] == [terminal.ticket]


@pytest.mark.parametrize("first", FOR_AN_ENTRY)
def test_the_next_reads_of_the_block_fail_without_calling_the_terminal(first: str, terminal: Terminal) -> None:
    spy = Spy(terminal.adapter._limiter)
    terminal.fails(first)
    with terminal.adapter.entry_reads():
        with pytest.raises(Mt5Error):
            FOR_AN_ENTRY[first](terminal.adapter)
        called, taken = list(terminal.sim.calls), list(spy.taken)
        for read in FOR_AN_ENTRY.values():
            with pytest.raises(Mt5Error) as caught:
                read(terminal.adapter)
            assert (caught.value.kind, caught.value.code) == (ErrorKind.TRANSIENT, FAILED)
    assert (terminal.sim.calls, spy.taken) == (called, taken)  # ni appel, ni place de quota
    assert terminal.held


def test_the_next_block_asks_again(terminal: Terminal) -> None:
    terminal.fails("symbol_info")
    with terminal.adapter.entry_reads(), pytest.raises(Mt5Error):
        terminal.adapter.symbol_info(FX)
    with terminal.adapter.entry_reads():
        for read in FOR_AN_ENTRY.values():
            read(terminal.adapter)
    assert terminal.held


def test_a_refusal_that_would_last_does_not_stop_the_block(terminal: Terminal) -> None:
    """Symbole inconnu : le terminal a répondu. Les autres lectures restent possibles."""
    with terminal.adapter.entry_reads():
        with pytest.raises(BrokerSymbolError):
            terminal.adapter.symbol_info("INCONNU")
        assert terminal.adapter.last_tick(FX).bid == Decimal("1.10000")
    assert terminal.held


@pytest.mark.parametrize("name", JUDGES)
def test_what_judges_the_terminal_still_loses_the_session_in_the_block(name: str, terminal: Terminal) -> None:
    terminal.fails(name)
    with terminal.adapter.entry_reads():
        with pytest.raises(Mt5Error):
            JUDGES[name](terminal.adapter)
        assert not terminal.adapter.session_open
        with pytest.raises(BrokerDisconnectedError):
            terminal.adapter.last_tick(FX)


@pytest.mark.parametrize("name", JUDGES)
def test_what_judges_the_terminal_is_still_asked_after_a_failed_read(name: str, terminal: Terminal) -> None:
    """Le bloc arrêté ne cache pas un terminal perdu : positions et compte l'appellent toujours."""
    terminal.fails("symbol_info")
    terminal.fails(name)
    with terminal.adapter.entry_reads():
        with pytest.raises(Mt5Error):
            terminal.adapter.symbol_info(FX)
        with pytest.raises(Mt5Error):
            JUDGES[name](terminal.adapter)
    assert terminal.sim.calls[-1] == name and not terminal.adapter.session_open


# --- hors du bloc -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", SHARED)
def test_outside_the_block_the_loss_is_said(name: str, terminal: Terminal) -> None:
    with terminal.adapter.entry_reads():
        pass
    terminal.fails(name)
    with pytest.raises(Mt5Error):
        FOR_AN_ENTRY[name](terminal.adapter)
    assert not terminal.adapter.session_open


@pytest.mark.parametrize("name", SHARED)
def test_the_same_read_made_for_a_close_says_the_loss(name: str, terminal: Terminal) -> None:
    path = holding()
    (held,) = path.broker.positions()
    terminal.fails(name)
    with terminal.adapter.exit_reads(path.closing(held), RING), pytest.raises(Mt5Error):
        FOR_AN_ENTRY[name](terminal.adapter)
    assert not terminal.adapter.session_open


def test_the_block_ends_after_an_exception(terminal: Terminal) -> None:
    with pytest.raises(LookupError), terminal.adapter.entry_reads():
        raise LookupError("panne")
    terminal.fails("symbol_info")
    with pytest.raises(Mt5Error):
        terminal.adapter.symbol_info(FX)
    assert not terminal.adapter.session_open


def test_neither_block_opens_inside_the_other(terminal: Terminal) -> None:
    path = holding()
    (held,) = path.broker.positions()
    close = path.closing(held)
    adapter = terminal.adapter
    with adapter.entry_reads(), pytest.raises(ExitReadsError), adapter.exit_reads(close, RING):
        pytest.fail("bloc d'une sortie ouvert pendant la lecture d'une entrée")
    with adapter.exit_reads(close, RING), pytest.raises(ExitReadsError), adapter.entry_reads():
        pytest.fail("bloc d'une entrée ouvert pendant une sortie")
    with adapter.entry_reads(), pytest.raises(ExitReadsError), adapter.entry_reads():
        pytest.fail("bloc d'une entrée ouvert deux fois")
    with adapter.exit_reads(close, RING):  # chaque refus a rendu la main
        pass


# --- une fermeture ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", FOR_AN_ENTRY)
def test_a_close_leaves_after_the_failed_read(name: str, terminal: Terminal, monkeypatch: pytest.MonkeyPatch) -> None:
    """La fermeture relit ses positions par la même session : perdue, elle la retiendrait."""
    bench = Bench()
    known = bench.broker.positions

    def by_the_terminal(**filters: Any) -> Any:
        terminal.adapter.positions()
        return known(**filters)

    monkeypatch.setattr(bench.broker, "positions", by_the_terminal)
    terminal.fails(name)
    with terminal.adapter.entry_reads(), pytest.raises(Mt5Error):
        FOR_AN_ENTRY[name](terminal.adapter)
    assert bench.act() is True
    assert bench.sent == [bench.issuer.command] and terminal.held
