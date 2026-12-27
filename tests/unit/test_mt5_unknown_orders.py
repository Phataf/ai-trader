"""Un ordre en attente que le programme ne connaît pas n'efface plus ceux qu'il sait lire.

La liste lève toujours : qui ne connaît pas cette erreur refuse, comme avant. Elle porte les ordres lus, et la cause de
chaque numéro inconnu. L'historique ne change pas.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.fake_broker_support import LOGIN, PASSWORD, SERVER
from tests.mt5_simulator import SimulatedMt5
from tests.mt5_support import make_adapter
from tests.unit.test_mt5_reconcile import order
from traderia.core.ports import BrokerError, BrokerOrder, OrderState
from traderia.mt5.adapter import Mt5Broker, order_from_mt5
from traderia.mt5.errors import UnknownOrder, UnknownOrdersError, UnsupportedBrokerValueError

pytestmark = pytest.mark.unit

OURS, OTHER = 11, 13
STRANGE = 12
MAGIC = 77


def raw(ticket: int, *, magic: int = MAGIC, **changed: int) -> SimpleNamespace:
    found = SimulatedMt5._order(order(ticket, state=OrderState.PLACED, done=False))
    vars(found).update({"magic": magic, **changed})
    return found


class Terminal:
    def __init__(self, patch: pytest.MonkeyPatch) -> None:
        self.adapter: Mt5Broker
        self.adapter, self._sim, _ = make_adapter()
        self.adapter.connect(LOGIN, SERVER, PASSWORD)
        self._patch = patch

    def shows(self, *rows: SimpleNamespace) -> None:
        self._patch.setattr(self._sim, "orders_get", lambda **_: rows)

    def ended(self, *rows: SimpleNamespace) -> None:
        self._patch.setattr(self._sim, "history_orders_get", lambda *_: rows)

    def refused(self, *, magic: int | None = None) -> UnknownOrdersError:
        with pytest.raises(UnknownOrdersError) as caught:
            self.adapter.open_orders(magic=magic)
        return caught.value


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> Terminal:
    return Terminal(monkeypatch)


def tickets(orders: tuple[BrokerOrder, ...]) -> list[int]:
    return [one.ticket for one in orders]


def test_a_list_without_any_unknown_order_is_returned_as_before(terminal: Terminal) -> None:
    terminal.shows(raw(OURS), raw(OTHER))
    assert terminal.adapter.open_orders() == (order_from_mt5(raw(OURS)), order_from_mt5(raw(OTHER)))


@pytest.mark.parametrize(
    ("changed", "why"),
    [
        ({"type": 6}, UnknownOrder.STOP_LIMIT),
        ({"type": 7}, UnknownOrder.STOP_LIMIT),
        ({"type": 8}, UnknownOrder.CLOSE_BY),
        ({"type": 99}, UnknownOrder.OTHER),
        ({"state": 7}, UnknownOrder.CHANGING),
        ({"state": 8}, UnknownOrder.CHANGING),
        ({"state": 9}, UnknownOrder.CHANGING),
        ({"state": 99}, UnknownOrder.OTHER),
        ({"type_time": 99}, UnknownOrder.OTHER),
        ({"type_filling": 99}, UnknownOrder.OTHER),
        ({"type": 6, "state": 9}, UnknownOrder.STOP_LIMIT),
        ({"type": 8, "state": 9}, UnknownOrder.CLOSE_BY),
        ({"type": 6, "type_time": 99}, UnknownOrder.OTHER),
    ],
)
def test_one_unknown_order_keeps_the_others_and_says_why(
    terminal: Terminal, changed: dict[str, int], why: UnknownOrder
) -> None:
    """Plusieurs valeurs inconnues : la cause la moins sûre l'emporte, puis le type sur l'état."""
    terminal.shows(raw(OURS), raw(STRANGE, **changed), raw(OTHER))
    error = terminal.refused()
    assert tickets(error.readable) == [OURS, OTHER]
    assert dict(error.unknown) == {STRANGE: why}


def test_every_unknown_order_is_named(terminal: Terminal) -> None:
    terminal.shows(raw(OURS, state=9), raw(STRANGE, type=6))
    error = terminal.refused()
    assert error.readable == ()
    assert dict(error.unknown) == {OURS: UnknownOrder.CHANGING, STRANGE: UnknownOrder.STOP_LIMIT}


def test_a_filtered_list_still_refuses_an_unknown_order_of_someone_else(terminal: Terminal) -> None:
    """Le filtre ne vaut que pour les ordres rendus : un ordre inconnu compte pour tout le compte."""
    terminal.shows(raw(OURS), raw(STRANGE, magic=0, type=6), raw(OTHER, magic=0))
    error = terminal.refused(magic=MAGIC)
    assert tickets(error.readable) == [OURS]
    assert dict(error.unknown) == {STRANGE: UnknownOrder.STOP_LIMIT}


def test_whoever_does_not_know_this_error_refuses_as_before(terminal: Terminal) -> None:
    terminal.shows(raw(STRANGE, type=6))
    with pytest.raises(UnsupportedBrokerValueError, match=str(STRANGE)) as caught:
        terminal.adapter.open_orders()
    assert isinstance(caught.value, BrokerError)


def test_a_terminal_that_returns_nothing_keeps_its_own_error(
    terminal: Terminal, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(terminal._sim, "orders_get", lambda **_: None)
    with pytest.raises(BrokerError) as caught:
        terminal.adapter.open_orders()
    assert not isinstance(caught.value, UnsupportedBrokerValueError)


def test_the_history_still_refuses_as_a_whole(terminal: Terminal) -> None:
    """Une absence de l'historique est une preuve ailleurs : elle demande sa propre règle."""
    terminal.ended(raw(OURS, state=4, time_done_msc=1), raw(STRANGE, type=6, state=4, time_done_msc=1))
    with pytest.raises(UnsupportedBrokerValueError) as caught:
        terminal.adapter.history_orders(0, 2**33)
    assert not isinstance(caught.value, UnknownOrdersError)
