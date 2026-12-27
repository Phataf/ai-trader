"""L'origine d'une position, sans retenir aucune sortie, et sans relire le courtier à chaque passage.

Le carnet demande pendant qu'il lit les positions ; le courtier ne se lit qu'après les fermetures sans doute, et sans
jamais attendre son quota.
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
from tests.fake_broker_support import FX, make_broker, quote
from tests.stop_move_release_support import Entry, entered, entry_deal, opening
from tests.unit.test_exit_among_signed_entries import Entries
from traderia.control.position_identity import PositionNumbers, numbers_of
from traderia.control.position_origin import SignedEntry
from traderia.control.proof_schedule import ProofSchedule
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.core.contracts.enums import Side
from traderia.core.ports import BrokerDeal, BrokerError, BrokerOrder, BrokerPosition
from traderia.mt5.quota_patience import QuotaPatience
from traderia.runtime.position_origins import OriginBroker
from traderia.runtime.spaced_origins import SpacedOrigins
from traderia.storage.db.records import RecordIntegrityError

pytestmark = pytest.mark.unit

PASS = 2  # secondes
GONE = frozenset({555})  # la position cherchée, qui n'est plus lue
NOTHING: tuple[frozenset[PositionNumbers], ...] = (frozenset(),)


class Bench:
    """Un compte : sa base, son courtier, et le temps."""

    def __init__(self) -> None:
        self.now = 1_000.0
        self.lost = Entry()  # une entrée dont la réponse s'est perdue
        self.signed: list[SignedEntry] = [entered(*GONE), self.lost]
        self.base_error: Exception | None = None
        self.broker_error: Exception | None = None
        self.quota_wait = 0.0  # secondes à attendre avant chaque lecture
        self.deals_wait = 0.0  # et avant la seconde, celle des transactions
        self.patience = QuotaPatience(self.sleep)
        self.reads = 0
        self._broker = make_broker()
        quote(self._broker, "1.10000", "1.10010")
        self.orders: list[BrokerOrder] = []
        self.deals: list[BrokerDeal] = []

        def positions() -> tuple[BrokerPosition, ...]:
            return self.held()  # relu à chaque appel : un essai remplace cette lecture

        self.origins = SpacedOrigins(
            self,
            positions,
            self.entries,
            schedule=ProofSchedule(lambda: self.now),
            brief=self.patience.brief,
        )

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def held(self) -> tuple[BrokerPosition, ...]:
        return self._broker.positions()

    def entries(self, account_ref: str) -> list[SignedEntry]:
        assert account_ref == A
        if self.base_error is not None:
            raise self.base_error
        return self.signed

    def history_orders(self, start: int, end: int) -> tuple[BrokerOrder, ...]:
        if self.quota_wait:
            self.patience(self.quota_wait)
        self.reads += 1
        if self.broker_error is not None:
            raise self.broker_error
        return tuple(self.orders)

    def history_deals(self, start: int, end: int) -> tuple[BrokerDeal, ...]:
        if self.deals_wait:
            self.patience(self.deals_wait)
        return tuple(self.deals)

    def open(self, entry: Entry | None = None) -> BrokerPosition:
        """Une position s'ouvre. ``entry`` : son ordre d'ouverture vient de cette entrée."""
        ticket = self._broker.inject_position(FX, Side.BUY, Decimal("0.05"), stop_loss=Decimal("1.09"))
        self.orders.append(opening(ticket, entry))
        self.deals.append(entry_deal(ticket))
        return next(one for one in self._broker.positions() if one.ticket == ticket)

    def ask(self) -> tuple[frozenset[PositionNumbers], ...]:
        read = frozenset(numbers_of(one) for one in self._broker.positions())
        return self.origins.others(A, [GONE], read)

    def passes(self, count: int) -> int:
        """Lectures du courtier pendant ces passages."""
        before = self.reads
        for _ in range(count):
            self.ask()
            self.origins.prove()
            self.now += PASS
        return self.reads - before

    def read_times(self, seconds: float) -> list[float]:
        """Quand le courtier est lu, depuis maintenant, à raison d'un passage toutes les deux secondes."""
        begun = self.now
        found = []
        while self.now - begun < seconds:
            if self.passes(1):
                found.append(self.now - PASS - begun)
        return found


@pytest.fixture
def bench() -> Bench:
    return Bench()


def test_asking_never_reads_the_broker(bench: Bench) -> None:
    bench.open(bench.lost)
    assert bench.ask() == NOTHING and bench.reads == 0


def test_a_proof_answers_the_next_question(bench: Bench) -> None:
    second = bench.open(bench.lost)
    bench.ask()
    assert bench.origins.prove()
    assert bench.ask() == (frozenset({numbers_of(second)}),) and bench.reads == 1


def test_forty_passes_without_a_change_read_the_broker_twice(bench: Bench) -> None:
    bench.open()  # personne ne sait d'où elle vient
    assert bench.passes(40) == 2
    assert bench.ask() == NOTHING


def test_nothing_is_read_when_nobody_asks(bench: Bench) -> None:
    bench.open(bench.lost)
    assert not bench.origins.prove()
    bench.ask()
    bench.origins.prove()
    bench.now += 600
    assert not bench.origins.prove() and bench.reads == 1  # le doute est levé : plus de question


@pytest.mark.parametrize("change", ["position", "entree", "numero"])
def test_a_change_reads_again_in_the_same_pass(bench: Bench, change: str) -> None:
    bench.open()
    assert bench.passes(3) == 1
    if change == "position":
        bench.open()
    elif change == "entree":
        bench.signed = [*bench.signed, Entry()]
    else:
        bench.signed = [bench.signed[0], replace(bench.lost, order_tickets=frozenset({9_999}))]
    assert bench.passes(1) == 1


def test_an_answer_is_never_given_to_another_question(bench: Bench) -> None:
    """La preuve d'hier ne vaut plus si une entrée signée s'ajoute : elle se refait d'abord."""
    second = bench.open(bench.lost)
    bench.ask()
    assert bench.origins.prove()
    bench.signed = [*bench.signed, Entry()]
    assert bench.ask() == NOTHING
    assert bench.origins.prove()
    assert bench.ask() == (frozenset({numbers_of(second)}),)


def test_a_broker_that_does_not_answer_is_asked_less_and_less(bench: Bench) -> None:
    bench.open(bench.lost)
    bench.broker_error = BrokerError("historique illisible")
    with capture_logs() as logs:
        read_at = bench.read_times(200)
    assert read_at == [0, 10, 30, 70, 130, 190]
    assert [log["event"] for log in logs] == ["runtime.position_origin_unread"] * len(read_at)
    bench.broker_error = None
    assert bench.passes(40) == 1  # puis une seule lecture suffit à le prouver
    assert bench.ask() != NOTHING


@pytest.mark.parametrize("late", ["ordre", "transactions"])
def test_a_late_history_is_read_again_after_ten_seconds(bench: Bench, late: str) -> None:
    bench.open(bench.lost)
    awaited: list[Any] = bench.orders if late == "ordre" else bench.deals
    kept = awaited.copy()
    awaited.clear()
    assert bench.read_times(6) == [0]
    awaited.extend(kept)  # arrivé quelques secondes après la première lecture
    assert bench.read_times(10) == [4] and bench.ask() != NOTHING


def test_a_position_missing_from_the_reading_is_not_an_answer(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    second = bench.open(bench.lost)
    monkeypatch.setattr(bench, "held", lambda: ())
    read = frozenset({numbers_of(second)})
    bench.origins.others(A, [GONE], read)
    assert not bench.origins.prove()
    monkeypatch.undo()
    bench.now += 10
    bench.origins.others(A, [GONE], read)
    assert bench.origins.prove()


def test_a_busy_quota_hands_back_at_once_and_stays_due(bench: Bench) -> None:
    bench.open(bench.lost)
    bench.quota_wait = 45
    at = bench.now
    for _ in range(3):
        bench.ask()
        assert not bench.origins.prove()
    assert (bench.now, bench.reads) == (at, 0)
    bench.quota_wait = 0
    bench.ask()
    assert bench.origins.prove() and bench.now == at  # ce n'était pas un échec : aucune attente


def test_a_proof_begun_then_refused_waits_before_it_is_paid_again(bench: Bench) -> None:
    """Sans attente, chaque place libérée repartirait dans la première lecture, et la seconde n'en trouverait jamais."""
    bench.open(bench.lost)
    bench.deals_wait = 45
    for _ in range(10):
        bench.ask()
        assert not bench.origins.prove()
    assert bench.reads == 1
    assert bench.read_times(40) == [10, 30]
    bench.deals_wait = 0
    bench.now += 60
    bench.ask()
    assert bench.origins.prove()


def test_a_short_wait_is_accepted(bench: Bench) -> None:
    bench.open(bench.lost)
    bench.quota_wait = 0.6
    bench.ask()
    assert bench.origins.prove()


@pytest.mark.parametrize("error", [OperationalError("SELECT", {}, Exception()), RecordIntegrityError("altérée")])
def test_an_unreadable_base_proves_nothing_and_reads_no_broker(bench: Bench, error: Exception) -> None:
    bench.open(bench.lost)
    bench.ask()
    bench.origins.prove()
    bench.base_error = error
    assert bench.ask() == NOTHING
    assert not bench.origins.prove() and bench.reads == 1


# --- avec le vrai carnet, le vrai émetteur et le faux courtier --------------------------------------------------------


class Quota:
    """L'historique du courtier, derrière un quota qui demande ``wait`` secondes d'attente."""

    def __init__(self, broker: OriginBroker, sleep: Callable[[float], None]) -> None:
        self.broker = broker
        self.patience = QuotaPatience(sleep)
        self.wait = 0.0

    def history_orders(self, start: int, end: int) -> tuple[BrokerOrder, ...]:
        self.patience(self.wait)
        return self.broker.history_orders(start, end)

    def history_deals(self, start: int, end: int) -> tuple[BrokerDeal, ...]:
        self.patience(self.wait)
        return self.broker.history_deals(start, end)


class Spaced(Entries):
    """Le banc des sorties, où la preuve se lit après les fermetures, comme dans la boucle XM."""

    def restart(self) -> None:
        super().restart()
        begun = self.clock.now()

        def elapsed() -> float:
            return (self.clock.now() - begun).total_seconds()

        self.quota = Quota(self.path.broker, self.clock.advance)
        self.origins = SpacedOrigins(
            self.quota,
            self.path.broker.positions,
            self.entries,
            schedule=ProofSchedule(elapsed),
            brief=self.quota.patience.brief,
        )
        store = self.recovery._store
        self.recovery = ExitRecovery(store, self.clock, accounts=frozenset({A}), origins=self.origins)
        self.sender._recovery = self.exits._recovery = self.feed._recovery = self.recovery
        self.issuer()._book._recovery = self.recovery

    def prove_then_close(self) -> bool:
        """Comme la boucle XM : la preuve, le carnet, puis les sorties qui attendaient, dans le même passage."""
        proven = self.origins.prove()
        self.recovery.recognise_again(A)
        self.loop.run_once()
        return proven


@pytest.fixture
def exits(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> Spaced:
    return Spaced(monkeypatch, tmp_path)


def test_a_proof_frees_the_waiting_close_at_the_same_instant(exits: Spaced) -> None:
    exits.lose_the_answer_of_an_executed_close()
    second = exits.open(exits.another())
    exits.loop.run_once()
    assert exits.closed() == [exits.identifier]  # le doute la retient, et rien n'a encore été lu
    at = exits.clock.now()
    assert exits.prove_then_close()
    assert exits.closed() == [exits.identifier, second] and exits.clock.now() == at


def test_a_busy_quota_holds_only_the_close_that_needs_the_history(exits: Spaced) -> None:
    """Quota épuisé pour une minute : la position dont le numéro est connu se ferme au même instant."""
    exits.lose_the_answer_of_an_executed_close()
    named = exits.open()
    exits.answered(named)
    unnamed = exits.open(exits.another())
    exits.loop.run_once()
    assert exits.closed() == [exits.identifier]
    exits.quota.wait = 45.0
    at = exits.clock.now()
    assert exits.prove_then_close()
    assert exits.closed() == [exits.identifier, named] and exits.clock.now() == at
    exits.quota.wait = 0.0
    assert exits.prove_then_close()
    assert exits.closed() == [exits.identifier, named, unnamed]


def test_without_a_proof_the_second_close_still_waits(exits: Spaced) -> None:
    exits.lose_the_answer_of_an_executed_close()
    exits.open()
    sends = exits.path.broker.send_count
    for _ in range(40):
        exits.run(1)
        assert not exits.origins.prove()
        exits.recovery.recognise_again(A)
    assert exits.closed() == [exits.identifier] and exits.path.broker.send_count == sends
    assert exits.due() >= 1


def test_the_same_position_reopened_is_never_taken_for_another(exits: Spaced) -> None:
    exits.lose_the_first_close()
    exits.another()
    exits.reopen(comment_kept=False)
    for _ in range(20):
        exits.run(1)
        exits.origins.prove()
        exits.recovery.recognise_again(A)
    assert exits.closed() == [exits.identifier]


def test_nothing_happens_before_the_first_reading(exits: Spaced) -> None:
    exits.restart()
    exits.recovery.recognise_again(A)  # ni carnet, ni lecture : rien à reconnaître, et rien ne lève
    exits.recovery.recognise_again("autre-compte")
    assert exits.asked == 0
