"""Notre fermeture arrive juste après celle d'un autre : le gardien, ou le stop du courtier.

Le courtier répond « position déjà fermée ». Ce code ne prouve pas que rien n'a été exécuté : l'issue est inconnue. Ces
essais fixent la règle d'aujourd'hui, sur le vrai ``XmOutcomes`` et le ``FakeBroker`` : la relecture ne règle jamais
cette commande, elle ne renvoie rien, et le registre retient les entrées. L'ADR 0048 (amendement 2, partie B) prévoit
une levée sur preuve, qui n'est pas codée ; même alors, la commande restera ``UNKNOWN``.

Résultat ``SIMULATED``. Si XM garde la demande refusée dans son historique, avec notre commentaire, la relecture
pourrait conclure : à mesurer avec ``H-XM-CLOSE-BY-TICKET``.
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum

import pytest

from tests.factories import management
from tests.fake_broker_support import FX, close, make_broker, quote
from tests.mt5_support import AuditTrail
from tests.unit.test_mt5_xm_settling import Bench
from traderia.control.proof_schedule import ProofSchedule
from traderia.core.contracts.enums import CommandStatus, ManagementAction, Side
from traderia.core.ports import BrokerOrderType, BrokerRequest, SendOutcome, TradeRetcode
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.reconcile import OutstandingBook, ReconcileResult, ReconcileStatus
from traderia.mt5.xm_settling import XmOutcomes

pytestmark = pytest.mark.unit

LOTS, STOP, OURS, GUARDIAN = Decimal("0.02"), Decimal("1.09000"), 101, 990001
HOUR = 3600


class Other(StrEnum):
    """Qui a fermé avant nous."""

    GUARDIAN = "le gardien"
    STOP = "le stop du courtier"


class Late(Bench):
    """Une fermeture signée sur une position ouverte, que l'autre ferme avant notre appel."""

    def __init__(self, other: Other) -> None:
        super().__init__()
        self.broker: FakeBroker = make_broker(self.clock)
        quote(self.broker, "1.10000", "1.10010")
        ticket = self.broker.inject_position(FX, Side.BUY, LOTS, stop_loss=STOP, magic=OURS)
        self.close = management(
            action=ManagementAction.CLOSE,
            symbol=FX,
            position_ticket=ticket,
            position_volume_lots=LOTS,
            current_stop_loss=STOP,
            new_stop_loss=None,
        )
        self.commands[self.close.command_id] = self.close
        self.clock.advance(1)
        if other is Other.GUARDIAN:
            assert self.broker.send(self.request(magic=GUARDIAN, comment="tia-guardian")).executed
        else:
            quote(self.broker, "1.08990", "1.09000")
        assert self.broker.positions() == ()
        self.start()

    def start(self) -> None:
        """Un programme qui démarre : registre et relecture neufs. Le journal et le courtier restent."""
        self.book = OutstandingBook(AuditTrail())
        self.outcomes = XmOutcomes(
            account_ref=self.outcomes.account_ref,
            unsettled=self.outcomes.unsettled,
            status=self.outcomes.status,
            command=self.outcomes.command,
            query=self.outcomes.query,
            settle=self.outcomes.settle,
            broker=self.broker,
            outstanding=self.book,
            schedule=ProofSchedule(lambda: self.now),
            clock=self.clock,
        )

    def request(self, *, magic: int, comment: str) -> BrokerRequest:
        ticket = self.close.position_ticket
        assert ticket is not None
        return close(ticket, BrokerOrderType.SELL, str(LOTS), magic=magic, comment=comment)

    def send(self) -> SendOutcome:
        """Notre appel, puis ce que le répartiteur en écrirait."""
        answer = self.broker.send(self.request(magic=self.close.magic, comment=self.close.comment))
        assert answer.known_retcode is TradeRetcode.POSITION_CLOSED
        self.states[self.close.command_id] = CommandStatus.UNKNOWN
        return answer.outcome


@pytest.mark.parametrize(
    ("other", "read"), [(Other.GUARDIAN, ReconcileStatus.NO_TRACE), (Other.STOP, ReconcileStatus.PROBABLE)]
)
def test_our_close_stays_unknown_and_nothing_is_sent_again(other: Other, read: ReconcileStatus) -> None:
    late = Late(other)
    assert late.send() is SendOutcome.UNKNOWN
    sent = late.broker.send_count
    late.passes(HOUR)
    assert late.states[late.close.command_id] is CommandStatus.UNKNOWN and late.settled == []
    assert late.book.blocking  # les entrées du compte attendent
    (kept,) = late.book.entries()
    assert isinstance(kept.last, ReconcileResult) and kept.last.status is read
    assert late.broker.send_count == sent  # rien ne repart
    assert late.broker.positions() == () and late.broker.open_orders() == ()  # ni position inverse, ni ordre


@pytest.mark.parametrize("other", Other)
def test_a_restart_changes_nothing(other: Other) -> None:
    """Le registre se perd avec le programme ; le journal garde la commande, et la même question se repose."""
    late = Late(other)
    late.send()
    late.passes(60)
    sent = late.broker.send_count
    late.start()
    late.passes(60)
    assert late.states[late.close.command_id] is CommandStatus.UNKNOWN and late.book.blocking
    assert late.broker.send_count == sent
