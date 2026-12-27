"""Une sortie n'attend pas la fermeture d'une autre position (ADR 0048, amendement 2, partie A, points 3 et 7).

Une première fermeture est restée sans issue. Une seconde position est ouverte, qui n'a peut-être jamais été lue en même
temps que la première : si elle vient, preuve à l'appui, d'une **autre** entrée signée, elle se ferme tout de suite, y
compris après un redémarrage. Si elle vient de la même entrée, ou si l'on ne sait pas, elle attend l'issue.

Et un défaut sur une position ne retient aucune autre sortie.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path as FsPath
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from tests.control_service_support import A
from tests.simulated_service_support import Bench as ServiceBench
from tests.simulation_support import SESSION
from tests.stop_move_release_support import Entry, entered
from tests.unit.test_exit_follows_its_position import Renumbered
from traderia.control.position_identity import PositionNumbers
from traderia.control.position_origin import SignedEntry
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.core.contracts.enums import CommandStatus, ManagementReason, Side
from traderia.core.ports import BrokerDeal, BrokerError, TradeRetcode
from traderia.mt5.fake_broker import ForceRetcode, LoseResponse
from traderia.runtime.position_origins import BrokerOrigins
from traderia.runtime.simulated_stores import SimulatedStores
from traderia.storage.db.records import PositionTickets, RecordIntegrityError

pytestmark = pytest.mark.unit

LOTS = Decimal("0.02")


class Entries(Renumbered):
    """Le banc des sorties, avec les entrées signées du compte et le numéro d'ordre rendu pour chacune."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> None:
        super().__init__(monkeypatch, tmp_path)
        (held,) = self.path.broker.positions()
        (command_id,) = self.path.journal.moves
        self.symbol = held.symbol
        self.first = Entry(
            command_id=command_id,
            symbol=held.symbol,
            side=held.side,
            volume_lots=held.volume,
            stop_loss=held.stop_loss or Decimal(0),
            order_tickets=frozenset({held.identifier}),
        )
        assert held.comment == self.first.comment  # la vraie entrée du banc
        self.signed: list[SignedEntry] = [self.first]
        self.read: Callable[[str], list[SignedEntry]] = lambda _: self.signed
        self.asked = 0
        self.restart()

    def entries(self, account_ref: str) -> list[SignedEntry]:
        assert account_ref == A
        self.asked += 1
        return self.read(account_ref)

    def restart(self) -> None:
        super().restart()
        origins = BrokerOrigins(self.path.broker, self.entries)
        self.recovery = ExitRecovery(self.recovery._store, self.clock, accounts=frozenset({A}), origins=origins)
        self.sender._recovery = self.exits._recovery = self.feed._recovery = self.recovery
        self.issuer()._book._recovery = self.recovery

    def open(self, entry: Entry | None = None, *, comment: str | None = None, volume: Decimal = LOTS) -> int:
        """Une position s'ouvre ; ``entry`` : l'entrée signée dont son ordre porte le commentaire et les valeurs."""
        side = Side.BUY if entry is None else entry.side
        return self.path.broker.inject_position(
            self.symbol,
            side,
            volume,
            stop_loss=self.stop(side),
            magic=self.magic,
            comment=("" if entry is None else entry.comment) if comment is None else comment,
        )

    def stop(self, side: Side) -> Decimal:
        return Decimal("1990") if side is Side.BUY else Decimal("2010")

    def another(self, side: Side = Side.BUY) -> Entry:
        """Une autre entrée signée, dont la réponse du courtier s'est perdue."""
        entry = entered(symbol=self.symbol, side=side, volume_lots=LOTS, stop_loss=self.stop(side))
        self.signed.append(entry)
        return entry

    def answered(self, ticket: int, side: Side = Side.BUY) -> None:
        """Une autre entrée signée, dont le courtier a rendu ce numéro d'ordre."""
        self.signed.append(entered(ticket, symbol=self.symbol, side=side, volume_lots=LOTS, stop_loss=self.stop(side)))

    def lose_the_answer_of_an_executed_close(self) -> None:
        self.path.broker.script_send(LoseResponse())
        self.run_until_sent(1)
        assert self.path.journal.status(self.sent[0].command_id) is CommandStatus.UNKNOWN
        assert self.path.broker.positions() == ()

    def closed(self) -> list[int]:
        return [command.position_ticket or 0 for command in self.sent]


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> Entries:
    return Entries(monkeypatch, tmp_path)


# --- une autre entrée signée : rien à attendre ------------------------------------------------------------------------


@pytest.mark.parametrize("side", list(Side))
@pytest.mark.parametrize("answer", ["rendue", "perdue"])
@pytest.mark.parametrize("restarted", [False, True], ids=["meme-processus", "redemarre"])
def test_a_position_of_another_entry_never_read_with_the_first_is_closed(
    bench: Entries, side: Side, answer: str, restarted: bool
) -> None:
    bench.lose_the_answer_of_an_executed_close()
    if answer == "perdue":
        second = bench.open(bench.another(side))
    else:
        second = bench.open(entered(side=side))
        bench.answered(second, side)
    if restarted:
        bench.restart()
    bench.run(12)
    assert bench.closed() == [bench.identifier, second]
    assert bench.path.broker.positions() == () and bench.due() == 0


def test_a_position_read_with_the_first_only_after_its_close_left_survives_a_restart(bench: Entries) -> None:
    """La première est encore ouverte, sa fermeture est sans issue ; la seconde s'ouvre et se lit avec elle. Puis la
    première disparaît et le processus redémarre : le carnet relu ne sait plus qu'elles étaient deux."""
    bench.lose_the_first_close()
    second = bench.open(entered(side=Side.SELL), comment="")
    bench.answered(second, Side.SELL)
    assert bench.feed.read() and len(bench.path.broker.positions()) == 2
    under = bench.first.stop_loss - 1
    bench.path.broker.push_tick(bench.symbol, under, under)  # son stop ferme la première, chez le courtier
    assert [held.ticket for held in bench.path.broker.positions()] == [second]
    bench.restart()
    bench.run(12)
    assert bench.closed() == [bench.identifier, second]
    assert bench.path.broker.positions() == () and bench.due() == 0


def test_the_close_of_another_entry_leaves_at_the_first_pass(bench: Entries) -> None:
    bench.lose_the_answer_of_an_executed_close()
    second = bench.open()
    bench.answered(second)
    bench.run(2)
    assert bench.closed() == [bench.identifier, second]


# --- la même entrée, ou un doute : la seconde attend ------------------------------------------------------------------


def held_back(bench: Entries) -> None:
    sends = bench.path.broker.send_count
    bench.run(40)
    assert bench.closed() == [bench.identifier] and bench.path.broker.send_count == sends
    assert len(bench.path.broker.positions()) == 1 and bench.due() >= 1


@pytest.mark.parametrize("comment_kept", [False, True], ids=["commentaire-perdu", "commentaire-garde"])
@pytest.mark.parametrize("restarted", [False, True], ids=["meme-processus", "redemarre"])
def test_the_same_position_reopened_still_waits(bench: Entries, comment_kept: bool, restarted: bool) -> None:
    bench.lose_the_first_close()
    bench.another()
    bench.reopen(comment_kept=comment_kept)
    if restarted:
        bench.restart()
    held_back(bench)


@pytest.mark.parametrize("case", ["sans-entree", "autre-volume", "notre-commentaire", "premiere-non-tracee"])
def test_a_position_nobody_can_name_waits(bench: Entries, case: str) -> None:
    bench.lose_the_answer_of_an_executed_close()
    other = bench.another()
    if case == "sans-entree":
        bench.open()
    elif case == "autre-volume":
        bench.open(other, volume=Decimal("0.03"))
    elif case == "notre-commentaire":  # le moindre signe de la première entrée suffit à douter
        bench.answered(bench.open(comment=bench.first.comment))
    else:  # le numéro d'ordre de la première entrée n'a jamais été écrit
        bench.signed[0] = entered(symbol=bench.symbol)
        bench.answered(bench.open())
    held_back(bench)


@pytest.mark.parametrize("error", [OperationalError("SELECT", {}, Exception()), RecordIntegrityError("altérée")])
def test_entries_that_cannot_be_read_prove_nothing_then_the_next_pass_reads_them(
    bench: Entries, error: Exception
) -> None:
    bench.lose_the_answer_of_an_executed_close()
    second = bench.open()
    bench.answered(second)

    def refuse(_account_ref: str) -> list[SignedEntry]:
        raise error

    healthy, bench.read = bench.read, refuse
    with capture_logs() as logs:
        held_back(bench)
    assert "runtime.position_origin_unread" in [log["event"] for log in logs]
    bench.read = healthy
    bench.run(3)
    assert bench.closed() == [bench.identifier, second]


@pytest.mark.parametrize("reading", ["history_orders", "history_deals"])
def test_a_history_that_cannot_be_read_proves_nothing(
    bench: Entries, monkeypatch: pytest.MonkeyPatch, reading: str
) -> None:
    bench.lose_the_answer_of_an_executed_close()
    bench.open(bench.another())

    def refuse(*_: Any, **__: Any) -> Any:
        raise BrokerError("historique illisible")

    monkeypatch.setattr(bench.path.broker, reading, refuse)
    held_back(bench)


@pytest.mark.parametrize("elsewhere", [False, True], ids=["aucune-transaction", "autre-position"])
def test_an_opening_order_whose_deals_do_not_name_the_position_proves_nothing(
    bench: Entries, monkeypatch: pytest.MonkeyPatch, elsewhere: bool
) -> None:
    """Dès que la transaction se lit et nomme cette position, la fermeture part."""
    bench.lose_the_answer_of_an_executed_close()
    second = bench.open(bench.another())
    genuine = bench.path.broker.history_deals

    def altered(start: int, end: int) -> tuple[BrokerDeal, ...]:
        return tuple(replace(deal, position_ticket=second + 1) for deal in genuine(start, end)) if elsewhere else ()

    monkeypatch.setattr(bench.path.broker, "history_deals", altered)
    held_back(bench)
    monkeypatch.setattr(bench.path.broker, "history_deals", genuine)
    bench.run(3)
    assert bench.closed() == [bench.identifier, second]


def test_only_the_positions_asked_about_are_told(bench: Entries) -> None:
    """Une position ouverte depuis la lecture attend la suivante."""
    second, third = bench.open(), bench.open()
    for ticket in (second, third):
        bench.answered(ticket)
    origins = BrokerOrigins(bench.path.broker, bench.entries)
    asked = frozenset({PositionNumbers(ticket=second, identifier=second)})
    assert origins.others(A, [frozenset({bench.identifier})], asked) == (asked,)


def test_several_doubts_share_one_reading(bench: Entries) -> None:
    """Une base lente ne se paie qu'une fois par lecture des positions, quel que soit le nombre de sorties."""
    assert bench.recovery.rebuild()
    book = bench.recovery.book
    assert book is not None
    for ticket in (901, 902, 903):
        bench.recovery.exit_decided(A, ticket, ManagementReason.HOLDING_RULE)
    assert bench.feed.read() and bench.asked == 1
    assert {duty.position_ticket for duty in book.open_duties(A)} >= {901, 902, 903}


def test_nothing_is_read_without_a_doubt(bench: Entries) -> None:
    bench.run(12)
    assert bench.closed() == [bench.identifier] and bench.asked == 0


def test_the_service_gives_the_signed_entries_to_its_exits(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> None:
    """Une sortie due pour une position qui n'est plus lue, et une autre, ouverte par une entrée signée : la première
    finit, comme si l'autre n'existait pas."""
    signed: list[SignedEntry] = [entered(999)]

    class Service(ServiceBench):
        def stores(self) -> SimulatedStores:
            return replace(super().stores(), entries=lambda _: signed)

    bench = Service(monkeypatch, tmp_path)
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.publish(SESSION)
    bench.run(running, 4)
    (held,) = running.account.broker.positions()
    recovery = running.account.steps._parts.recovery
    recovery.exit_decided(SESSION, 999, ManagementReason.HOLDING_RULE)

    def due() -> list[int | None]:
        assert recovery.book is not None
        return [duty.position_ticket for duty in recovery.book.open_duties(SESSION)]

    bench.run(running, 12)
    assert due() == [999]  # l'entrée de la position lue n'est pas encore connue : un doute
    signed.append(entered(held.identifier))
    bench.run(running, 12)
    assert due() == []
    running.close()


# --- un défaut sur une position ne retient aucune autre sortie --------------------------------------------------------


def two_exits(bench: Entries) -> tuple[int, int]:
    """Deux positions à fermer, dont la première a changé de ticket : la base est lue pour elle."""
    second = bench.open()
    bench.answered(second)
    return bench.path.broker.change_ticket(bench.identifier), second


def test_a_close_without_outcome_under_a_shared_ticket_still_holds(bench: Entries) -> None:
    """La base connaît le ticket sous deux identifiants : une fermeture sans issue de l'autre position retient."""
    bench.lose_the_answer_of_an_executed_close()
    second = bench.open()
    bench.answered(second)
    renumbered = bench.path.broker.change_ticket(second)
    bench.tickets.tickets.add((A, renumbered, bench.identifier))
    held_back(bench)


@pytest.mark.parametrize("restarted", [False, True], ids=["meme-processus", "redemarre"])
def test_a_ticket_the_base_knows_for_another_position_holds_no_exit(bench: Entries, restarted: bool) -> None:
    renumbered, second = two_exits(bench)
    bench.tickets.tickets.add((A, renumbered, 77))
    for _ in range(2):  # la première fermeture de chaque position est refusée : chacune se signe deux fois
        bench.path.broker.script_send(ForceRetcode(TradeRetcode.REJECT))
    if restarted:
        bench.restart()
    with capture_logs() as logs:
        bench.run(12)
    assert sorted(bench.closed()) == sorted([renumbered, second] * 2)
    assert bench.path.broker.positions() == () and bench.due() == 0
    told = [log for log in logs if log["event"] == "management_command_ticket_of_another_position"]
    assert [(log["log_level"], log["position_ticket"]) for log in told] == [("critical", renumbered)]


def test_a_record_the_base_refuses_holds_its_own_exit_only(bench: Entries, monkeypatch: pytest.MonkeyPatch) -> None:
    renumbered, second = two_exits(bench)

    def refuse(*_: Any, **__: Any) -> PositionTickets:
        raise RecordIntegrityError("enregistrement altéré")

    monkeypatch.setattr(bench.tickets, "position_tickets", refuse)
    bench.run(12)
    assert bench.closed() == [second] and bench.due() == 1
    monkeypatch.undo()
    monkeypatch.setattr(bench.issuer(), "_store", bench.tickets)
    bench.run(12)
    assert bench.closed() == [second, renumbered] and bench.due() == 0
