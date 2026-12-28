"""Le carnet des sorties ne se relit pas après un démarrage : une alerte nomme tout ce qui ne peut pas se fermer.

Sans lui, aucune fermeture ni annulation ne part, et rien ne dit lesquelles étaient dues avant (ADR 0058, § 8). L'alerte
ne change aucune décision. Même banc que ``test_xm_exit_write_refused``. Résultat ``SIMULATED``, qui ne mesure rien.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from decimal import Decimal

import pytest
from structlog.testing import capture_logs

from tests.control_service_support import A
from tests.factories import NOW
from tests.unit.test_control_service_exit_recovery import B
from tests.unit.test_exit_alerts import Watch
from tests.unit.test_mt5_reconcile import order
from tests.unit.test_xm_exit_put_off import protected_position
from tests.unit.test_xm_exit_write_refused import A_MINUTE, RefusingBook, book, everything, world
from tests.unit.test_xm_recovery_fake_broker import (
    ENOUGH,
    Fault,
    Moment,
    Program,
    Terminal,
    World,
    closed_once,
    restarted,
)
from traderia.control.exit_book import ExitEvent, ExitStoreError, MemoryExitDutyStore
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.unread_book import AccountSeen
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ports import BrokerError, BrokerOrder, BrokerPosition, FixedClock
from traderia.mt5.errors import UnknownOrder, UnknownOrdersError

pytestmark = pytest.mark.unit
__all__ = ["book", "world"]  # les deux montages du premier fichier

NONE, AGAIN = "xm_exits.none_can_leave", "xm_exits.can_leave_again"
MISSING = ManagementReason.MISSING_STOP


def seen(*positions: int, orders: Iterable[int] = (), whole: bool = True) -> AccountSeen:
    return AccountSeen(positions=frozenset(positions), orders=frozenset(orders), orders_whole=whole)


def said(logs: Iterable[Mapping[str, object]], name: str = NONE) -> list[Mapping[str, object]]:
    return [log for log in logs if log["event"] == name]


@pytest.fixture
def watch() -> Watch:
    return Watch()


# --- la ligne seule ---------------------------------------------------------------------------------------------------


def test_it_speaks_after_sixty_seconds_then_every_five_minutes_until_the_book_is_read(watch: Watch) -> None:
    """Compté depuis le premier passage sans carnet, pas depuis la construction du service. La fin se dit une fois."""
    watch.wait(600)
    spoken: list[int] = []
    for second in range(0, 721):
        with capture_logs() as logs:
            watch.alerts.unread_book.unread(seen(7), decided=())
        spoken += [second for _ in said(logs)]
        watch.wait(1)
    assert spoken == [60, 360, 660]
    with capture_logs() as logs:
        watch.alerts.unread_book.read()
        watch.alerts.unread_book.read()
    assert logs == [{"event": AGAIN, "log_level": "info", "account_ref": A}]


def test_a_book_read_within_the_minute_says_nothing(watch: Watch) -> None:
    with capture_logs() as logs:
        watch.alerts.unread_book.unread(seen(7), decided={7})
        watch.wait(59)
        watch.alerts.unread_book.unread(seen(7), decided={7})
        watch.alerts.unread_book.read()
    assert logs == []


def test_one_line_names_every_position_every_order_and_what_was_decided(watch: Watch) -> None:
    watch.alerts.unread_book.unread(None, decided=())
    watch.wait(75)
    with capture_logs() as logs:
        watch.alerts.unread_book.unread(seen(9, 7, orders=(21, 20)), decided={9})
    assert logs == [
        {
            "event": NONE,
            "log_level": "critical",
            "account_ref": A,
            "position_tickets": [7, 9],
            "order_tickets": [20, 21],
            "decided": [9],
            "positions_read": True,
            "waited_seconds": 75,
        }
    ]


@pytest.mark.parametrize(
    ("shown", "decided", "speaks"),
    [
        pytest.param(seen(), (), False, id="compte-lu-vide"),
        pytest.param(seen(), (7,), True, id="vide-mais-une-fermeture-decidee"),
        pytest.param(seen(whole=False), (), True, id="un-ordre-peut-manquer"),
        pytest.param(seen(orders=(20,)), (), True, id="un-ordre-seul"),
        pytest.param(seen(7), (), True, id="une-position-seule"),
        pytest.param(None, (), True, id="rien-n-a-ete-lu"),
    ],
)
def test_only_an_account_read_empty_keeps_it_quiet(
    watch: Watch, shown: AccountSeen | None, decided: tuple[int, ...], speaks: bool
) -> None:
    watch.alerts.unread_book.unread(shown, decided=decided)
    watch.wait(60)
    with capture_logs() as logs:
        watch.alerts.unread_book.unread(shown, decided=decided)
    assert bool(said(logs)) is speaks


def test_without_a_reading_the_last_one_is_named_and_the_line_says_so(watch: Watch) -> None:
    """« Vide » lu avant ne vaut plus rien : le doute parle."""
    watch.alerts.unread_book.unread(seen(7, orders=(20,)), decided=())
    watch.wait(60)
    with capture_logs() as logs:
        watch.alerts.unread_book.unread(None, decided=())
    [line] = said(logs)
    assert (line["position_tickets"], line["order_tickets"], line["positions_read"]) == ([7], [20], False)
    watch.restarted()
    watch.alerts.unread_book.unread(seen(), decided=())
    watch.wait(60)
    with capture_logs() as logs:
        watch.alerts.unread_book.unread(None, decided=())
    assert len(said(logs)) == 1


def test_what_is_added_is_told_at_once_and_a_list_that_comes_and_goes_is_not(watch: Watch) -> None:
    watch.alerts.unread_book.unread(seen(7), decided=())
    watch.wait(60)
    told: list[str] = []
    for name, shown, decided in (
        ("premiere", seen(7), ()),
        ("rien-de-neuf", seen(7), ()),
        ("lecture-manquee", None, ()),
        ("une-position-de-plus", seen(7, 8), ()),
        ("une-decision-de-plus", seen(7, 8), (8,)),
        ("un-ordre-de-plus", seen(7, 8, orders=(20,)), (8,)),
        ("liste-absente", seen(7, 8, whole=False), (8,)),
        ("liste-revenue", seen(7, 8, orders=(20,)), (8,)),
        ("une-position-de-moins", seen(7, orders=(20,)), (8,)),
    ):
        with capture_logs() as logs:
            watch.alerts.unread_book.unread(shown, decided=decided)
        told += [name for _ in said(logs)]
        watch.wait(1)
    assert told == ["premiere", "une-position-de-plus", "une-decision-de-plus", "un-ordre-de-plus"]


# --- ce qui a été décidé ----------------------------------------------------------------------------------------------


def test_what_was_decided_is_written_or_not_and_belongs_to_one_account() -> None:
    """Trois sorts possibles : écrite, au sort inconnu, ou retenue derrière celle-là. Seule la dernière s'oublie quand
    plus aucune règle ne la demande : les deux autres partiront."""

    class Store(MemoryExitDutyStore):
        refuses = False

        def append(self, event: ExitEvent) -> int:
            if self.refuses:
                raise ExitStoreError("écriture refusée")
            return super().append(event)

    store = Store()
    recovery = ExitRecovery(store, FixedClock(NOW), accounts=frozenset({A, B}))
    assert recovery.decided_unread(A) == frozenset()
    recovery.exit_decided(A, 7, MISSING)
    recovery.exit_decided(B, 70, MISSING)
    store.refuses = True
    recovery.exit_decided(A, 8, MISSING)
    recovery.exit_decided(A, 9, MISSING)
    recovery.exit_decided(B, 80, MISSING)
    assert recovery.decided_unread(A) == {7, 8, 9} and recovery.decided_unread(B) == {70, 80}
    recovery.all_decided(A)
    assert recovery.decided_unread(A) == {7, 8} and recovery.decided_unread(B) == {70, 80}


# --- la boucle entière ------------------------------------------------------------------------------------------------


def test_every_position_is_named_until_the_book_is_read_then_the_close_leaves(world: World, book: RefusingBook) -> None:
    """Une position à fermer, et une ouverte à la main : la seconde ne se ferme pas, mais elle se nomme."""
    ticket, by_hand = world.hold(), protected_position(world, magic=0)
    program, book.unreadable = Program(world), True
    with capture_logs() as logs:
        assert program.run(A_MINUTE)
    line = said(logs)[-1]
    assert line["position_tickets"] == sorted({ticket, by_hand}) and line["decided"] == [ticket]
    assert line["positions_read"] is True and line["log_level"] == "critical"
    assert world.requests == [] and said(logs, AGAIN) == []
    book.unreadable = False
    with capture_logs() as logs:
        assert program.run(ENOUGH)
    assert len(said(logs, AGAIN)) == 1 and said(logs) == []
    assert world.closes() == {ticket: 1} and world.held() == {by_hand}


def test_a_close_decided_before_the_restart_is_unknown_and_its_position_is_named(
    world: World, book: RefusingBook, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le programme meurt juste après l'avoir inscrite. Sa raison disparaît : le programme neuf ne la décide pas, et
    seul le carnet, qu'il ne lit pas, la connaît. Relu, elle part."""
    ticket, program = world.hold(), Program(world)
    world.faults = {Moment.DECIDED: Fault.KILLED}
    assert not program.until_it_fails()
    assert book.opened() == [ticket]
    read = Terminal.positions

    def protected(
        terminal: Terminal, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        found = read(terminal, symbol=symbol, magic=magic, comment=comment)
        return tuple(replace(one, stop_loss=one.open_price - Decimal(5)) for one in found)

    monkeypatch.setattr(Terminal, "positions", protected)
    book.unreadable, program = True, restarted(world)
    with capture_logs() as logs:
        assert program.run(A_MINUTE)
    [line] = said(logs)
    assert (line["position_tickets"], line["decided"]) == ([ticket], []) and world.requests == []
    assert "exit_alert.overdue" not in {log["event"] for log in logs}
    book.unreadable = False
    assert program.run(ENOUGH)
    closed_once(world, program, ticket)


def test_decisions_the_base_also_refuses_are_all_named(world: World, book: RefusingBook) -> None:
    tickets, program = {world.hold(), world.hold()}, Program(world)
    book.refuses, book.unreadable = everything, True
    with capture_logs() as logs:
        assert program.run(A_MINUTE)
    assert said(logs)[-1]["decided"] == sorted(tickets) and world.requests == []


RESTING = order(5, done=False)
STRANGE = UnknownOrdersError(readable=(RESTING,), unknown={21: UnknownOrder.STOP_LIMIT})


@pytest.mark.parametrize(
    ("answer", "named"),
    [
        pytest.param((RESTING,), [5], id="un-ordre"),
        pytest.param(STRANGE, [5, 21], id="un-ordre-inconnu"),
        pytest.param(BrokerError("liste refusée"), [], id="liste-absente"),
    ],
)
def test_without_any_position_an_order_or_a_missing_list_is_told(
    world: World,
    book: RefusingBook,
    monkeypatch: pytest.MonkeyPatch,
    answer: tuple[BrokerOrder, ...] | Exception,
    named: list[int],
) -> None:
    """L'annulation d'un ordre attend le carnet, elle aussi. Une liste qui manque ne prouve pas un compte vide."""

    def listed(*_args: object, **_kwargs: object) -> tuple[BrokerOrder, ...]:
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(Terminal, "open_orders", listed)
    program, book.unreadable = Program(world), True
    with capture_logs() as logs:
        assert program.run(A_MINUTE)
    [line] = said(logs)
    assert (line["position_tickets"], line["order_tickets"], line["positions_read"]) == ([], named, True)


def test_an_empty_account_says_nothing_of_it(world: World, book: RefusingBook) -> None:
    """Rien n'attend. Le carnet illisible se dit toujours, à chaque passage."""
    program, book.unreadable = Program(world), True
    with capture_logs() as logs:
        assert program.run(A_MINUTE)
    assert said(logs) == [] and said(logs, "exit_journal_unreadable")


def test_a_base_cut_from_the_start_is_told_without_any_list(world: World) -> None:
    """Rien n'a pu se lire : la ligne le dit, et ne prétend pas que le compte est vide."""
    world.hold()
    world.base_lost, program = True, Program(world)
    with capture_logs() as logs:
        assert program.run(A_MINUTE)
    [line] = said(logs)
    assert (line["position_tickets"], line["positions_read"]) == ([], False)


def test_a_book_read_at_once_never_speaks_of_it(world: World) -> None:
    ticket, program = world.hold(), Program(world)
    with capture_logs() as logs:
        assert program.run(ENOUGH)
    assert said(logs) == [] and said(logs, AGAIN) == []
    closed_once(world, program, ticket)
