"""Limites **touchées** pendant une session simulée, levées depuis ou non.

``limits`` dit les règles du registre qui refusent encore une entrée à la fin, et décide seul du genre de la fin.
``limits_touched`` dit toutes celles qui en ont refusé une à un moment de la session. Elle se lit dans la base.
``None`` veut dire inconnues, jamais aucune : c'est toujours le cas d'une session coupée.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.factories import NOW
from tests.simulated_service_support import PASS, Bench
from tests.simulation_support import SESSION
from tests.unit.test_cycles_deals import ACCOUNT, MANDATE_ID, OWNERS, deal, m, opening, stop_out, write
from tests.unit.test_risk_rules import ledger
from tests.unit.test_runtime_simulated_ports import failing, lost, run_port, trading
from tests.unit.test_simulated_run import EMPTY, World
from tests.unit.test_simulated_session import CLOSED, FIRST
from traderia.control.risk import rules
from traderia.control_service.loop import PassHealth
from traderia.control_service.simulated_limits import LONGEST_SILENCE, LimitsUnknownError, limits_touched, marks
from traderia.control_service.simulated_run import Phase, SessionState
from traderia.control_service.simulated_session import (
    REGISTER_RULES,
    EndKind,
    SessionEnd,
    SessionJournal,
    SessionJournalError,
    end_of_session,
    read_sessions,
)
from traderia.core.contracts import DealRecord, LedgerEntry, Mandate, MandateLedgerState, RiskLimits
from traderia.core.ports import FixedClock
from traderia.runtime.entry_point import report
from traderia.runtime.simulated_service import RunningSession
from traderia.storage.audit import AuditLog

pytestmark = pytest.mark.unit

SECOND = "sim-s02"
SECONDS = timedelta(seconds=1)
RISK = Decimal("0.02")
PAUSE, TRADES = rules.RULE_LOSS_PAUSE, rules.RULE_TRADES_PER_DAY
FLOOR, OPEN_RISK = rules.RULE_CAPITAL_FLOOR, rules.RULE_OPEN_RISK
ONE_LOSS = RiskLimits(risk_per_trade=RISK, pause_after_consecutive_losses=1, pause_minutes=5)
ONE_TRADE = RiskLimits(risk_per_trade=RISK, max_trades_per_day=1)


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bench:
    return Bench(monkeypatch, tmp_path)


def opened(bench: Bench, **mandate: Any) -> RunningSession:
    """Une session en cours, avec une position ouverte."""
    bench.sign(SESSION, **mandate)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.publish(SESSION)
    bench.run(running, 2)
    assert len(running.account.broker.positions()) == 1
    return running


def lose(bench: Bench, running: RunningSession) -> None:
    """Le prix passe sous le stop, puis revient."""
    before = bench.market.bid
    bench.market.bid = before - Decimal("0.00150")
    bench.run(running, 1)
    assert running.account.broker.positions() == ()
    bench.market.bid = before
    bench.run(running, 1)


def wait(bench: Bench, running: RunningSession, minutes: int) -> None:
    """Le temps passe, avec un passage par minute."""
    for _ in range(minutes):
        bench.clock.advance(60 - PASS)
        bench.run(running, 1)


def stopped(bench: Bench, running: RunningSession) -> SessionEnd:
    running.account.stop.ask()
    end = bench.run(running, 6)[-1].end
    assert end is not None
    running.close()
    (written,) = bench.sessions()
    assert written.end == end  # relu du journal tel qu'il a été dit
    return end


# --- la session entière -----------------------------------------------------------------------------------------------


def test_nothing_touched_gives_an_empty_list(bench: Bench) -> None:
    end = stopped(bench, opened(bench))
    assert (end.kind, end.limits, end.limits_touched) == (EndKind.ORDINARY, (), ())


def test_a_pause_that_is_over_before_the_end_is_still_told(bench: Bench) -> None:
    running = opened(bench, limits=ONE_LOSS)
    lose(bench, running)
    assert run_port(bench, running).register_limits() == (PAUSE,)
    wait(bench, running, ONE_LOSS.pause_minutes)
    end = stopped(bench, running)
    assert (end.kind, end.limits, end.limits_touched) == (EndKind.ORDINARY, (), (PAUSE,))


def test_the_trades_of_a_day_are_still_told_the_next_day(bench: Bench) -> None:
    running = opened(bench, limits=ONE_TRADE)
    lose(bench, running)
    wait(bench, running, 10 * 60)
    assert bench.clock.now().date() > NOW.date()
    end = stopped(bench, running)
    assert (end.kind, end.limits, end.limits_touched) == (EndKind.ORDINARY, (), (TRADES,))


def test_a_limit_still_active_is_in_both_lists(bench: Bench) -> None:
    end = stopped(bench, opened(bench, limits=ONE_TRADE))
    assert (end.kind, end.limits, end.limits_touched) == (EndKind.ON_LIMIT, (TRADES,), (TRADES,))


def test_two_limits_are_told_when_only_one_is_lifted(bench: Bench) -> None:
    both = ONE_LOSS.model_copy(update={"max_trades_per_day": 1})
    running = opened(bench, limits=both)
    lose(bench, running)
    wait(bench, running, both.pause_minutes)
    end = stopped(bench, running)
    assert (end.kind, end.limits, end.limits_touched) == (EndKind.ON_LIMIT, (TRADES,), (TRADES, PAUSE))


def test_an_entry_refused_for_another_reason_touches_no_limit(bench: Bench) -> None:
    running = opened(bench, limits=RiskLimits(risk_per_trade=RISK, max_positions=1))
    bench.publish(SESSION)
    bench.run(running, 2)
    assert running.account.broker.send_count == 1  # la seconde est refusée : une position au plus
    assert stopped(bench, running).limits_touched == ()


def test_a_dip_of_a_single_pass_is_written_and_told(bench: Bench) -> None:
    """Sous le plancher pendant un seul passage : aucune écriture comptable, et l'état d'avant n'a pas une minute."""
    floor = Decimal("99.5")
    running = opened(bench, limits=RiskLimits(risk_per_trade=RISK, capital_floor=floor))
    before = bench.market.bid
    bench.market.bid = before - Decimal("0.00080")
    bench.run(running, 1)
    bench.market.bid = before
    bench.run(running, 1)
    assert run_port(bench, running).register_limits() == ()
    kept = [state.trading_capital < floor for state in bench.base.register_states(SESSION, SESSION)]
    assert kept.count(True) == 1 and not kept[-1]  # le creux, puis le retour
    end = stopped(bench, running)
    assert (end.kind, end.limits, end.limits_touched) == (EndKind.ORDINARY, (), (FLOOR,))


def test_a_steady_register_is_not_written_at_each_pass(bench: Bench) -> None:
    running = opened(bench, limits=ONE_TRADE)
    before = len(bench.base.register_states(SESSION, SESSION))
    bench.run(running, 30 // PASS)
    assert len(bench.base.register_states(SESSION, SESSION)) == before


@pytest.mark.parametrize("reading", ["register_states", "transactions"])
def test_an_unread_list_is_unknown_and_changes_nothing_else(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, reading: str
) -> None:
    running = opened(bench)
    monkeypatch.setattr(bench.base, reading, failing(lost()))
    end = stopped(bench, running)
    assert (end.kind, end.limits, end.limits_touched) == (EndKind.ORDINARY, (), None)


def test_every_source_of_the_list_is_read_in_the_base(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    running = trading(bench)
    assert run_port(bench, running).limits_touched() == ()
    sources = [(bench.base, name) for name in ("register_states", "transactions", "command_owners", "read")]
    for owner, name in [*sources, (bench.registry, "entries")]:
        with monkeypatch.context() as patch:
            patch.setattr(owner, name, failing(lost()))
            with pytest.raises(type(lost())):
                run_port(bench, running).limits_touched()


# --- un doute ---------------------------------------------------------------------------------------------------------


def miss_one_pass(bench: Bench, running: RunningSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """Le registre est illisible pendant un seul passage."""
    with monkeypatch.context() as patch:
        patch.setattr(bench.base, "read", failing(lost()))
        bench.run(running, 1)
        assert not running.account.steps.register_current
    bench.run(running, 1)
    assert running.account.steps.register_current


def test_one_pass_without_the_register_makes_the_list_unknown(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """Une limite déjà vue ne suffit pas : une liste partielle ne se présente jamais comme complète."""
    running = opened(bench, limits=ONE_TRADE)
    miss_one_pass(bench, running, monkeypatch)
    end = stopped(bench, running)
    assert (end.kind, end.limits, end.limits_touched) == (EndKind.ON_LIMIT, (TRADES,), None)


def test_a_long_silence_of_the_register_is_a_doubt(bench: Bench) -> None:
    """Aucun passage en échec, mais aucun passage : poste en veille, par exemple."""
    running = opened(bench)
    bench.clock.advance(3600)
    end = stopped(bench, running)
    assert (end.kind, end.limits_touched) == (EndKind.ORDINARY, None)


def test_the_longest_accepted_silence_is_two_periods_of_the_register() -> None:
    register = [opening()]
    for more, known in ((timedelta(0), True), (timedelta(milliseconds=1), False)):
        states = [at_state(EVENING, register), at_state(EVENING + LONGEST_SILENCE + more, register)]
        if known:
            assert read(states, register) == ()
        else:
            with pytest.raises(LimitsUnknownError):
                read(states, register)
    assert timedelta(seconds=120) == LONGEST_SILENCE


def test_a_pass_that_broke_makes_the_list_unknown() -> None:
    world = Touching()
    world.touched, world.health = (PAUSE,), PassHealth.STOPPED
    world.session.step()
    assert [(end.kind, end.limits_touched) for end in world.ends] == [(EndKind.NOT_CONSTATED, None)]


# --- une session coupée -----------------------------------------------------------------------------------------------


def cut(bench: Bench) -> None:
    bench.base.locked_by = None
    bench.base.leases.clear()
    bench.clock.advance(60)


def constated(bench: Bench) -> SessionEnd:
    assert bench.service().constate(SESSION) == (SESSION,)
    (found,) = bench.sessions()
    assert found.end is not None and found.end.kind is EndKind.NOT_CONSTATED
    return found.end


@pytest.mark.parametrize("limits", [ONE_TRADE, None], ids=["touched", "untouched"])
def test_the_limits_of_a_cut_session_are_always_unknown(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, limits: RiskLimits | None
) -> None:
    """Même déjà vue : le passage coupé a pu en toucher une autre sans rien écrire. La base n'est pas relue."""
    opened(bench, **({} if limits is None else {"limits": limits}))
    cut(bench)
    monkeypatch.setattr(bench.base, "register_states", failing(AssertionError("lecture inutile")))
    end = constated(bench)
    assert (end.limits, end.limits_touched) == ((), None)


# --- la fin d'une session ---------------------------------------------------------------------------------------------


class Touching(World):
    """``World``, dont la liste se choisit ou tombe en panne."""

    touched: tuple[str, ...] | Exception = ()
    reads = 0

    def limits_touched(self) -> tuple[str, ...]:
        self.reads += 1
        if isinstance(self.touched, Exception):
            raise self.touched
        return self.touched


def test_the_five_rules_of_the_register_are_named_in_one_order() -> None:
    everything = at_state(
        EVENING,
        [opening()],
        unrealized_pnl=Decimal(-99),
        sizing_capital=Decimal(1),
        loss_budget_exhausted_at=EVENING,
        trades_today=10,
        consecutive_losses=3,
        open_risk=Decimal(3),
    )
    assert marks(quiet(), everything) == (1, REGISTER_RULES)


@pytest.mark.parametrize("limits", [(), (PAUSE,)])
@pytest.mark.parametrize("touched", [(), (TRADES,), (TRADES, PAUSE), RuntimeError("panne jamais vue")])
def test_the_touched_limits_never_change_the_kind(
    limits: tuple[str, ...], touched: tuple[str, ...] | Exception
) -> None:
    world = Touching()
    world.stopping()
    world.left, world.limits, world.touched = EMPTY, limits, touched
    world.session.step()
    [end] = world.ends
    assert (end.kind, end.limits) == (EndKind.ON_LIMIT if limits else EndKind.ORDINARY, limits)
    if isinstance(touched, Exception):
        assert end.limits_touched is None
    else:
        assert end.limits_touched == tuple(rule for rule in (TRADES, PAUSE) if rule in {*touched, *limits})


def test_the_list_is_read_once_at_the_end_only() -> None:
    world = Touching()
    world.stopping()
    for _ in range(3):
        world.session.step()
    assert world.reads == 0  # l'attente ne relit pas toute la session à chaque passage
    world.left = EMPTY
    world.session.step()
    assert world.reads == 1


def test_an_end_that_is_not_constated_tells_them_too() -> None:
    world = Touching()
    world.stopping()
    world.touched = (PAUSE,)
    world.clock.advance(300)
    world.session.step()
    assert [(end.kind, end.limits_touched) for end in world.ends] == [(EndKind.NOT_CONSTATED, (PAUSE,))]


# --- le journal -------------------------------------------------------------------------------------------------------


def finished(touched: tuple[str, ...] | None, limits: tuple[str, ...] = ()) -> SessionEnd:
    return end_of_session(
        at=NOW,
        limits=limits,
        limits_touched=touched,
        ledger_seq=CLOSED.ledger_seq,
        open_positions=0,
        resting_orders=0,
        unsettled_commands=0,
    )


@pytest.fixture
def audit(tmp_path: Path) -> AuditLog:
    return AuditLog(tmp_path / "audit.jsonl", FixedClock(NOW), actor="control")


@pytest.mark.parametrize("touched", [(), (PAUSE,), (TRADES, PAUSE), None])
@pytest.mark.parametrize("kind", [EndKind.ORDINARY, EndKind.NOT_CONSTATED])
def test_both_ends_write_and_read_the_list(audit: AuditLog, touched: tuple[str, ...] | None, kind: EndKind) -> None:
    journal, end = SessionJournal(audit), replace(finished(touched), kind=kind)
    journal.started(FIRST, key_id="k-1")
    journal.ended(FIRST, end)
    *_, last = audit.events()
    assert last.payload["limits_touched"] == (None if touched is None else list(touched))
    assert [item.end for item in read_sessions(audit.events())] == [end]


ABSENT = object()


@pytest.mark.parametrize(
    "wrong", [ABSENT, "", PAUSE, 3, True, {}, {PAUSE: 1}, [1], [None], [PAUSE, 2], [[PAUSE]]], ids=repr
)
def test_a_missing_or_wrong_list_is_refused(audit: AuditLog, tmp_path: Path, wrong: object) -> None:
    journal = SessionJournal(audit)
    journal.started(FIRST, key_id="k-1")
    journal.ended(FIRST, finished(()))
    *_, last = audit.events()
    payload: dict[str, Any] = {name: value for name, value in last.payload.items() if name != "limits_touched"}
    if wrong is not ABSENT:
        payload["limits_touched"] = wrong
    other = AuditLog(tmp_path / "other.jsonl", FixedClock(NOW), actor="control")
    SessionJournal(other).started(FIRST, key_id="k-1")
    other.record("SYSTEM", last.action, subject_id=FIRST, payload=payload)
    with pytest.raises(SessionJournalError, match="illisible"):
        read_sessions(other.events())


# --- ce que dit la commande -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("limits", "touched", "kind", "said"),
    [
        ((), (), EndKind.ORDINARY, ("aucune", "aucune")),
        ((), (PAUSE,), EndKind.ORDINARY, (PAUSE, "aucune")),
        ((TRADES,), (TRADES, PAUSE), EndKind.ON_LIMIT, (f"{TRADES}, {PAUSE}", TRADES)),
        ((), None, EndKind.ORDINARY, ("inconnues", "aucune")),
        ((), None, EndKind.NOT_CONSTATED, ("inconnues", "non établies")),
        ((TRADES,), (TRADES,), EndKind.NOT_CONSTATED, (TRADES, TRADES)),
    ],
)
def test_the_report_tells_both_lists_apart(
    capsys: pytest.CaptureFixture[str],
    limits: tuple[str, ...],
    touched: tuple[str, ...] | None,
    kind: EndKind,
    said: tuple[str, str],
) -> None:
    end = replace(finished(touched, limits), kind=kind)
    report(SESSION, SessionState(phase=Phase.ENDED, end=end))
    first, second, third = capsys.readouterr().out.splitlines()
    assert first.startswith(f"Session {SESSION} : ") and "Limites" not in first
    assert second == f"Limites touchées pendant la session : {said[0]}."
    assert third == f"Limites encore actives à la fin : {said[1]}."


# --- ce que la base suffit à dire -------------------------------------------------------------------------------------

EVENING = datetime(2027, 1, 4, 23, 59, 58, tzinfo=UTC)


def at_state(at: datetime, register: list[LedgerEntry], **over: Any) -> MandateLedgerState:
    facts = {"account_ref": ACCOUNT.account_ref, "mandate_id": MANDATE_ID, "ledger_head_seq": len(register) - 1}
    return ledger(**{**facts, "as_of": at, **over})


def quiet(**over: Any) -> Mandate:
    return m(limits=RiskLimits(risk_per_trade=RISK, **over))


def read(
    states: list[MandateLedgerState],
    register: list[LedgerEntry],
    *deals: DealRecord,
    mandates: dict[int, Mandate] | None = None,
    **limits: Any,
) -> tuple[str, ...]:
    known = {1: quiet(**limits)} if mandates is None else mandates
    return limits_touched(mandates=known, states=states, entries=register, deals=deals, owners=OWNERS)


def test_a_loss_and_a_gain_of_the_same_pass_hide_no_pause() -> None:
    """Deux positions se ferment entre deux états : la série de pertes a été atteinte, puis effacée."""
    register = [opening()]
    before = at_state(EVENING, register)
    first, second = deal(position_ticket=7, at=EVENING), deal(position_ticket=8, at=EVENING)
    loss = stop_out(position_ticket=7, at=EVENING + SECONDS)
    gain = stop_out("3", position_ticket=8, at=EVENING + timedelta(seconds=1, milliseconds=500))
    deals = (first, second, loss, gain)
    write(register, *deals, at=EVENING + 2 * SECONDS)
    after = at_state(EVENING + 2 * SECONDS, register, consecutive_losses=0, trades_today=2)
    assert read([before, after], register, *deals, pause_after_consecutive_losses=1) == (PAUSE,)
    assert read([before, after], register, *deals, pause_after_consecutive_losses=2) == ()
    assert read([before, after], register, *deals, pause_after_consecutive_losses=1, pause_minutes=0) == ()


def test_a_position_still_open_does_not_interrupt_the_losses() -> None:
    """Une sortie partielle gagnante ne termine pas la série : la position peut encore perdre."""
    register = [opening()]
    before = at_state(EVENING, register)
    deals = (
        deal(position_ticket=7, at=EVENING),
        deal(position_ticket=8, at=EVENING),
        deal(position_ticket=9, at=EVENING),
        stop_out(position_ticket=7, at=EVENING + SECONDS),
        stop_out("1", position_ticket=8, volume_lots=Decimal("0.01"), at=EVENING + 2 * SECONDS),
        stop_out(position_ticket=9, at=EVENING + 3 * SECONDS),  # deux pertes de suite, la 8 toujours ouverte
        stop_out("5", position_ticket=8, volume_lots=Decimal("0.01"), at=EVENING + 4 * SECONDS),
    )
    write(register, *deals, at=EVENING + 5 * SECONDS)
    after = at_state(EVENING + 5 * SECONDS, register, consecutive_losses=0)
    assert read([before, after], register, *deals, pause_after_consecutive_losses=2) == (PAUSE,)
    assert read([before, after], register, *deals, pause_after_consecutive_losses=3) == ()


def test_a_last_trade_opened_just_before_midnight_is_told() -> None:
    """Aucun état ne le porte : le suivant compte déjà la journée nouvelle."""
    register = [opening()]
    first = deal(position_ticket=7, at=EVENING)
    before = at_state(EVENING + SECONDS, register, trades_today=1)
    last = deal(position_ticket=8, at=EVENING + timedelta(seconds=1, milliseconds=900))
    after = at_state(EVENING + 3 * SECONDS, register, trades_today=0)
    assert after.as_of.date() > last.executed_at.date()
    assert read([before, after], register, first, last, max_trades_per_day=2) == (TRADES,)
    assert read([before, after], register, first, last, max_trades_per_day=3) == ()


def test_the_trades_of_two_days_are_never_added() -> None:
    register = [opening()]
    deals = (deal(position_ticket=7, at=EVENING), deal(position_ticket=8, at=EVENING + 3 * SECONDS))
    states = [at_state(EVENING, register), at_state(EVENING + 4 * SECONDS, register, trades_today=1)]
    assert read(states, register, *deals, max_trades_per_day=2) == ()


@pytest.mark.parametrize(
    ("over", "rule"),
    [
        ({"open_risk": Decimal("3")}, OPEN_RISK),
        ({"unrealized_pnl": Decimal("-91"), "sizing_capital": Decimal(9)}, FLOOR),
        ({"trades_today": 10}, TRADES),
        ({"loss_budget_total": Decimal(20), "open_risk": Decimal(20)}, rules.RULE_LOSS_BUDGET),
    ],
)
def test_a_single_state_among_others_is_enough(over: dict[str, Any], rule: str) -> None:
    register = [opening()]
    states = [at_state(EVENING + index * SECONDS, register, **(over if index == 1 else {})) for index in range(3)]
    assert rule in read(states, register)
    assert read([states[0], states[2]], register) == ()


def test_each_state_is_judged_by_its_own_version_of_the_mandate() -> None:
    register = [opening()]
    states = [
        at_state(EVENING, register, trades_today=2),
        at_state(EVENING + SECONDS, register, trades_today=2, mandate_version=2),
    ]
    strict, loose = quiet(max_trades_per_day=2), quiet(max_trades_per_day=5)
    assert read(states, register, mandates={1: strict, 2: loose}) == (TRADES,)
    assert read(states, register, mandates={1: loose, 2: strict}) == (TRADES,)
    assert read(states, register, mandates={1: loose, 2: loose}) == ()


def unreadable() -> list[tuple[str, Callable[[], object]]]:
    register = [opening()]
    bought, sold = deal(at=EVENING), stop_out(at=EVENING + SECONDS)
    state = at_state(EVENING, register)
    longer = list(register)
    write(longer, bought, sold, at=EVENING + SECONDS)
    return [
        ("aucun état", lambda: read([], register)),
        ("aucune écriture", lambda: read([state], [])),
        ("version de mandat absente", lambda: read([state], register, mandates={2: quiet()})),
        ("transaction sans son entrée", lambda: read([state], longer, sold)),
        ("écriture sans sa transaction", lambda: read([state], longer, bought)),
        ("deux comptes", lambda: read([state], register, bought, deal(account_ref="sim-other", at=EVENING))),
    ]


@pytest.mark.parametrize(("what", "call"), unreadable(), ids=[what for what, _ in unreadable()])
def test_what_does_not_agree_is_unknown_never_empty(what: str, call: Callable[[], object]) -> None:
    del what
    with pytest.raises(LimitsUnknownError):
        call()
