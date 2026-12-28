"""Deux positions ont porté le même ticket : la boucle ne prend jamais la sortie de l'une pour celle de l'autre.

Suite de ``test_a_number_shared_by_two_positions``, pour ce que la boucle ajoute : la raison d'une fermeture, l'attente
de l'ouverture du marché, l'ordre des essais, la réponse attendue, et les décisions que la base refuse d'écrire. Ici, la
**première** a porté un numéro, puis a changé de ticket ; la **seconde** le porte à son tour, et les deux sont ouvertes.
Leurs deux identifiants ont été lus, et diffèrent.

Courtier, base et prix inventés. Résultat ``SIMULATED``, qui ne mesure rien.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from tests.factories import NOW
from tests.unit.test_control_positions_snapshot_read import Mono, Reader
from tests.unit.test_exit_follows_its_position import renumbered
from tests.unit.test_runtime_exit_sending import Bench as Sending
from tests.unit.test_runtime_xm_exits import BARE, A, Bench, entry_of
from traderia.control.absence import read_snapshot
from traderia.control.exit_book import ExitEvent, ExitOpened, ExitStoreError, MemoryExitDutyStore
from traderia.control.exits import IssuedExit
from traderia.control_service.exit_alerts import WaitCause
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.loop import DueExit
from traderia.control_service.xm_loop import ExitAct
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

RULE, STOP = ManagementReason.HOLDING_RULE, ManagementReason.MISSING_STOP
SHARED = BARE.ticket  # le numéro que les deux ont porté
MOVED = SHARED + 1  # le ticket de la première aujourd'hui
FIRST, SECOND = 21, 22  # leurs identifiants
ELSEWHERE = "AUTRE"  # le symbole de la seconde


# --- la fermeture part, avec sa raison


@pytest.mark.parametrize("second_due", [False, True], ids=["seule-due", "les-deux-dues"])
def test_a_close_leaves_with_its_own_reason_when_another_position_bears_its_number(second_due: bool) -> None:
    bench = Sending(rebuilt=False)
    due = [(FIRST, RULE), *([(SECOND, STOP)] if second_due else [])]
    for identifier, reason in due:
        bench.store.append(
            ExitOpened(account_ref=A, position_ticket=SHARED, position_identifier=identifier, reason=reason, at=NOW)
        )
    assert bench.recovery.rebuild()
    bench.broker.held = (renumbered(MOVED, FIRST), renumbered(SHARED, SECOND))
    first = DueExit(position_ticket=SHARED, position_identifier=FIRST, order_ticket=None, due_since=NOW)
    assert bench.sender.attempt(first)[0] is True
    [(request, _, _)] = bench.issuer.calls
    assert (request.position_ticket, request.reason) == (MOVED, RULE)
    assert bench.sent == [bench.issuer.command]


# --- l'attente, l'ordre et la réponse, dans le service XM : ici, l'identifiant de la première est le numéro commun


@pytest.fixture
def bench() -> Bench:
    return Bench()


def second_opens(bench: Bench, *, stop_loss: Decimal | None = None, symbol: str = BARE.symbol) -> None:
    """La première change de ticket ; la seconde prend son numéro. Les deux se lisent ensemble. Sans stop, la seconde se
    ferme elle aussi, après deux lectures."""
    second = replace(BARE, identifier=SECOND, stop_loss=stop_loss, symbol=symbol)
    bench.entries.append(entry_of(second))
    bench.held = (replace(BARE, ticket=MOVED), second)
    assert bench.look() and bench.look()


def of(bench: Bench, identifier: int) -> DueExit:
    [found] = [due for due in bench.due() if due.position_identifier == identifier]
    return found


def signed(bench: Bench) -> IssuedExit:
    """Une fermeture notée au carnet pour la position qui porte aujourd'hui le numéro commun."""
    book, command = bench.recovery.book, IssuedExit(command_id=uuid7(), expires_at=bench.clock.now())
    assert book is not None
    book.issued(A, BARE.ticket, command, now=bench.clock.now())
    return command


@pytest.mark.parametrize("closed", ["la-seconde", "la-premiere"])
def test_only_the_market_of_the_position_itself_holds_its_close(bench: Bench, closed: str) -> None:
    """Le courtier a refusé la fermeture de la première, marché fermé. Ensuite, seul **son** marché la retient."""
    due = bench.owe()
    bench.answer = (False, WaitCause.MARKET_CLOSED)
    assert bench.exits.act(due) is ExitAct.WAITS and bench.tries == 1
    second_opens(bench, stop_loss=BARE.open_price - 1, symbol=ELSEWHERE)
    assert of(bench, BARE.identifier) == due
    bench.closed = {ELSEWHERE if closed == "la-seconde" else BARE.symbol}
    bench.answer = (True, None)
    leaves = closed == "la-seconde"
    assert bench.exits.act(due) is (ExitAct.TRIED if leaves else ExitAct.WAITS)
    assert bench.tries == 1 + leaves


def test_a_close_never_tried_goes_before_the_new_tries_of_the_other(bench: Bench) -> None:
    bench.owe()
    signed(bench)
    second_opens(bench)
    assert [due.position_identifier for due in bench.due()] == [SECOND, BARE.identifier]
    assert {due.position_ticket for due in bench.due()} == {BARE.ticket}


@pytest.mark.parametrize("unread", ["la-premiere", "la-seconde"])
def test_the_unread_answer_of_one_does_not_block_the_other(bench: Bench, unread: str) -> None:
    bench.owe()
    first = signed(bench)
    second_opens(bench)
    second = signed(bench)
    bench.answer = (False, WaitCause.PREVIOUS_UNSETTLED)
    bench.exits.outcomes_read(frozenset({(first if unread == "la-premiere" else second).command_id}))
    waiting = {who: bench.exits.act(of(bench, who)) for who in (BARE.identifier, SECOND)}
    blocked = BARE.identifier if unread == "la-premiere" else SECOND
    assert waiting == {who: ExitAct.BLOCKED if who == blocked else ExitAct.WAITS for who in waiting}


# --- les décisions que la base refuse d'écrire


class Refusing(MemoryExitDutyStore):
    refuses = True

    def append(self, event: ExitEvent) -> int:
        if self.refuses:
            raise ExitStoreError("la base refuse d'écrire")
        return super().append(event)


class Refused:
    """La reprise des sorties seule, sur une base qui refuse d'écrire."""

    def __init__(self) -> None:
        self.clock, self.mono, self.store = FixedClock(NOW), Mono(100.0), Refusing()
        self.recovery = ExitRecovery(self.store, self.clock, accounts=frozenset({A}))
        assert self.recovery.rebuild()

    def read(self, *held: tuple[int, int]) -> None:
        """``held`` : (ticket, identifiant)."""
        reader = Reader(*(renumbered(ticket, identifier) for ticket, identifier in held))
        self.recovery.positions_read(A, read_snapshot(reader, account_ref=A, clock=self.clock, monotonic=self.mono))

    def decided_after(self, seconds: float) -> datetime:
        self.clock.advance(seconds)
        self.recovery.exit_decided(A, SHARED, RULE)
        return self.clock.now()


def test_each_of_two_refused_decisions_under_one_number_keeps_its_own_hour() -> None:
    refused = Refused()
    refused.read((SHARED, FIRST))
    first = refused.decided_after(0)
    with pytest.raises(ExitStoreError):  # la première écriture n'est toujours pas confirmée
        refused.read((MOVED, FIRST), (SHARED, SECOND))
    second = refused.decided_after(5)
    assert refused.recovery.put_off(A) == ((SHARED, first), (SHARED, second))
    refused.store.refuses = False
    refused.read((MOVED, FIRST), (SHARED, SECOND))  # celle de la première s'écrit, telle quelle
    assert refused.recovery.put_off(A) == ((SHARED, second),)
    refused.decided_after(5)
    assert refused.recovery.put_off(A) == ()
    book = refused.recovery.book
    assert book is not None
    assert [duty.position_identifier for duty in book.open_duties(A)] == [FIRST, SECOND]


def test_a_decision_refused_before_the_identifier_was_read_keeps_its_first_hour() -> None:
    refused = Refused()
    first = refused.decided_after(0)
    with pytest.raises(ExitStoreError):
        refused.read((SHARED, FIRST))
    assert refused.decided_after(5) == first + timedelta(seconds=5)
    assert refused.recovery.put_off(A) == ((SHARED, first),)
