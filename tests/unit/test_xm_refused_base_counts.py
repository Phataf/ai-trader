"""La base répond, mais aucune fermeture ne peut être ni décidée, ni essayée : ce temps compte comme une base coupée,
et rien d'autre ne compte (ADR 0058, § 8).

Suite de ``test_xm_exit_write_refused``, sur le même banc. Résultat ``SIMULATED``, qui ne mesure rien.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping

import pytest
from sqlalchemy.exc import InternalError
from structlog.testing import capture_logs

from tests.control_path_support import MAGIC
from tests.unit.test_control_service_base_outage import CLOSE, MINUTE
from tests.unit.test_control_service_base_outage import PASS as TEN_SECONDS
from tests.unit.test_control_service_base_outage import Bench as Rule
from tests.unit.test_mt5_reconcile import order
from tests.unit.test_runtime_xm_failures import AnswerError, caused
from tests.unit.test_xm_exit_put_off import protected_position
from tests.unit.test_xm_exit_write_refused import (
    READ_ONLY,
    RefusingBook,
    book,
    everything,
    nothing,
    world,
    writes_refused,
)
from tests.unit.test_xm_recovery_fake_broker import (
    ENOUGH,
    PASS,
    CommandsInBase,
    Lease,
    Program,
    SignedInBase,
    Terminal,
    World,
)
from traderia.control.exit_book import ExitDone
from traderia.control_service.base_outage import LIMIT, WEEKEND_LIMIT
from traderia.control_service.exit_alerts import WaitCause
from traderia.control_service.xm_loop import XmState
from traderia.core.ports import BrokerDisconnectedError, BrokerError, BrokerOrder, TradeRetcode
from traderia.mt5.attested_positions import UnprovenReadingError
from traderia.mt5.fake_broker import ForceRetcode, Timeout
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.mt5.rate_limit import BudgetJournalError
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_steps import XmAccountSteps
from traderia.storage.db.budget import LeaseError, SharedBudgetUnavailableError
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit
__all__ = ["book", "world"]  # les deux montages du premier fichier

QUARTER = int(LIMIT.total_seconds()) // PASS  # passages
SOME = 5  # passages de marge, de part et d'autre de la limite


def reached(logs: Iterable[Mapping[str, object]]) -> bool:
    return "base_outage.limit_reached" in {log["event"] for log in logs}


def limit_reached_within(program: Program, passes: int) -> bool:
    with capture_logs() as logs:
        assert program.run(passes)
    return reached(logs)


def reaches_the_limit_on_time(program: Program, already: int = 0) -> None:
    """Ni avant les 15 minutes, ni longtemps après. ``already`` : passages déjà comptés."""
    assert not limit_reached_within(program, QUARTER - already - SOME)
    assert limit_reached_within(program, 2 * SOME)


def not_signed(_why: str) -> Exception:
    return InternalError("INSERT", {}, AnswerError("25006"))


def refusing(patch: pytest.MonkeyPatch, owner: type, name: str, kind: Callable[[str], Exception]) -> None:
    """La base répond, et refuse cet appel-là."""

    def refused(*_args: object, **_kwargs: object) -> None:
        raise caused(kind("refusé"), READ_ONLY)

    patch.setattr(owner, name, refused)


def terminal_lost(patch: pytest.MonkeyPatch) -> None:
    def lost(*_args: object, **_kwargs: object) -> None:
        raise BrokerDisconnectedError("liaison")

    patch.setattr(Terminal, "positions", lost)


def refused_once_by_the_broker(world: World) -> tuple[int, Program]:
    """Une fermeture due et notée au carnet. Le courtier l'a refusée de façon certaine : elle doit repartir."""
    ticket, program = world.hold(), Program(world)
    world.broker.script_send(ForceRetcode(TradeRetcode.REJECT))
    assert program.until(lambda: bool(world.requests))
    return ticket, program


# --- ce qui compte ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("cut", [0, 2], ids=["en-marche", "au-retour-d-une-coupure"])
def test_a_base_that_refuses_every_write_counts_as_a_cut_base(
    world: World, book: RefusingBook, monkeypatch: pytest.MonkeyPatch, cut: int
) -> None:
    """Au retour d'une coupure, le bail se prouve d'abord : refusé, le passage s'arrête avant toute lecture. En marche,
    c'est le quota de la lecture qui manque."""
    ticket, program = refused_once_by_the_broker(world)
    world.base_lost = bool(cut)
    assert program.run(cut)
    world.base_lost = False
    with writes_refused(book, monkeypatch):
        reaches_the_limit_on_time(program, cut)
    assert world.held() == {ticket} and world.closes() == {ticket: 1}
    assert program.run(ENOUGH)
    assert world.closes() == {ticket: 2} and world.held() == frozenset() and program.state is XmState.OPEN


@pytest.mark.parametrize(
    ("owner", "name", "kind"),
    [
        (Lease, "heartbeat", LeaseError),
        (XmAccountSteps, "_did", SharedBudgetUnavailableError),  # la vérification du compte
        (Terminal, "positions", SharedBudgetUnavailableError),
    ],
    ids=["bail", "compte", "quota"],
)
def test_each_refusal_before_the_exits_counts_alone(
    world: World, monkeypatch: pytest.MonkeyPatch, owner: type, name: str, kind: Callable[[str], Exception]
) -> None:
    """Au retour d'une coupure. Aucune fermeture n'est due, mais une position est ouverte : rien ne se déciderait plus
    pour elle."""
    ticket, program = protected_position(world, magic=MAGIC), Program(world)
    assert program.run(ENOUGH) and program.loop.view.exits_examined
    world.base_lost = True
    assert program.run(1)
    world.base_lost = False
    refusing(monkeypatch, owner, name, kind)
    reaches_the_limit_on_time(program)
    assert world.held() == {ticket} and world.requests == []


def test_a_book_that_cannot_be_read_counts_while_a_position_is_open(world: World, book: RefusingBook) -> None:
    ticket, program = world.hold(), Program(world)
    book.unreadable = True
    reaches_the_limit_on_time(program)
    book.unreadable = False
    assert program.run(ENOUGH)
    assert world.closes() == {ticket: 1} and world.held() == frozenset() and program.state is XmState.OPEN


@pytest.mark.parametrize("listed", [True, False], ids=["un-ordre", "liste-absente"])
def test_without_any_position_a_resting_order_is_enough(
    world: World, book: RefusingBook, monkeypatch: pytest.MonkeyPatch, listed: bool
) -> None:
    """Son annulation passe aussi par le carnet relu. Une liste qui manque ne prouve pas un compte vide."""

    def waiting(*_args: object, **_kwargs: object) -> tuple[BrokerOrder, ...]:
        if not listed:
            raise BrokerError("liste refusée")
        return (order(5, done=False),)

    monkeypatch.setattr(Terminal, "open_orders", waiting)
    book.unreadable = True
    reaches_the_limit_on_time(Program(world))


def test_a_close_decided_while_the_gateway_cannot_be_rebuilt_counts(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Elle s'inscrit au carnet, mais la passerelle fermée la retient avant tout essai."""
    program = Program(world)
    assert program.run(ENOUGH)
    refusing(monkeypatch, CommandsInBase, "expire_overdue", CommandJournalError)
    assert program.run(ENOUGH)  # le balayage échoue, et ferme la passerelle
    ticket = world.hold()
    reaches_the_limit_on_time(program)
    assert world.requests == [] and world.held() == {ticket}


def test_a_close_that_waits_behind_the_refused_end_of_another_counts(world: World, book: RefusingBook) -> None:
    first, program = world.hold(), Program(world)
    assert program.until(lambda: world.closes() == {first: 1})
    book.refuses = everything
    assert program.until(lambda: any(isinstance(event, ExitDone) for event in book.refused))
    assert not limit_reached_within(program, QUARTER + SOME)  # personne n'attend : la fin seule manque
    second = world.hold()
    reaches_the_limit_on_time(program)
    assert world.closes() == {first: 1} and world.held() == {second}


# --- ce qui ne compte pas ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("refusal", ["decision", "signature", "tout"])
def test_a_terminal_lost_after_one_refusal_never_counts(
    world: World, book: RefusingBook, monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    """La cause « base » reste en mémoire après l'essai qui l'a donnée. La base va bien depuis : elle ne compte plus."""
    ticket, program = world.hold(), Program(world)
    if refusal == "decision":
        book.refuses = everything
        assert program.until(lambda: bool(book.refused))
        book.refuses = nothing
    elif refusal == "signature":
        with monkeypatch.context() as once:
            refusing(once, SignedInBase, "put", not_signed)
            assert program.until(lambda: bool(book.opened()))
            assert program.run(1)
    else:
        assert program.run(1)
        with writes_refused(book, monkeypatch):
            assert program.run(SOME)
    terminal_lost(monkeypatch)
    assert not limit_reached_within(program, QUARTER + QUARTER // 3)
    assert world.held() == {ticket} and world.requests == []


def test_a_close_already_sent_does_not_count_behind_a_closed_gateway(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sa réponse est perdue : elle attend la relecture du courtier, et aucune autre ne partirait."""
    ticket, program = world.hold(), Program(world)
    world.broker.script_send(Timeout(executed=False))
    assert program.until(lambda: bool(world.requests))
    refusing(monkeypatch, CommandsInBase, "expire_overdue", CommandJournalError)
    assert not limit_reached_within(program, ENOUGH + QUARTER)
    assert world.closes() == {ticket: 1}


def test_a_broker_that_keeps_refusing_never_counts(world: World) -> None:
    """La base répond et écrit : la fermeture attend le courtier, et l'alerte des 60 secondes le dit."""
    ticket, program = world.hold(), Program(world)
    for _ in range(QUARTER):  # plus que le programme n'en essaiera
        world.broker.script_send(ForceRetcode(TradeRetcode.REJECT))
    assert not limit_reached_within(program, QUARTER + 2 * SOME)
    assert world.held() == {ticket} and world.closes()[ticket] > SOME


def test_an_empty_account_never_counts_for_an_unread_book(world: World, book: RefusingBook) -> None:
    program = Program(world)
    book.unreadable = True
    assert not limit_reached_within(program, QUARTER + SOME)


def test_nothing_counts_before_a_first_proof_since_the_launch(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.hold()
    program = Program(world)
    refusing(monkeypatch, Lease, "acquire", LeaseError)
    assert not limit_reached_within(program, QUARTER + SOME)


def test_a_base_that_accepts_again_starts_from_zero(
    world: World, book: RefusingBook, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un passage entier efface la durée : deux refus de quatorze minutes n'en font pas un de quinze."""
    protected_position(world, magic=MAGIC)
    program = Program(world)
    for _ in range(2):
        assert program.run(ENOUGH) and program.loop.view.exits_examined
        with writes_refused(book, monkeypatch):
            assert not limit_reached_within(program, QUARTER - 3 * SOME)


@pytest.mark.parametrize(
    ("error", "counts"),
    [
        (caused(LeaseError("refusé"), READ_ONLY), True),
        (caused(SharedBudgetUnavailableError("refusé"), LeaseError("bail non pris")), True),
        (BudgetJournalError("budget partagé indisponible"), True),
        (LeaseError("tenu par un autre programme"), False),
        (QuotaBusyError("occupé"), False),
        (BrokerError("refus"), False),
        (UnprovenReadingError("marge"), False),
    ],
    ids=["bail", "quota-refuse", "quota-absent", "bail-tenu", "quota-occupe", "courtier", "lecture-douteuse"],
)
def test_only_a_refusal_of_the_base_leaves_the_name_of_its_step(error: Exception, counts: bool) -> None:
    failures = XmFailures(account_ref="xm-demo-a", lease_taken=lambda: False)

    def step() -> bool:
        raise error

    assert not failures.done("positions", step)
    assert failures.base_refused({"positions"}) is counts and not failures.base_refused({"lease"})
    failures.begin()
    assert not failures.base_refused({"positions"})


# --- la règle seule ---------------------------------------------------------------------------------------------------


@pytest.fixture
def rule() -> Rule:
    return Rule()


def refused(rule: Rule, seconds: float) -> None:
    """Des passages refusés toutes les dix secondes : ``seconds`` séparent le premier du dernier."""
    rule.outage.refused()
    for _ in range(int(seconds / TEN_SECONDS)):
        rule.now += TEN_SECONDS
        rule.outage.refused()


def test_a_cut_then_refusals_add_up_in_both_orders(rule: Rule) -> None:
    rule.lost(7 * MINUTE)
    refused(rule, 4 * MINUTE)
    rule.lost(3 * MINUTE)
    assert rule.locks == 0
    refused(rule, MINUTE)
    assert rule.locks == 1


def test_a_refused_pass_says_nothing_of_its_own(rule: Rule) -> None:
    with capture_logs() as logs:
        refused(rule, 14 * MINUTE)
        assert logs == []
        refused(rule, MINUTE)
    assert [log["event"] for log in logs] == ["base_outage.limit_reached"]


def test_a_closed_market_keeps_the_duration_and_an_empty_account_is_spared(rule: Rule) -> None:
    refused(rule, 14 * MINUTE)
    rule.closed = rule.weekend = True  # cinq minutes suffiraient
    refused(rule, 20 * MINUTE)
    assert rule.locks == 0
    rule.closed = rule.weekend = False
    refused(rule, MINUTE - TEN_SECONDS)
    assert rule.locks == 0
    refused(rule, TEN_SECONDS)
    assert rule.locks == 1
    spared = Rule()
    spared.whole(empty=True)
    refused(spared, 2 * LIMIT.total_seconds())
    assert spared.locks == 0


def test_before_a_forbidden_weekend_five_minutes_are_enough(rule: Rule) -> None:
    rule.weekend = True
    refused(rule, WEEKEND_LIMIT.total_seconds() - TEN_SECONDS)
    assert rule.locks == 0
    refused(rule, TEN_SECONDS)
    assert rule.locks == 1


def test_a_close_too_slow_to_write_keeps_waiting_through_refused_passes(rule: Rule) -> None:
    rule.slow(10 * MINUTE)
    refused(rule, 4 * MINUTE)
    rule.whole()
    assert rule.locks == 0
    rule.slow(MINUTE, {CLOSE: WaitCause.BASE_SLOW})
    assert rule.locks == 1


def test_without_a_qualified_guardian_the_alert_leaves_and_nothing_is_locked() -> None:
    rule = Rule(qualified=False)
    with capture_logs() as logs:
        refused(rule, LIMIT.total_seconds())
    assert reached(logs) and rule.locks == 0
