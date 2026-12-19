"""On an account whose margin mode is not hedging, nothing leaves: neither an entry nor an exit (option (a)).

Netting (raw 0), exchange (raw 1) or an unknown raw value: ``Mt5Broker`` refuses the whole session
(``MARGIN_MODE_NOT_ALLOWED``) and logs ``mt5_account_refused``. On such an account an opposite order above what
remains could reverse the position; the fake broker does not simulate it and XM's behaviour is not qualified, so the
system sends nothing there and the positions stay under their server stop and the guardian. The exposure therefore
never grows. The owner hears of it only through the error log until the alert is relayed at wiring time.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from structlog.testing import capture_logs

from tests.fake_broker_support import FX, LOGIN, MAGIC, PASSWORD, SERVER, account, close, make_broker, market, quote
from tests.mt5_support import make_adapter
from tests.unit.test_exit_repeated_close_unknown import Follow
from tests.unit.test_mt5_repeated_close import HELD, Bench
from traderia.core.contracts import Side
from traderia.core.ports import BrokerDisconnectedError, BrokerOrderType
from traderia.mt5.errors import AccountVerificationError, NotVerifiedError
from traderia.mt5.fake_broker import FakeBroker, LoseResponse

pytestmark = pytest.mark.unit

NOT_HEDGING = pytest.mark.parametrize("raw", [0, 1, 7], ids=["netting", "exchange", "unknown"])


def held_broker(raw: int) -> tuple[FakeBroker, int]:
    broker = make_broker(connect=False, account=account(margin_mode_raw=raw))
    broker.connect(LOGIN, SERVER, PASSWORD)
    quote(broker, "1.08000", "1.08010")
    ticket = broker.inject_position(FX, Side.BUY, HELD, stop_loss=Decimal("1.07500"), magic=MAGIC)
    broker.disconnect()
    return broker, ticket


@NOT_HEDGING
def test_an_account_that_is_not_hedging_sends_neither_an_entry_nor_an_exit(raw: int) -> None:
    broker, ticket = held_broker(raw)
    adapter, _, _ = make_adapter(broker, trading_enabled=True)
    with capture_logs() as logs, pytest.raises(AccountVerificationError, match="MARGIN_MODE_NOT_ALLOWED"):
        adapter.connect(LOGIN, SERVER, PASSWORD)
    sends = broker.send_count
    entry = market(BrokerOrderType.BUY, "0.01", sl="1.07500")
    exit_ = close(ticket, BrokerOrderType.SELL, str(HELD))
    for request in (entry, exit_):
        with pytest.raises((BrokerDisconnectedError, NotVerifiedError)):  # closed session, never verified
            adapter.send(request)
    assert broker.send_count == sends  # no call reached the fake broker
    broker.connect(LOGIN, SERVER, PASSWORD)
    (position,) = broker.positions()
    assert (position.ticket, position.side, position.volume) == (ticket, Side.BUY, HELD)  # untouched, never reversed
    refused_logs = [e for e in logs if e["event"] == "mt5_account_refused"]
    assert refused_logs and "MARGIN_MODE_NOT_ALLOWED" in refused_logs[0]["reasons"]
    assert str(LOGIN) not in repr(logs) and SERVER not in repr(logs)


def test_the_same_bench_on_a_hedging_account_is_verified() -> None:
    """Guard for the test above: only the margin mode differs."""
    broker, _ = held_broker(2)
    adapter, _, _ = make_adapter(broker, trading_enabled=True)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    assert adapter.verified


def test_a_close_reduces_the_risk_on_hedging_and_nothing_leaves_otherwise() -> None:
    """Demonstration, read top to bottom.

    Hedging: a close is sent, its answer is lost; the exit follow-up waits for the reading instead of closing again;
    the position is gone, the exit ends. A partial close whose answer is lost is reconciled, and only the remainder is
    closed. Exposure at each step: 0.05, then 0, never more, never the other side.

    Netting: the same account is refused as a whole; nothing is sent and the position stays as it was, under its
    server stop.
    """
    whole = Follow(Bench())
    whole.issue(lose=LoseResponse())
    assert whole.exposures == [HELD, Decimal(0)]

    part = Follow(Bench(Side.SELL))
    part.issue(part=Decimal("0.03"), lose=LoseResponse())
    part.reconcile()
    part.bench.clock.advance(1)
    part.issue()
    assert part.exposures == [HELD, Decimal("0.02"), Decimal(0)]

    broker, _ = held_broker(0)
    adapter, _, _ = make_adapter(broker, trading_enabled=True)
    with pytest.raises(AccountVerificationError):
        adapter.connect(LOGIN, SERVER, PASSWORD)
    assert broker.send_count == 0
