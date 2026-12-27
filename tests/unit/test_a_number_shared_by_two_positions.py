"""Un numéro partagé entre deux positions ne règle, ne libère et ne ferme rien pour l'autre.

MetaTrader 5 ne donne pas deux fois le même numéro. Le programme et sa base l'admettent pourtant, et ne retiennent
aucune sortie pour cela. Ici, la **première** position a porté un numéro, puis a disparu ou changé de ticket ; la
**seconde** le porte à son tour. Les deux identifiants ont été lus et diffèrent : ce sont deux positions, à coup sûr.

- **Ferme** : une sortie due pour la première ne ferme jamais la seconde.
- **Règle** : l'issue, le stop ou l'absence de l'une ne prouve rien pour l'autre.
- **Libère** : rien de ce qui attend pour l'une ne cesse d'attendre à cause de l'autre.
- **Carnet** : chacune garde sa sortie et ses raisons, aussi après une relecture du journal.
- **Garde-fou** : tant qu'un identifiant n'a pas été lu, le doute reste. La position n'est jamais dite absente, et son
  déplacement de stop n'est jamais dit fait si une autre a pu porter son numéro.

Courtier inventé, base en mémoire. Deux cas de plus se jouent sur PostgreSQL
(``tests/integration/test_pg_number_shared_by_two_positions.py``). Une fermeture **sans issue** de l'une retient encore
celle de l'autre : c'est voulu, et prouvé dans ``test_exit_among_signed_entries.py``.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path as FsPath
from uuid import uuid4

import pytest

from tests.control_service_support import A
from tests.factories import NOW
from tests.stop_move_release_support import OPENED, ReleaseBench, entered
from tests.stop_move_release_support import position as seen
from tests.unit.test_control_positions_snapshot_read import Mono, Reader
from tests.unit.test_exit_among_signed_entries import Entries
from tests.unit.test_exit_follows_its_position import renumbered
from tests.unit.test_mt5_modification_interval import Ledger, move
from tests.unit.test_mt5_settlement import position
from traderia.control.absence import AbsenceWatch, read_snapshot
from traderia.control.exit_book import (
    CommandIssued,
    ExitBook,
    ExitDone,
    ExitEvent,
    ExitOpened,
    ExitStoreError,
    MemoryExitDutyStore,
    ReasonAdded,
)
from traderia.control.exit_store_pg import decode, encode
from traderia.control.exits import IssuedExit
from traderia.control.position_identity import PositionNumbers
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.core.contracts.enums import CommandStatus, ManagementReason, Side
from traderia.core.ports import BrokerPosition, FixedClock, TradeRetcode
from traderia.mt5.fake_broker import ForceRetcode, Timeout
from traderia.mt5.reconcile import ReconcileQuery, reconcile, settles
from traderia.mt5.settlement import settle_stop_move
from traderia.storage.db.stop_move_releases import StopMoves

pytestmark = pytest.mark.unit

RULE, STOP = ManagementReason.HOLDING_RULE, ManagementReason.MISSING_STOP
ALSO = ManagementReason.RISK_ENGINE  # une raison de plus, pour une sortie déjà due
FIRST, SECOND, SHARED = 7, 9, 12  # deux identifiants, et le numéro que les deux positions ont porté
FIRST_OPENED = 77  # sur le banc des levées, l'ordre qui a ouvert la première

# Ce que le numéro commun est pour chacune des deux.
BOTH_TICKETS = "ticket-des-deux"
IDENTIFIER_OF_SECOND = "identifiant-de-la-seconde"
IDENTIFIER_OF_FIRST = "identifiant-de-la-premiere"
RENUMBERED_FIRST = [BOTH_TICKETS, IDENTIFIER_OF_SECOND]
KINDS = [*RENUMBERED_FIRST, IDENTIFIER_OF_FIRST]

PROCESS = pytest.mark.parametrize("restarted", [False, True], ids=["meme-processus", "redemarre"])


class Shared(Entries):
    """Deux positions sur un vrai service des sorties et un courtier inventé. Aucune règle ne décide de sortie : seul
    l'essai décide, et il sait donc pour laquelle des deux."""

    def decide_exits(self) -> bool:
        return True

    def number_the_first(self, kind: str) -> int:
        """Le numéro commun, lu avec l'identifiant de la première."""
        shared = self.identifier if kind == IDENTIFIER_OF_FIRST else self.path.broker.change_ticket(self.identifier)
        assert self.recovery.rebuild() and self.feed.read()
        return shared

    def decided(self, ticket: int, reason: ManagementReason) -> None:
        self.recovery.exit_decided(A, ticket, reason)

    def stop_the_first(self) -> None:
        """Son stop la ferme, chez le courtier."""
        under = self.first.stop_loss - 1
        self.path.broker.push_tick(self.symbol, under, under)
        assert self.path.broker.positions() == ()

    def open_the_second(self, shared: int, kind: str) -> None:
        """Une vente, ouverte par une autre entrée signée : le prix qui ferme la première ne la ferme pas."""
        identifier = self.open(entered(side=Side.SELL), comment="")
        held = self.path.broker._positions.pop(identifier)
        held.ticket = shared
        if kind == IDENTIFIER_OF_SECOND:
            held.identifier = identifier = shared
        self.path.broker._positions[shared] = held
        self.answered(identifier, Side.SELL)
        assert identifier != self.identifier

    def reasons(self) -> list[ManagementReason]:
        return [command.reason for command in self.sent]


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> Shared:
    return Shared(monkeypatch, tmp_path)


class Readings:
    """La reprise des sorties seule, nourrie de lectures complètes à 10 secondes d'écart."""

    def __init__(self) -> None:
        self.clock, self.mono, self.store = FixedClock(NOW), Mono(100.0), MemoryExitDutyStore()
        self.restart()

    def restart(self) -> None:
        """Un processus neuf : seul le journal des sorties survit."""
        self.recovery = ExitRecovery(self.store, self.clock, accounts=frozenset({A}))
        assert self.recovery.rebuild()

    @property
    def book(self) -> ExitBook:
        assert self.recovery.book is not None
        return self.recovery.book

    def read(self, *held: tuple[int, int]) -> list[ManagementReason]:
        """``held`` : (ticket, identifiant). Rend la première raison de chaque sortie encore due."""
        reader = Reader(*(renumbered(ticket, identifier) for ticket, identifier in held))
        self.recovery.positions_read(A, read_snapshot(reader, account_ref=A, clock=self.clock, monotonic=self.mono))
        self.clock.advance(10)
        self.mono.value += 10.0
        return self.due()

    def due(self) -> list[ManagementReason]:
        return [duty.reason for duty in self.book.open_duties(A)]

    def decided(self, reason: ManagementReason) -> None:
        """Une décision sous le numéro commun ; le carnet relu du journal est alors celui qui l'a écrit."""
        self.recovery.exit_decided(A, SHARED, reason)
        self.same_once_reread()

    def same_once_reread(self) -> None:
        assert ExitBook.load(self.store).held() == self.book.held()

    def decisions(self) -> int:
        return sum(isinstance(event, ExitOpened | ReasonAdded) for event in self.store.events())


# --- ferme ------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
@PROCESS
def test_an_exit_due_for_the_first_never_closes_the_second(bench: Shared, kind: str, restarted: bool) -> None:
    """La première disparaît avant que sa fermeture parte. Rien n'a été décidé pour la seconde."""
    shared = bench.number_the_first(kind)
    bench.decided(shared, STOP)
    bench.stop_the_first()
    bench.open_the_second(shared, kind)
    if restarted:
        bench.restart()
    bench.run(12)
    assert bench.closed() == [] and bench.held() == {shared}
    assert restarted or bench.due() == 0  # la première n'est plus là : sa sortie est finie, les entrées rouvrent


@pytest.mark.parametrize("kind", RENUMBERED_FIRST)
@PROCESS
def test_an_exit_decided_before_the_first_was_renumbered_never_closes_the_second(
    bench: Shared, kind: str, restarted: bool
) -> None:
    assert bench.recovery.rebuild()
    bench.decided(bench.identifier, STOP)
    shared = bench.number_the_first(kind)
    bench.stop_the_first()
    bench.open_the_second(shared, kind)
    if restarted:
        bench.restart()
    bench.run(12)
    assert bench.closed() == [] and bench.held() == {shared}


@pytest.mark.parametrize("kind", KINDS)
def test_of_two_open_positions_only_the_due_one_is_closed(bench: Shared, kind: str) -> None:
    """La première a encore changé de ticket : les deux sont lues ensemble. Seule la première se ferme."""
    shared = bench.number_the_first(kind)
    bench.decided(shared, STOP)
    current = bench.path.broker.change_ticket(shared)
    bench.open_the_second(shared, kind)
    bench.run(12)
    assert shared not in bench.closed() and shared in bench.held()
    assert bench.closed() == [current] and bench.held() == {shared}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("still_open", [False, True], ids=["premiere-partie", "premiere-ouverte"])
def test_a_second_position_seen_only_at_the_last_reading_is_never_the_target(
    bench: Shared, kind: str, still_open: bool
) -> None:
    """La première vient d'être lue et sa sortie est due. La seconde prend son numéro avant la relecture de l'envoi, la
    dernière avant de signer. Si la première est encore là, sous un autre ticket, c'est elle qui est visée."""
    shared = bench.number_the_first(kind)
    bench.decided(shared, STOP)
    assert bench.feed.read()
    due = bench.due_exits()
    assert due is not None and len(due) == 1
    expected = []
    if still_open:
        expected.append(bench.path.broker.change_ticket(shared))
    else:
        bench.stop_the_first()
    bench.open_the_second(shared, kind)
    bench.sender.act(due[0])
    assert bench.closed() == expected and bench.held() == {shared}


# --- règle ------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("identifier", [SECOND, SHARED], ids=RENUMBERED_FIRST)
def test_the_stop_of_the_second_never_settles_the_stop_move_of_the_first(identifier: int) -> None:
    """Même symbole, même côté, et déjà le niveau demandé pour la première, qui n'est plus lue."""
    command = move(Ledger(), position_ticket=SHARED)
    second = replace(position("4540.00"), ticket=SHARED, identifier=identifier)
    settlement = settle_stop_move(command, (second,), frozenset({FIRST}), identifier=FIRST)
    assert settlement.status is CommandStatus.UNKNOWN and not settlement.closes


@pytest.mark.parametrize(
    ("noted", "identifier"),
    [
        ((), SECOND),  # le ticket de la commande est donc son identifiant : celle qui le porte en est une autre
        ((SECOND,), SECOND),  # la première n'a jamais changé de ticket ; une fermeture de la seconde a noté la paire
        ((SECOND,), SHARED),
        ((FIRST,), SECOND),
        ((FIRST,), SHARED),
        ((FIRST,), FIRST),  # une paire notée ne dit pas à laquelle la commande était destinée
        ((FIRST, SECOND), SECOND),
        ((FIRST, SECOND), FIRST),
    ],
)
def test_without_its_identifier_a_stop_move_stays_unproven_when_two_may_bear_the_number(
    noted: tuple[int, ...], identifier: int
) -> None:
    """``noted`` : ce que la base connaît pour le ticket de la commande. Le niveau demandé est atteint, même symbole,
    même côté ; cela ne prouve rien si l'identifiant n'a pas été noté et qu'une autre a pu porter ce numéro."""
    command = move(Ledger(), position_ticket=SHARED)
    held = replace(position("4540.00"), ticket=SHARED, identifier=identifier)
    settlement = settle_stop_move(command, (held,), frozenset(noted))
    assert settlement.status is CommandStatus.UNKNOWN and not settlement.closes


@pytest.mark.parametrize(
    ("identifier", "ticket", "noted"),
    [(SHARED, SHARED, False), (SHARED, 900, False), (FIRST, SHARED, True), (FIRST, 900, True)],
    ids=["jamais-change", "change-depuis", "signe-sous-un-ticket-change", "change-deux-fois"],
)
def test_a_number_borne_by_one_position_only_still_settles_its_stop_move(
    identifier: int, ticket: int, noted: bool
) -> None:
    """``noted`` : l'identifiant a été noté avec la commande, signée sous un ticket déjà changé."""
    command = move(Ledger(), position_ticket=SHARED)
    held = replace(position("4540.00"), ticket=ticket, identifier=identifier)
    known = frozenset({identifier}) if noted else frozenset()
    settlement = settle_stop_move(command, (held,), known, identifier=identifier if noted else None)
    assert settlement.status is CommandStatus.SENT and settlement.closes


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("executed", [True, False], ids=["executee", "refusee"])
def test_a_settled_close_of_the_first_neither_settles_nor_frees_that_of_the_second(
    bench: Shared, kind: str, executed: bool
) -> None:
    """Deux fermetures signées sous le même numéro. La première a une issue ; la seconde n'est pas exécutée et sa
    réponse se perd : elle reste sans issue, et aucune autre ne part."""
    shared = bench.number_the_first(kind)
    close_the_first(bench, shared, executed=executed)
    bench.open_the_second(shared, kind)
    assert bench.feed.read()
    bench.decided(shared, RULE)
    bench.path.broker.script_send(Timeout(executed=False))
    bench.run_until_sent(2)
    lost = bench.sent[-1]
    assert bench.path.journal.status(lost.command_id) is CommandStatus.UNKNOWN
    assert lost.position_volume_lots is not None
    now = int(bench.clock.now().timestamp())
    query = ReconcileQuery(
        comment=lost.comment,
        magic=lost.magic,
        symbol=lost.symbol,
        volume=lost.position_volume_lots,
        window_start=now - 86_400,  # la fermeture de la première est dans la fenêtre
        window_end=now + 86_400,
    )
    assert not settles(reconcile(bench.path.broker, query))
    bench.run(40)
    assert bench.closed() == [shared, shared] and bench.held() == {shared}


def close_the_first(bench: Shared, shared: int, *, executed: bool) -> None:
    """Une fermeture de la première, exécutée ou refusée, puis sa sortie finie : elle n'est plus lue."""
    bench.decided(shared, STOP)
    if not executed:
        bench.path.broker.script_send(ForceRetcode(TradeRetcode.REJECT))
    bench.run_until_sent(1)
    if not executed:
        bench.stop_the_first()
    bench.run(12)
    assert bench.closed() == [shared] and bench.held() == frozenset() and bench.due() == 0


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("executed", [True, False], ids=["executee", "refusee"])
@PROCESS
def test_the_second_is_closed_for_its_own_reason(bench: Shared, kind: str, executed: bool, restarted: bool) -> None:
    """Une fermeture réglée de la première ne passe pas pour celle de la seconde."""
    shared = bench.number_the_first(kind)
    close_the_first(bench, shared, executed=executed)
    bench.open_the_second(shared, kind)
    if restarted:
        bench.restart()
        assert bench.recovery.rebuild()
    assert bench.feed.read()
    bench.decided(shared, RULE)
    bench.run(12)
    assert bench.reasons() == [STOP, RULE] and bench.held() == frozenset() and bench.due() == 0


# --- libère -----------------------------------------------------------------------------------------------------------


def noted(monkeypatch: pytest.MonkeyPatch, bench: ReleaseBench, identifier: int) -> None:
    """La base connaît cet identifiant pour le ticket de la commande : la signature d'une fermeture l'y a écrit."""
    read, identifiers = bench.base.moves, frozenset({identifier})

    def moves() -> StopMoves:
        found = read()
        return StopMoves(
            pending=tuple(replace(one, identifiers=identifiers) for one in found.pending),
            released=tuple(replace(one, identifiers=identifiers) for one in found.released),
        )

    monkeypatch.setattr(bench.base, "moves", moves)


def test_the_absence_of_the_second_never_frees_the_stop_move_of_the_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """Le déplacement a été signé sous le numéro commun, quand la première le portait. Elle est toujours ouverte, sous
    un autre ticket ; c'est la seconde, ouverte par l'ordre de ce numéro, qui a disparu. Une réponse en retard peut
    encore élargir le stop de la première : les entrées attendent."""
    bench = ReleaseBench()
    moved = bench.lost()
    noted(monkeypatch, bench, OPENED)
    bench.terminal.renumbered = [seen(900, OPENED)]
    for _ in range(5):
        bench.pair()
    assert not bench.released(moved) and not bench.entry_leaves()
    assert bench.exit_leaves()


def test_the_stop_move_is_freed_once_both_are_gone_and_holds_again_if_the_first_is_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bench = ReleaseBench()
    moved = bench.lost()
    noted(monkeypatch, bench, OPENED)
    bench.pair()
    assert bench.released(moved) and bench.entry_leaves()
    bench.terminal.renumbered = [seen(900, OPENED)]
    bench.pair()
    assert not bench.entry_leaves() and bench.exit_leaves()


@pytest.mark.parametrize(
    ("knows", "held", "frees"),
    [(True, OPENED, True), (True, 900, False), (False, OPENED, False)],
    ids=["autre-entree-prouvee", "origine-inconnue", "identifiant-non-note"],
)
def test_a_noted_identifier_frees_the_move_past_a_position_proven_to_be_another(
    monkeypatch: pytest.MonkeyPatch, knows: bool, held: int, frees: bool
) -> None:
    """Aucune entrée signée ne porte le ticket de la commande : il avait changé. L'identifiant noté retrouve la sienne.
    Une position ouverte d'une autre entrée, preuve à l'appui, ne retient alors plus rien ; d'origine inconnue, elle
    retient toujours."""
    bench = ReleaseBench()
    bench.base.signed = (entered(FIRST_OPENED), entered(OPENED))
    moved = bench.lost()
    if knows:
        noted(monkeypatch, bench, FIRST_OPENED)
    bench.terminal.renumbered = [seen(held)]
    for _ in range(5):
        bench.pair()
    assert bench.released(moved) is frees and bench.entry_leaves() is frees
    assert bench.exit_leaves()


@pytest.mark.parametrize("identifier", [SECOND, SHARED], ids=RENUMBERED_FIRST)
def test_the_end_of_the_first_never_ends_the_exit_of_the_second(identifier: int) -> None:
    exits = Readings()
    exits.read((SHARED, FIRST))
    exits.decided(STOP)
    exits.read((SHARED, identifier))
    exits.decided(RULE)
    for _ in range(3):
        assert RULE in exits.read((SHARED, identifier))
    exits.read()
    assert exits.read() == []  # deux lectures sans aucune des deux : tout est fini


# --- carnet -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("identifier", [SECOND, SHARED], ids=RENUMBERED_FIRST)
def test_a_decision_on_the_second_never_joins_the_exit_of_the_first(identifier: int) -> None:
    exits = Readings()
    exits.read((SHARED, FIRST))
    exits.decided(STOP)
    exits.read((SHARED, identifier))
    exits.decided(RULE)
    assert exits.book.reasons(A, FIRST) == (STOP,)
    assert exits.due() == [STOP, RULE]


@pytest.mark.parametrize("identifier", [SECOND, SHARED], ids=RENUMBERED_FIRST)
def test_a_book_read_again_never_mixes_the_two_exits(identifier: int) -> None:
    """Deux sorties sous le même ticket, une raison de plus pour la seconde, puis la fin de la première. À chaque étape,
    le journal relu rend le carnet qui l'a écrit ; après un redémarrage, la seconde a encore ses deux raisons."""
    exits = Readings()
    exits.read((SHARED, FIRST))
    exits.decided(STOP)
    exits.read((SHARED, identifier))
    exits.decided(RULE)
    exits.decided(ALSO)
    assert exits.due() == [STOP, RULE]
    assert exits.read((SHARED, identifier)) == [RULE]  # seconde lecture sans la première : sa sortie seule est finie
    exits.same_once_reread()
    exits.restart()
    written = exits.decisions()
    assert exits.read((SHARED, identifier)) == [RULE]
    exits.decided(RULE)
    exits.decided(ALSO)
    assert exits.decisions() == written and exits.due() == [RULE]  # déjà portées : rien ne s'écrit


def reread(book: ExitBook, store: MemoryExitDutyStore) -> None:
    """Le journal relu range chaque ligne au même endroit : mêmes sorties, mêmes raisons, mêmes commandes."""
    again = ExitBook.load(store)
    assert again.open_duties() == book.open_duties()
    for duty in book.open_duties():
        named = {"identifier": duty.position_identifier}
        assert again.reasons(A, duty.position_ticket, **named) == book.reasons(A, duty.position_ticket, **named)


BOTH = [PositionNumbers(ticket=900, identifier=FIRST), PositionNumbers(ticket=SHARED, identifier=SECOND)]


def test_a_decision_written_late_without_its_identifier_is_ranked_as_the_journal_will_rank_it() -> None:
    """Décidée sous le numéro commun avant que la seconde soit lue, son écriture a manqué. Quand elle est reprise, le
    carnet a lu les deux ; la ligne, elle, ne nomme toujours personne : elle rejoint la seule sortie connue. La seconde
    n'est pas perdue : sa règle se redécide à la lecture suivante, avec son identifiant."""
    store = MemoryExitDutyStore()
    book = ExitBook(store)
    book.decide(A, SHARED, STOP, now=NOW, identifier=FIRST)
    book.adopt(ExitOpened(account_ref=A, position_ticket=SHARED, reason=RULE, at=NOW))
    book.learn(A, BOTH)
    assert book.confirm_next(A) is not None
    reread(book, store)
    assert [duty.position_identifier for duty in book.open_duties(A)] == [FIRST]
    book.decide(A, SHARED, RULE, now=NOW)
    reread(book, store)
    assert [duty.position_identifier for duty in book.open_duties(A)] == [FIRST, SECOND]


class Failing(MemoryExitDutyStore):
    """``refuse`` : combien d'écritures échouent encore."""

    refuse = 0

    def append(self, event: ExitEvent) -> int:
        if self.refuse:
            self.refuse -= 1
            raise ExitStoreError("journal indisponible")
        return super().append(event)


@pytest.mark.parametrize("failures", [0, 1, 2], ids=["ecrit", "premiere-ligne-refusee", "deux-refus"])
def test_a_first_exit_decided_before_any_reading_is_named_before_the_second_opens(failures: int) -> None:
    """Son identifiant n'est connu qu'en mémoire. Il s'écrit avant l'ouverture de la seconde ; si cette ligne échoue,
    l'ouverture attend derrière elle, dans l'ordre, et rien ne se perd."""
    store = Failing()
    book = ExitBook(store)
    book.decide(A, SHARED, STOP, now=NOW)
    book.learn(A, [PositionNumbers(ticket=SHARED, identifier=FIRST)])
    book.learn(A, BOTH)
    store.refuse = failures
    if failures:
        with pytest.raises(ExitStoreError):
            book.decide(A, SHARED, RULE, now=NOW)
        assert [type(event) for event in book.unconfirmed(A)] == [ReasonAdded, ExitOpened]
        while store.refuse:
            with pytest.raises(ExitStoreError):
                book.confirm_next(A)
        while book.confirm_next(A) is not None:
            pass
    else:
        book.decide(A, SHARED, RULE, now=NOW)
    assert [(duty.position_identifier, duty.reason) for duty in book.open_duties(A)] == [(FIRST, STOP), (SECOND, RULE)]
    reread(book, store)
    for identifier in (FIRST, SECOND):
        book.issued(A, identifier, IssuedExit(command_id=uuid4(), expires_at=NOW), now=NOW)
        reread(book, store)
    assert [len(duty.commands) for duty in book.open_duties(A)] == [1, 1]


def test_a_line_that_follows_an_opening_stays_with_it() -> None:
    """Deux décisions sous deux tickets d'une même position, avant toute lecture : deux sorties. Chaque ligne suivante
    rejoint la sienne, au carnet comme à la relecture."""
    store = MemoryExitDutyStore()
    book = ExitBook(store)
    book.decide(A, SHARED, STOP, now=NOW)
    book.decide(A, 900, RULE, now=NOW)
    book.learn(A, [PositionNumbers(ticket=900, identifier=SHARED)])
    for ticket, expected in ((900, [0, 1]), (SHARED, [1, 1])):
        book.issued(A, ticket, IssuedExit(command_id=uuid4(), expires_at=NOW), now=NOW)
        assert [len(duty.commands) for duty in book.open_duties(A)] == expected
    reread(book, store)


def test_the_book_keeps_the_numbers_and_the_commands_of_each() -> None:
    book = ExitBook(MemoryExitDutyStore())
    book.decide(A, SHARED, STOP, now=NOW, identifier=FIRST)
    book.issued(A, FIRST, IssuedExit(command_id=uuid4(), expires_at=NOW + timedelta(seconds=30)), now=NOW)
    book.learn(A, [PositionNumbers(ticket=SHARED, identifier=SECOND)])
    assert book.known(A, FIRST) == {SHARED, FIRST}
    second = book.decide(A, SHARED, RULE, now=NOW, identifier=SECOND)
    assert (second.position_identifier, second.reason, second.commands) == (SECOND, RULE, ())


@pytest.mark.parametrize("changed", [False, True], ids=["ticket-egal", "ticket-change"])
def test_every_line_written_after_a_reading_carries_the_identifier(bench: Shared, changed: bool) -> None:
    """Même égal au ticket : sans lui, une ligne veut dire « jamais lu », et un seul numéro commun suffirait."""
    if changed:
        bench.path.broker.change_ticket(bench.identifier)
    assert bench.recovery.rebuild() and bench.feed.read()
    (ticket,) = bench.held()
    bench.decided(ticket, STOP)
    bench.decided(ticket, ALSO)
    bench.run(12)
    events = bench.recovery._store.events()
    assert {type(event) for event in events} == {ExitOpened, ReasonAdded, CommandIssued, ExitDone}
    assert {event.position_identifier for event in events} == {bench.identifier}
    for event in events:
        kind, body = encode(event)
        assert decode(kind, body, event_id=event.event_id) == event


@pytest.mark.parametrize("identifier", [SHARED, FIRST], ids=["ticket-egal", "ticket-change"])
def test_a_command_notes_the_identifier_read_since_the_decision(identifier: int) -> None:
    store = MemoryExitDutyStore()
    book = ExitBook(store)
    book.decide(A, SHARED, STOP, now=NOW)
    book.learn(A, [PositionNumbers(ticket=SHARED, identifier=identifier)])
    book.issued(A, SHARED, IssuedExit(command_id=uuid4(), expires_at=NOW), now=NOW)
    (duty,) = ExitBook.load(store).open_duties(A)
    assert duty.position_identifier == identifier


def test_two_waits_under_one_ticket_do_not_erase_each_other() -> None:
    """La seconde est lue à chaque fois ; l'attente de la première continue."""
    clock, mono, watch = FixedClock(NOW), Mono(100.0), AbsenceWatch()
    for expected in (False, True):
        reading = read_snapshot(Reader(renumbered(SHARED, SECOND)), account_ref=A, clock=clock, monotonic=mono)
        assert (watch.observe(A, SHARED, reading, position_identifier=FIRST) is not None) is expected
        assert watch.observe(A, SHARED, reading, position_identifier=SECOND) is None
        clock.advance(10)
        mono.value += 10.0


@pytest.mark.parametrize("ends", ["parait", "oubliee"])
def test_a_first_reading_forgotten_never_counts_for_a_later_exit(ends: str) -> None:
    """Une sortie décidée sans identifiant commence son attente, puis la position paraît, ou l'attente finit. Une sortie
    suivante du même ticket recommence : il lui faut ses deux lectures."""
    clock, mono, watch = FixedClock(NOW), Mono(100.0), AbsenceWatch()

    def absent(*held: BrokerPosition, identifier: int | None = None) -> bool:
        reading = read_snapshot(Reader(*held), account_ref=A, clock=clock, monotonic=mono)
        clock.advance(10)
        mono.value += 10.0
        return watch.observe(A, SHARED, reading, position_identifier=identifier) is not None

    assert not absent()
    if ends == "parait":
        assert not absent(renumbered(SHARED, SECOND), identifier=SECOND)
    else:
        watch.forget(A, SHARED, SECOND)
    assert [absent(), absent()] == [False, True]


# --- garde-fou : un identifiant jamais lu -----------------------------------------------------------------------------


@pytest.mark.parametrize("identifier", [SHARED, SECOND], ids=["ticket-egal", "ticket-change"])
@PROCESS
def test_a_position_whose_identifier_was_never_read_is_never_said_gone(identifier: int, restarted: bool) -> None:
    """La sortie se décide avant toute lecture. La position lue sous ce ticket est la sienne, ou peut l'être. Au
    journal, une ligne sans identifiant veut dire « jamais lu », jamais « égal au ticket »."""
    exits = Readings()
    exits.decided(STOP)
    if restarted:
        exits.restart()
    assert [exits.read((SHARED, identifier)) for _ in range(4)] == [[STOP]] * 4


def test_of_two_positions_that_may_be_the_one_sought_none_is_chosen() -> None:
    """Décidée avant toute lecture, puis deux positions lues sous son seul numéro connu : le carnet n'en retient aucune,
    et la sortie reste due."""
    exits = Readings()
    exits.decided(STOP)
    assert [exits.read((SHARED, SECOND), (900, SHARED)) for _ in range(3)] == [[STOP]] * 3
    (duty,) = exits.book.open_duties(A)
    assert duty.position_identifier is None


def test_a_renumbered_position_decided_before_any_reading_is_closed_once(bench: Shared) -> None:
    ticket = bench.path.broker.change_ticket(bench.identifier)
    bench.decided(ticket, STOP)
    bench.run(12)
    assert bench.closed() == [ticket] and bench.held() == frozenset() and bench.due() == 0
