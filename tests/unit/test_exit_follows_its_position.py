"""Une sortie suit sa position quand le courtier change son ticket (ADR 0048, amendement 2, partie A, points 5 à 8).

MetaTrader 5 donne deux numéros à une position : le ticket, qui peut changer pendant sa vie, et l'identifiant, qui ne
change pas. Une sortie due reste due sous le nouveau ticket, y compris après un redémarrage ; la fermeture vise le
ticket relu juste avant ; et tant qu'une première fermeture est sans issue, aucune seconde ne se signe, quel que soit le
ticket.

Quand les **deux** numéros changent, rien ne prouve quelle position c'est : dans ce doute non plus, aucune seconde
fermeture ne part tant que la première est sans issue. Une position lue en même temps que l'autre est une autre
position : elle n'attend jamais.

Banc : celui du week-end (``test_control_service_weekend_fake_broker.py``), avec un courtier qui change le ticket. La
lecture des tickets en base se prouve sur PostgreSQL (``tests/integration/test_pg_position_tickets.py``).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from inspect import signature
from pathlib import Path as FsPath
from typing import Any
from uuid import uuid4

import pytest
from structlog.testing import capture_logs

from tests.control_service_support import A
from tests.factories import NOW
from tests.unit.test_control_exit_issuance import MemoryStore, resting
from tests.unit.test_control_positions_snapshot_read import Mono, Reader, position
from tests.unit.test_control_service_weekend_fake_broker import CUTOFF, PASS, Weekend
from traderia.control.absence import AbsenceWatch, PositionsSnapshot, read_snapshot
from traderia.control.exit_book import CommandIssued, ExitBook, ExitOpened, MemoryExitDutyStore, ReasonAdded
from traderia.control.exit_issuance import DoubtingNoter, ExitRefusal, ExitRefusedError, ExitRequest
from traderia.control.exit_store_pg import decode, encode
from traderia.control.exits import ExitDuty, ExitStep, IssuedExit, PositionsReading, next_step
from traderia.control.position_identity import PositionNumbers
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.core.contracts.enums import CommandStatus, ManagementAction, ManagementReason
from traderia.core.ports import BrokerOrder, BrokerPosition, FixedClock, TradeRetcode
from traderia.mt5.fake_broker import ForceRetcode, LoseResponse, Timeout
from traderia.runtime.exit_sending import BookNoter
from traderia.storage.db.records import ContractStore, PositionTickets

pytestmark = pytest.mark.unit

RULE, STOP = ManagementReason.HOLDING_RULE, ManagementReason.MISSING_STOP


class TicketStore(MemoryStore):
    """La base de l'émetteur, avec les tickets connus de chaque identifiant (``tia.position_tickets``)."""

    def __init__(self) -> None:
        super().__init__([])
        self.tickets: set[tuple[str, int, int]] = set()

    def position_tickets(
        self, account_ref: str, position_identifier: int, position_ticket: int, *, connection: Any
    ) -> PositionTickets:
        self.tickets.add((account_ref, position_ticket, position_identifier))
        rows = [
            (ticket, identifier)
            for account, ticket, identifier in self.tickets
            if account == account_ref and (identifier == position_identifier or ticket == position_ticket)
        ]
        return PositionTickets(
            numbers=frozenset(number for row in rows for number in row),
            shared=any(identifier != position_identifier for _, identifier in rows),
        )


class Renumbered(Weekend):
    """Le week-end, sur un courtier qui change le ticket de la position."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> None:
        super().__init__(monkeypatch, tmp_path)
        self.tickets = TicketStore()
        self.store = self.tickets
        monkeypatch.setattr(self.issuer(), "_store", self.tickets)
        self.identifier = self.ticket
        self.to(CUTOFF - timedelta(seconds=PASS))

    def issuer(self) -> Any:
        return self.sender._issuer

    def change_ticket(self) -> int:
        (held,) = self.path.broker.positions()
        return self.path.broker.change_ticket(held.ticket)

    def reopen(self, *, comment_kept: bool) -> int:
        """Le serveur ferme et rouvre la position : ses deux numéros changent."""
        (held,) = self.path.broker.positions()
        return self.path.broker.reopen_position(held.ticket, comment=held.comment if comment_kept else "")

    def run_until_sent(self, count: int) -> None:
        for _ in range(12):
            if len(self.sent) >= count:
                return
            self.loop.run_once()
            self.clock.advance(PASS)
        raise AssertionError("rien n'est parti")

    def restart(self) -> None:
        """Un processus neuf : le carnet se relit du journal des sorties, rien d'autre ne survit."""
        self.recovery = ExitRecovery(self.recovery._store, self.clock, accounts=frozenset({A}))
        self.sender._recovery = self.exits._recovery = self.feed._recovery = self.recovery
        self.issuer()._book._recovery = self.recovery

    def due(self) -> int:
        book = self.recovery.book
        assert book is not None
        return len(book.open_duties(A))

    def lose_the_first_close(self) -> None:
        """La première fermeture part, le courtier ne l'exécute pas, et sa réponse se perd."""
        self.path.broker.script_send(Timeout(executed=False))
        self.run(3)
        (first,) = self.sent
        assert self.path.journal.status(first.command_id) is CommandStatus.UNKNOWN
        assert self.due() == 1 and len(self.path.broker.positions()) == 1

    def settle_first(self) -> None:
        """Une lecture du courtier établit que la première fermeture n'a rien exécuté."""
        self.path.journal.move(self.sent[0].command_id, CommandStatus.UNKNOWN, CommandStatus.FAILED, "relue")


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> Renumbered:
    return Renumbered(monkeypatch, tmp_path)


# --- une seule fermeture ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "changes"), [(0, 1), (0, 2), (1, 1)], ids=["une-fois", "deux-fois", "avant-et-apres"]
)
@pytest.mark.parametrize("restarted", [False, True], ids=["meme-processus", "redemarre"])
def test_a_close_without_outcome_is_never_followed_by_a_second_one(
    bench: Renumbered, before: int, changes: int, restarted: bool
) -> None:
    for _ in range(before):
        bench.change_ticket()
    bench.lose_the_first_close()
    sends = bench.path.broker.send_count
    for _ in range(changes):
        bench.change_ticket()
        bench.run(2)
    if restarted:
        bench.restart()
    bench.run(40)
    assert (len(bench.sent), bench.path.broker.send_count) == (1, sends)
    assert bench.due() == 1 and len(bench.path.broker.positions()) == 1


@pytest.mark.parametrize("changes", [1, 2], ids=["une-fois", "deux-fois"])
@pytest.mark.parametrize("restarted", [False, True], ids=["meme-processus", "redemarre"])
def test_the_next_close_aims_at_the_ticket_read_just_before(bench: Renumbered, changes: int, restarted: bool) -> None:
    bench.lose_the_first_close()
    for _ in range(changes):
        ticket = bench.change_ticket()
        bench.run(1)
    if restarted:
        bench.restart()
    bench.settle_first()
    bench.run(40)
    assert [command.position_ticket for command in bench.sent] == [bench.identifier, ticket]
    assert bench.path.broker.positions() == () and bench.due() == 0


def test_a_lost_answer_on_an_executed_close_ends_the_exit(bench: Renumbered) -> None:
    """La position avait déjà changé de ticket avant la décision ; la fermeture réussit, sa réponse se perd."""
    bench.change_ticket()
    bench.path.broker.script_send(LoseResponse())
    bench.run(12)
    assert len(bench.sent) == 1 and bench.path.broker.positions() == () and bench.due() == 0


def test_a_position_already_renumbered_is_closed_once(bench: Renumbered) -> None:
    ticket = bench.change_ticket()
    bench.run(12)
    assert [command.position_ticket for command in bench.sent] == [ticket]
    assert bench.path.broker.positions() == () and bench.due() == 0


def test_a_ticket_that_never_changes_reads_no_other_ticket(bench: Renumbered) -> None:
    bench.run(12)
    assert [command.position_ticket for command in bench.sent] == [bench.identifier]
    assert bench.tickets.tickets == set() and bench.due() == 0


@pytest.mark.parametrize("changed_before", [False, True], ids=["ticket-d-origine", "ticket-deja-change"])
def test_a_partial_close_without_outcome_holds_a_second_one_under_the_new_ticket(
    bench: Renumbered, changed_before: bool
) -> None:
    """L'exemple de l'amendement : une réduction perdue, le ticket change, une seconde ne doit pas partir. Déjà changé
    avant la première, l'ancien ticket ne se retrouve que par la base."""
    broker, issuer = bench.path.broker, bench.issuer()
    (held,) = broker.positions()
    ticket = broker.inject_position(held.symbol, held.side, Decimal("0.05"), stop_loss=held.stop_loss, magic=held.magic)
    if changed_before:
        ticket = broker.change_ticket(ticket)
    spec = bench._spec(held.symbol)
    assert spec is not None

    def reduce() -> Any:
        read_at = bench.clock.now()
        bench.clock.advance(1)
        return issuer.issue(
            ExitRequest(
                account_ref=A,
                reason=ManagementReason.RISK_ENGINE,
                action=ManagementAction.PARTIAL_CLOSE,
                position_ticket=ticket,
                close_volume_lots=spec.volume_min,
            ),
            positions=broker.positions(),
            orders=(),
            spec=spec,
            positions_as_of=read_at,
            now=bench.clock.now(),
        )

    first = reduce()
    bench.path.journal.add(first)
    bench.path.journal.move(first.command_id, CommandStatus.PENDING, CommandStatus.SENDING, "appel")
    bench.path.journal.move(first.command_id, CommandStatus.SENDING, CommandStatus.UNKNOWN, "réponse perdue")
    ticket = broker.change_ticket(ticket)
    with pytest.raises(ExitRefusedError) as refused:
        reduce()
    assert refused.value.code is ExitRefusal.PREVIOUS_UNSETTLED
    assert bench.tickets.stored == [first]


# --- les deux numéros changent : une position inconnue ----------------------------------------------------------------


@pytest.mark.parametrize("comment_kept", [False, True], ids=["commentaire-perdu", "commentaire-garde"])
@pytest.mark.parametrize("restarted", [False, True], ids=["meme-processus", "redemarre"])
def test_an_unknown_position_is_never_closed_while_the_first_close_has_no_outcome(
    bench: Renumbered, comment_kept: bool, restarted: bool
) -> None:
    bench.lose_the_first_close()
    sends = bench.path.broker.send_count
    bench.reopen(comment_kept=comment_kept)
    if restarted:
        bench.restart()
    with capture_logs() as logs:
        bench.run(40)
    assert (len(bench.sent), bench.path.broker.send_count) == (1, sends)
    assert len(bench.path.broker.positions()) == 1
    assert bench.due() >= 1  # les entrées restent refusées
    assert [log["event"] for log in logs].count("exit_position_unrecognised") == 1  # une alerte par doute


@pytest.mark.parametrize("restarted", [False, True], ids=["meme-processus", "redemarre"])
def test_an_unknown_position_is_closed_once_the_first_close_is_settled(bench: Renumbered, restarted: bool) -> None:
    bench.lose_the_first_close()
    ticket = bench.reopen(comment_kept=False)
    bench.run(3)
    if restarted:
        bench.restart()
    bench.settle_first()
    bench.run(40)
    assert [command.position_ticket for command in bench.sent] == [bench.identifier, ticket]
    assert bench.path.broker.positions() == () and bench.due() == 0


@pytest.mark.parametrize("restarted", [False, True], ids=["meme-processus", "redemarre"])
@pytest.mark.parametrize("renumbered_later", [False, True], ids=["ticket-garde", "ticket-change"])
def test_another_position_of_the_account_never_waits(
    bench: Renumbered, restarted: bool, renumbered_later: bool
) -> None:
    """Deux positions à fermer. La première fermeture réussit, sa réponse se perd et reste sans issue. La seconde
    position, lue en même temps que la première, part dans le même passage ; refusée une fois, elle repart ensuite."""
    broker = bench.path.broker
    (held,) = broker.positions()
    first = broker.inject_position(held.symbol, held.side, held.volume, stop_loss=held.stop_loss, magic=held.magic)
    broker.script_send(LoseResponse())
    broker.script_send(ForceRetcode(TradeRetcode.REJECT))
    bench.run_until_sent(2)
    second = broker.change_ticket(first) if renumbered_later else first
    if restarted:
        bench.restart()
    bench.run(12)
    assert [command.position_ticket for command in bench.sent] == [bench.identifier, first, second]
    assert bench.path.journal.status(bench.sent[0].command_id) is CommandStatus.UNKNOWN
    assert broker.positions() == () and bench.due() == 0


def same(number: int) -> PositionNumbers:
    return PositionNumbers(ticket=number, identifier=number)


class Watched:
    """La reprise des sorties seule, nourrie de lectures complètes à 10 s d'écart."""

    def __init__(self) -> None:
        self.clock, self.mono = FixedClock(NOW), Mono(100.0)
        self.recovery = ExitRecovery(MemoryExitDutyStore(), self.clock, accounts=frozenset({A}))
        assert self.recovery.rebuild()

    def read(self, *tickets: int) -> int:
        """Une lecture ; rend le nombre de sorties encore dues ensuite."""
        reader = Reader(*(renumbered(ticket, ticket) for ticket in tickets))
        self.recovery.positions_read(A, read_snapshot(reader, account_ref=A, clock=self.clock, monotonic=self.mono))
        self.clock.advance(10)
        self.mono.value += 10.0
        assert self.recovery.book is not None
        return len(self.recovery.book.open_duties(A))


def test_an_unknown_position_holds_the_exit_even_before_the_first_close() -> None:
    """Aucune fermeture n'est partie : la position lue sous deux numéros neufs est quand même peut-être la même."""
    watched = Watched()
    watched.read(7)
    watched.recovery.exit_decided(A, 7, RULE)
    assert [watched.read(9) for _ in range(4)] == [1, 1, 1, 1]
    assert [watched.read() for _ in range(2)] == [1, 0]  # le propriétaire l'a fermée : deux lectures suffisent


@pytest.mark.parametrize("together", ["avant-la-decision", "apres-la-decision"])
def test_a_position_read_with_the_other_never_holds_its_exit(together: str) -> None:
    watched = Watched()
    if together == "avant-la-decision":
        watched.read(7, 9)
    watched.recovery.exit_decided(A, 7, RULE)
    if together == "apres-la-decision":
        watched.read(7, 9)
    assert [watched.read(9) for _ in range(2)] == [1, 0]


# --- la sortie reste due ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("changed_before", [False, True], ids=["ticket-d-origine", "ticket-deja-change"])
def test_the_same_position_never_opens_a_second_exit(bench: Renumbered, changed_before: bool) -> None:
    """La règle du mandat redécide à chaque passage : sous le nouveau ticket, c'est la même sortie."""
    if changed_before:
        bench.change_ticket()
    bench.lose_the_first_close()
    bench.change_ticket()
    bench.run(8)
    events = bench.recovery._store.events()
    assert sum(isinstance(event, ExitOpened) for event in events) == 1


def test_a_changed_ticket_alone_never_proves_the_position_gone(bench: Renumbered) -> None:
    bench.lose_the_first_close()
    bench.change_ticket()
    bench.run(20)  # quatre fois les 10 s exigées entre deux lectures
    assert bench.due() == 1
    assert bench.recovery.exits_due(A, as_of=bench.clock.now()) is not None


def renumbered(ticket: int, identifier: int) -> BrokerPosition:
    return replace(position(ticket), identifier=identifier)


def snapshots(*held: BrokerPosition) -> tuple[PositionsSnapshot, PositionsSnapshot]:
    clock, mono = FixedClock(NOW), Mono(100.0)
    first = read_snapshot(Reader(*held), account_ref=A, clock=clock, monotonic=mono)
    clock.advance(10)
    mono.value += 10.0
    return first, read_snapshot(Reader(*held), account_ref=A, clock=clock, monotonic=mono)


@pytest.mark.parametrize(
    ("held", "ticket", "identifier", "gone"),
    [
        ((), 7, 7, True),
        ((renumbered(9, 9),), 7, 7, True),
        ((renumbered(12, 7),), 7, 7, False),
        ((renumbered(12, 7),), 7, None, False),  # identifiant jamais noté : le premier ticket est l'ordre d'ouverture
        ((renumbered(13, 7),), 12, 7, False),
        ((renumbered(12, 7),), 12, None, False),
        ((renumbered(9, 9), renumbered(13, 7)), 12, 7, False),
        ((renumbered(9, 9), renumbered(13, 8)), 12, 7, True),
    ],
)
def test_one_rule_says_whether_a_position_is_still_there(
    held: tuple[BrokerPosition, ...], ticket: int, identifier: int | None, gone: bool
) -> None:
    first, second = snapshots(*held)
    watch = AbsenceWatch()
    assert watch.observe(A, ticket, first, position_identifier=identifier) is None
    assert (watch.observe(A, ticket, second, position_identifier=identifier) is not None) is gone
    duty = ExitDuty(account_ref=A, position_ticket=ticket, position_identifier=identifier, reason=RULE, commands=())
    reading = PositionsReading(at=NOW, tickets=first.tickets, numbers=first.numbers)
    step = next_step(duty, positions=reading, read=lambda _: None, now=NOW).step
    assert (step is ExitStep.DONE) is gone


# --- le carnet et son journal -----------------------------------------------------------------------------------------


def test_a_second_reason_joins_the_exit_under_the_new_ticket() -> None:
    store = MemoryExitDutyStore()
    book = ExitBook(store)
    book.decide(A, 7, RULE, now=NOW, identifier=7)
    book.learn(A, [PositionNumbers(ticket=12, identifier=7)])
    duty = book.decide(A, 12, STOP, now=NOW, identifier=7)
    assert (duty.position_ticket, duty.position_identifier) == (7, 7)
    assert book.reasons(A, 12) == (RULE, STOP) and book.due_since(A, 12) == NOW
    assert book.due_since("xm-demo-b", 12) is None
    assert [type(event) for event in store.events()] == [ExitOpened, ReasonAdded]
    assert [duty.position_ticket for duty in ExitBook.load(store).open_duties(A)] == [7]


def test_the_identifier_is_enough_before_any_reading() -> None:
    book = ExitBook(MemoryExitDutyStore())
    book.decide(A, 12, RULE, now=NOW, identifier=7)
    assert book.decide(A, 13, RULE, now=NOW, identifier=7).position_ticket == 12
    assert len(book.open_duties(A)) == 1


def test_an_exit_opened_without_an_identifier_learns_it_and_writes_it_with_the_next_command() -> None:
    store = MemoryExitDutyStore()
    book = ExitBook(store)
    book.decide(A, 12, RULE, now=NOW)
    book.learn(A, [PositionNumbers(ticket=12, identifier=7), PositionNumbers(ticket=9, identifier=9)])
    book.issued(A, 12, IssuedExit(command_id=uuid4(), expires_at=NOW), now=NOW)
    (duty,) = ExitBook.load(store).open_duties(A)
    assert (duty.position_ticket, duty.position_identifier) == (12, 7)


@pytest.mark.parametrize("reloaded", [False, True], ids=["en-memoire", "relu"])
def test_what_was_read_with_the_position_is_another_one(reloaded: bool) -> None:
    """Une autre position, ou un ordre en attente qui en deviendra une : jamais prise pour la première, rouverte."""
    store = MemoryExitDutyStore()
    book = ExitBook(store)
    book.decide(A, 7, RULE, now=NOW)
    book.learn(A, [same(7), same(9)], orders=[20])
    book.issued(A, 7, IssuedExit(command_id=uuid4(), expires_at=NOW), now=NOW)
    if reloaded:
        book = ExitBook.load(store)
    read = [same(9), same(20), same(30)]
    assert book.doubtful(A, 7, read) == {same(30)}
    assert [book.may_be(A, numbers, read) for numbers in read] == [frozenset(), frozenset(), {7}]
    assert book.doubtful(A, 7, [same(7), *read]) == frozenset()  # la sienne est là : aucun doute


def test_the_sender_notes_the_pending_orders_it_read(bench: Renumbered) -> None:
    (held,) = bench.path.broker.positions()
    waiting = replace(resting(), ticket=900, symbol=held.symbol)
    bench.sender._broker = _Fixed((held,), (waiting,))
    bench.run(3)
    noted = [event for event in bench.recovery._store.events() if isinstance(event, CommandIssued)]
    assert noted[0].others == {900}


def test_two_positions_never_share_an_exit() -> None:
    book = ExitBook(MemoryExitDutyStore())
    for ticket in (7, 9):
        book.decide(A, ticket, RULE, now=NOW, identifier=ticket)
    book.learn(A, [PositionNumbers(ticket=12, identifier=7), PositionNumbers(ticket=9, identifier=9)])
    book.issued(A, 12, IssuedExit(command_id=uuid4(), expires_at=NOW), now=NOW)
    assert [len(duty.commands) for duty in book.open_duties(A)] == [1, 0]


def test_the_journal_keeps_the_identifier_and_the_former_bodies() -> None:
    plain = ExitOpened(account_ref=A, position_ticket=7, reason=RULE, at=NOW)
    assert "position_identifier" not in encode(plain)[1]  # même corps qu'avant : une reprise reste reconnue
    noted = CommandIssued(
        account_ref=A, position_ticket=12, position_identifier=7, command_id=uuid4(), expires_at=NOW, at=NOW
    )
    assert "others" not in encode(noted)[1]
    for event in (plain, replace(plain, position_identifier=7), noted, replace(noted, others=frozenset({9, 20}))):
        kind, body = encode(event)
        assert decode(kind, body, event_id=event.event_id) == event


# --- la demande vise une seule position -------------------------------------------------------------------------------


def test_two_positions_for_one_exit_sign_nothing(bench: Renumbered) -> None:
    """Impossible chez MetaTrader 5, donc un doute : aucune des deux n'est visée."""
    bench.lose_the_first_close()
    bench.settle_first()
    (held,) = bench.path.broker.positions()
    twice = (replace(held, ticket=500), replace(held, ticket=501))
    bench.sender._broker = _Fixed(twice)
    bench.clock.advance(120)
    with capture_logs() as logs:
        assert bench.act_on_exit(bench.due_exits()[0]) is False  # type: ignore[index]
    assert len(bench.sent) == 1
    assert [log["event"] for log in logs].count("runtime.exit_target_ambiguous") == 1


class _Fixed:
    def __init__(self, held: tuple[BrokerPosition, ...], waiting: tuple[BrokerOrder, ...] = ()) -> None:
        self._held, self._waiting = held, waiting

    def positions(self, **_: Any) -> tuple[BrokerPosition, ...]:
        return self._held

    def open_orders(self, **_: Any) -> tuple[BrokerOrder, ...]:
        return self._waiting


def test_the_living_book_always_tells_its_doubts_to_the_signer(bench: Renumbered) -> None:
    """Un carnet qui ne les dirait pas laisserait partir une seconde fermeture sans rien signaler."""
    assert isinstance(BookNoter(bench.recovery), DoubtingNoter)


def test_the_double_and_the_base_have_the_same_method() -> None:
    assert signature(TicketStore.position_tickets).parameters.keys() == (
        signature(ContractStore.position_tickets).parameters.keys()
    )
