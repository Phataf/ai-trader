"""Le pas « sortie due » attend un prix prouvé vivant **avant** de signer (``traderia.runtime.exit_sending``).

Signer d'abord, puis voir la préparation refuser, annulerait une commande à chaque passage et espacerait les essais.
"""

from __future__ import annotations

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from tests.unit.test_runtime_exit_sending import HELD, A, Bench
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import BrokerDisconnectedError
from traderia.runtime.exit_sending import SignedExitSender
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit


class Priced:
    def __init__(self, bench: Bench) -> None:
        self.bench = bench
        self.ready = False
        self.error: Exception | None = None
        self.asked: list[str] = []
        bench.sender = SignedExitSender(
            account_ref=A,
            recovery=bench.recovery,
            broker=bench.broker,
            spec=bench.spec,
            issuer=bench.issuer,
            send=bench.send,
            read=bench.read,
            clock=bench.clock,
            price_ready=self.answer,
        )

    def answer(self, symbol: str) -> bool:
        self.asked.append(symbol)
        if self.error is not None:
            raise self.error
        return self.ready


def test_nothing_is_signed_until_the_price_is_proven() -> None:
    bench = Bench()
    priced = Priced(bench)
    assert bench.act() is False
    assert (bench.issuer.calls, bench.sent) == ([], [])
    assert bench.still_due()
    priced.ready = True
    assert bench.act() is True
    assert bench.sent == [bench.issuer.command]
    assert priced.asked == [bench.broker.held[0].symbol] * 2


def test_an_unreadable_price_signs_nothing_and_is_told() -> None:
    bench = Bench()
    Priced(bench).error = BrokerDisconnectedError("coupure")
    with capture_logs() as logs:
        assert bench.act() is False
    assert (bench.issuer.calls, bench.sent) == ([], [])
    (told,) = logs
    assert (told["event"], told["log_level"], told["position_ticket"], told["error_type"]) == (
        "runtime.exit_price_unread",
        "warning",
        HELD,
        "BrokerDisconnectedError",
    )


def test_a_defect_of_the_price_goes_up_to_the_loop() -> None:
    bench = Bench()
    Priced(bench).error = ZeroDivisionError()
    with pytest.raises(ZeroDivisionError):
        bench.act()


def test_no_price_is_read_when_nothing_must_be_signed() -> None:
    waiting = Bench(last=CommandStatus.SENDING)
    priced = Priced(waiting)
    waiting.act()
    unread = Bench(last=CommandStatus.SENDING)
    other = Priced(unread)
    unread.read_error = CommandJournalError("illisible")
    unread.act()
    assert (priced.asked, other.asked) == ([], [])
    assert (waiting.sent, unread.sent) == ([], [])


def test_a_position_already_gone_asks_for_no_price() -> None:
    """L'avis attend la preuve de son absence : rien à signer, donc aucun prix à lire."""
    bench = Bench()
    priced = Priced(bench)
    bench.broker.held = ()
    bench.act()
    assert priced.asked == []
    assert bench.clock.now() > NOW
