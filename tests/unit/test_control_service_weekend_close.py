"""Un week-end entier : la boucle, le carnet des sorties, les deux règles du mandat et la règle de relance, ensemble.

Doubles seulement : le courtier est une liste de tickets, sans signature ni passerelle. Le même parcours sur
``FakeBroker``, avec une vraie commande signée, attend le signataire des sorties. Résultat ``SIMULATED``, qui ne mesure
rien.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from tests.factories import mandate
from traderia.control.absence import PositionsSnapshot
from traderia.control.exit_book import MemoryExitDutyStore
from traderia.control.exits import CommandReading, ExitStep, IssuedExit, PositionsReading, next_step
from traderia.control.risk.rules import RiskSettings
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.loop import (
    DueExit,
    Intake,
    LoopSettings,
    PassHealth,
    PassReport,
    QuoteReading,
    Quotes,
    SimulatedAccountLoop,
    due_closes,
)
from traderia.control_service.mandate_exits import MandateExits
from traderia.core.contracts import Side
from traderia.core.contracts.account import PositionState
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind

pytestmark = pytest.mark.unit

A = "xm-demo-a"
MAGIC = 7001
CUTOFF = datetime(2026, 12, 25, 18, 0, tzinfo=UTC)
REOPENING = datetime(2026, 12, 27, 22, 0, tzinfo=UTC)
PASS = 2  # secondes entre deux passages


class Market:
    """Étapes d'un compte à une position, ouverte le jeudi. Une fermeture partie s'exécute aussitôt."""

    def __init__(self, now: datetime) -> None:
        self.clock = FixedClock(now)
        self.recovery = ExitRecovery(MemoryExitDutyStore(), self.clock, accounts=frozenset({A}))
        self.tickets = {1}
        self.quotes = Quotes.CURRENT
        self.sent: list[datetime] = []
        self.entered: list[datetime] = []
        self.commands: dict[UUID, CommandReading] = {}
        self.reading = PositionsReading(at=now, tickets=frozenset())
        self.exits = MandateExits(
            self.recovery, account_ref=A, magic=MAGIC, mandate=mandate, settings=RiskSettings(), clock=self.clock
        )

    def push_quotes(self) -> QuoteReading:
        return QuoteReading(state=self.quotes, last_quote_at=self.clock.now())

    def rebuild(self) -> bool:
        return self.recovery.rebuild()

    def sweep(self) -> bool:
        return True

    def read_positions(self) -> bool:
        now = self.clock.now()
        self.reading = PositionsReading(at=now, tickets=frozenset(self.tickets))
        return self.recovery.positions_read(
            A,
            PositionsSnapshot(
                account_ref=A, reading_id=uuid4(), at=now, monotonic=now.timestamp(), tickets=self.reading.tickets
            ),
        )

    def due_exits(self) -> tuple[DueExit, ...] | None:
        return due_closes(self.recovery, A)

    def decide_exits(self) -> bool:
        return self.exits.decide(tuple(map(self._state, self.reading.tickets)), server_offset_seconds=7200)

    def _state(self, ticket: int) -> PositionState:
        return PositionState(
            position_ticket=ticket,
            symbol="EURUSD",
            side=Side.BUY,
            volume_lots=Decimal("0.01"),
            open_price=Decimal("1.1000"),
            opened_at=CUTOFF - timedelta(days=1),
            magic=MAGIC,
            profit=Decimal(0),
            swap=Decimal(0),
        )

    def act_on_exit(self, due: DueExit) -> bool:
        book, now = self.recovery.book, self.clock.now()
        assert book is not None and due.position_ticket is not None
        (duty,) = book.open_duties(A)
        if next_step(duty, positions=self.reading, read=self.commands.get, now=now).step is ExitStep.ISSUE:
            command = IssuedExit(command_id=uuid4(), expires_at=now + timedelta(seconds=30))
            book.issued(A, due.position_ticket, command, now=now)
            self.commands[command.command_id] = CommandReading(status=CommandStatus.FILLED, at=now, reason="")
            self.sent.append(now)
            self.tickets.discard(due.position_ticket)
        return True

    def settle_unknown(self) -> bool:
        return True

    def exits_open(self) -> bool:
        return self.recovery.book is not None

    def entries_open(self) -> bool:
        return self.exits_open()

    def check_integrity(self) -> bool:
        return True

    def refresh_register(self) -> bool:
        return True

    def take_intent(self) -> Intake:
        """Une intention attend toujours ; seule la règle « aucune entrée tant qu'une sortie reste due » la juge."""
        due = self.recovery.exits_due(A, as_of=self.clock.now())
        if due is not None and not due.position_tickets:
            self.entered.append(self.clock.now())
        return Intake.TAKEN

    def write_snapshot(self) -> bool:
        return True

    def beat(self, *, healthy: bool) -> bool:
        return True

    def unsettled_commands(self) -> tuple[UUID, ...] | None:
        return ()


def run(market: Market, passes: int, *, loop: SimulatedAccountLoop) -> list[PassReport]:
    reports = []
    for _ in range(passes):
        reports.append(loop.run_once())
        market.clock.advance(PASS)
    return reports


def loop_of(market: Market) -> SimulatedAccountLoop:
    return SimulatedAccountLoop(
        market,
        environment=EnvironmentKind.SIMULATION,
        account_ref=A,
        settings=LoopSettings(
            quote_max_age=timedelta(seconds=10),
            rebuild_retry=timedelta(seconds=5),
            set_aside_retry=timedelta(seconds=60),
            sweep_period=timedelta(seconds=10),
            integrity_period=timedelta(seconds=600),
            max_intents_per_pass=1,
        ),
        clock=market.clock,
        monotonic=lambda: 0.0,
    )


def test_a_journal_not_read_back_is_never_an_empty_list_of_duties() -> None:
    market = Market(CUTOFF)
    assert market.due_exits() is None
    assert market.rebuild()
    assert market.due_exits() == ()


def test_the_position_leaves_once_at_the_cutoff_and_entries_wait_for_its_proven_absence() -> None:
    market = Market(CUTOFF - timedelta(seconds=PASS))
    run(market, 12, loop=loop_of(market))
    assert market.sent == [CUTOFF]
    before, after = [at for at in market.entered if at <= CUTOFF], [at for at in market.entered if at > CUTOFF]
    assert before == [CUTOFF - timedelta(seconds=PASS)]
    assert after[0] >= CUTOFF + timedelta(seconds=PASS + 10)  # deux lectures sans la position, à 10 s au moins


def test_without_a_price_the_exit_waits_the_whole_weekend_and_leaves_once_at_the_first_one() -> None:
    market = Market(CUTOFF)
    market.quotes = Quotes.CLOSED
    loop = loop_of(market)
    friday = run(market, 3, loop=loop)
    market.clock.advance((REOPENING - market.clock.now()).total_seconds())
    (still_closed,) = run(market, 1, loop=loop)
    assert market.sent == [] and market.entered == []
    assert [report.health for report in (*friday, still_closed)] == [PassHealth.DEGRADED] * 4
    assert [waiting.due.due_since for waiting in still_closed.held_exits] == [CUTOFF]
    assert still_closed.held_exits[0].waited == REOPENING - CUTOFF

    market.quotes = Quotes.CURRENT
    first_price = market.clock.now()
    run(market, 12, loop=loop)
    assert market.sent == [first_price]
    assert market.entered[0] >= first_price + timedelta(seconds=PASS + 10)
