"""Mise à jour du registre sans intention (jalon 1.7, incrément 4) : le même calcul que le jugement, sans rien juger.

Un verrou de perte vu ne dépend d'aucune écriture : gardé en mémoire jusqu'à ce que le registre le porte."""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.control_service_support import (
    GOLD,
    SILVER,
    A,
    B,
    D,
    World,
    deal,
    entry_intent,
    judge_of,
    keeper_of,
    measures,
    refresher_of,
    resting,
    signed,
)
from tests.factories import NOW
from tests.unit.test_compliance_rules import position
from traderia.control.risk import rules as risk_rules
from traderia.control.risk.engine import RiskInputCode
from traderia.control_service.judge import EntryJudge
from traderia.control_service.ledger import Seen
from traderia.control_service.outcomes import (
    Judged,
    NotJudged,
    NotJudgedCode,
    NotRefreshed,
    ReadPiece,
    Refreshed,
)
from traderia.control_service.refresh import RegisterRefresher
from traderia.core.contracts import LedgerEntryKind, LossBudget, MandateLedgerState, ReportedTradeMode
from traderia.core.provenance import EnvironmentKind
from traderia.cycles.deals import DealCode

pytestmark = pytest.mark.unit

N = NotJudgedCode
K = LedgerEntryKind


class Desk:
    """Un jugement et une mise à jour qui partagent le même registre, comme dans un seul processus."""

    def __init__(self, world: World | None = None) -> None:
        self.world = world or World(mandate=signed(loss_budget=LossBudget(total_usd=D("20"))))
        self.restart()

    def restart(self) -> None:
        keeper = keeper_of(self.world)
        self.judge: EntryJudge = judge_of(self.world, keeper)
        self.refresher: RegisterRefresher = refresher_of(self.world, keeper)

    def publish(self, *, profit: str | None = None, after: float = 5) -> None:
        self.world.clock.advance(after)
        if profit is not None:
            self.world.account["positions"] = (position(profit=D(profit), opened_at=NOW - timedelta(hours=1)),)

    def refreshed(self) -> Refreshed:
        result = self.refresher.refresh(A)
        assert isinstance(result, Refreshed), result
        return result

    def not_refreshed(self, code: NotJudgedCode, cause: StrEnum | None = None) -> None:
        result = self.refresher.refresh(A)
        assert isinstance(result, NotRefreshed), result
        assert (result.code, result.cause) == (code, cause)

    def not_judged(self, code: NotJudgedCode, cause: StrEnum | None = None) -> None:
        result = self.judge.judge(entry_intent(self.world))
        assert isinstance(result, NotJudged), result
        assert (result.code, result.cause) == (code, cause)

    def judged_locked(self) -> None:
        result = self.judge.judge(entry_intent(self.world))
        assert isinstance(result, Judged), result
        assert risk_rules.RULE_LOSS_BUDGET in {c.rule_id for c in result.risk.checks if not c.passed}

    @property
    def state(self) -> MandateLedgerState:
        last = self.world.store.reading().last_state
        assert last is not None
        return last


def holding(profit: str = "-2") -> Desk:
    """Une position du mandat, déjà au registre. Équité au départ : 100 - 0,10 de commission + le latent."""
    desk = Desk()
    desk.refreshed()
    desk.world.open(profit=D(profit))
    desk.publish()
    desk.refreshed()
    return desk


DIP, BACK = "-25", "5"  # budget de 20 : le premier l'atteint, le second le quitte


# --- le même calcul, sans jugement ----------------------------------------------------------------------------------


def test_a_refresh_computes_what_a_judgement_would_and_judges_nothing() -> None:
    worlds = World(), World()
    for world in worlds:
        world.orders = (resting(),)
    judged, refreshed = worlds
    assert isinstance(judge_of(judged).judge(entry_intent(judged)), Judged)
    assert isinstance(refresher_of(refreshed).refresh(A), Refreshed)
    assert judged.store.reading().last_state == refreshed.store.reading().last_state
    asked = {name for name, _ in refreshed.calls}
    assert asked == {"broker_facts", "register_facts", "register", "record"}
    assert ("broker_facts", frozenset()) in refreshed.calls  # aucun autre compte n'est lu


def test_updates_are_counted() -> None:
    desk = holding()
    assert desk.refresher.log.refreshed == 2 and not desk.refresher.log.not_refreshed


def test_a_position_reaches_the_register_without_any_intent() -> None:
    desk = holding()
    assert [e.kind for e in desk.world.store.entries] == [K.OPENING_CAPITAL, K.COMMISSION]
    assert desk.state.equity == D("97.90")


def test_the_symbols_of_positions_and_orders_are_asked_for() -> None:
    desk = holding()
    desk.world.orders = (resting(symbol=SILVER),)
    desk.publish()
    desk.refreshed()
    asked = [detail for name, detail in desk.world.calls if name == "register_facts"]
    assert asked == [frozenset(), frozenset({GOLD}), frozenset({GOLD, SILVER})]


@pytest.mark.parametrize(
    ("after", "written"),
    [(1, False), (59, False), (60, True), (300, True)],
)
def test_without_news_a_state_is_written_once_a_minute(after: float, written: bool) -> None:
    desk = holding()
    states = len(desk.world.store.states)
    desk.publish(profit="-3", after=after)
    assert desk.refreshed().written is written
    assert len(desk.world.store.states) == states + written


def test_a_new_entry_a_new_peak_and_the_lock_are_written_at_once() -> None:
    desk = holding()
    desk.publish(profit="4", after=1)
    assert desk.refreshed().written and desk.state.peak_performance_equity == D("103.90")
    desk.publish(profit=DIP, after=1)
    result = desk.refreshed()
    assert (result.written, result.locked) == (True, True)
    assert desk.state.loss_budget_exhausted_at == desk.world.clock.now()
    desk.publish(after=1)
    desk.world.account["positions"] = ()
    desk.world.deals = (*desk.world.deals, deal(None, profit=D("-3"), at=NOW))
    assert desk.refreshed().written and desk.state.ledger_head_seq == 2


def test_a_written_lock_is_not_written_again_at_each_reading() -> None:
    desk = holding()
    desk.publish(profit=DIP)
    desk.refreshed()
    desk.publish(profit=BACK, after=1)
    result = desk.refreshed()
    assert (result.written, result.locked) == (True, True)  # nouveau plus haut
    desk.publish(after=1)
    result = desk.refreshed()
    assert (result.written, result.locked) == (False, True)


def test_the_same_reading_twice_writes_once() -> None:
    desk = Desk()
    desk.world.account["captured_at"] = NOW
    assert desk.refreshed().written
    desk.world.clock.advance(1)
    assert not desk.refreshed().written


@pytest.mark.parametrize("seconds", [0, 61])
def test_the_state_is_never_written_less_than_once_a_minute(seconds: int) -> None:
    with pytest.raises(ValueError, match="rewrite_after_seconds"):
        refresher_of(World(), seconds=seconds)


# --- un creux vu une seule fois -------------------------------------------------------------------------------------


def test_a_dip_seen_by_one_publication_alone_locks_for_good() -> None:
    desk = holding()
    desk.publish(profit=DIP)
    desk.refreshed()
    desk.publish(profit=BACK)
    desk.judged_locked()


FAILURES: dict[str, tuple[dict[str, Any], NotJudgedCode]] = {
    "write refused": ({"fail": "before"}, N.REGISTER_WRITE_FAILED),
    "database lock busy": ({"busy": True}, N.REGISTER_WRITE_FAILED),
    "two conflicts": ({"conflicts": 2}, N.REGISTER_CONFLICT),
}
CLEAR: dict[str, Any] = {"fail": "", "busy": False, "conflicts": 0}


def set_store(desk: Desk, values: dict[str, Any]) -> None:
    for name, value in values.items():
        setattr(desk.world.store, name, value)


def unwritten_lock(failure: dict[str, Any], cause: NotJudgedCode) -> tuple[Desk, datetime]:
    """Le creux est vu, son écriture échoue, puis le prix remonte."""
    desk = holding()
    desk.publish(profit=DIP)
    at = desk.world.clock.now()
    set_store(desk, failure)
    desk.not_refreshed(N.LOSS_LOCK_UNWRITTEN, cause)
    assert desk.state.loss_budget_exhausted_at is None
    desk.publish(profit=BACK)
    return desk, at


@pytest.mark.parametrize(("failure", "cause"), FAILURES.values(), ids=FAILURES)
def test_a_lock_whose_write_failed_still_holds_after_the_price_recovers(
    failure: dict[str, Any], cause: NotJudgedCode
) -> None:
    desk, at = unwritten_lock(failure, cause)
    set_store(desk, CLEAR)
    result = desk.refreshed()
    assert (result.written, result.locked) == (True, True)
    assert desk.state.loss_budget_exhausted_at == at and desk.state.unrealized_pnl == D(BACK)
    desk.publish()
    desk.judged_locked()


@pytest.mark.parametrize(("failure", "cause"), FAILURES.values(), ids=FAILURES)
def test_a_judgement_before_the_lock_is_written_refuses_with_its_own_code(
    failure: dict[str, Any], cause: NotJudgedCode
) -> None:
    desk, at = unwritten_lock(failure, cause)
    set_store(desk, failure)
    desk.not_judged(N.LOSS_LOCK_UNWRITTEN, cause)
    set_store(desk, CLEAR)
    desk.judged_locked()  # le jugement écrit lui-même le verrou, puis la règle refuse
    assert desk.state.loss_budget_exhausted_at == at


def test_a_lock_seen_by_a_judgement_is_kept_for_the_refresh() -> None:
    desk = holding()
    desk.publish(profit=DIP)
    at = desk.world.clock.now()
    desk.world.store.fail = "before"
    desk.not_judged(N.LOSS_LOCK_UNWRITTEN, N.REGISTER_WRITE_FAILED)
    desk.world.store.fail = ""
    desk.publish(profit=BACK)
    assert desk.refreshed().locked and desk.state.loss_budget_exhausted_at == at


def test_the_first_moment_of_the_lock_is_the_one_kept() -> None:
    desk, at = unwritten_lock({"fail": "before"}, N.REGISTER_WRITE_FAILED)
    desk.publish(profit=DIP)
    desk.not_refreshed(N.LOSS_LOCK_UNWRITTEN, N.REGISTER_WRITE_FAILED)
    desk.world.store.fail = ""
    desk.publish()
    desk.refreshed()
    assert desk.state.loss_budget_exhausted_at == at


def test_a_lock_written_without_an_answer_is_found_in_the_register() -> None:
    desk, at = unwritten_lock({"fail": "before"}, N.REGISTER_WRITE_FAILED)
    desk.world.store.fail = "after"
    desk.not_refreshed(N.LOSS_LOCK_UNWRITTEN, N.REGISTER_WRITE_FAILED)
    desk.world.store.fail = ""
    assert desk.state.loss_budget_exhausted_at == at
    desk.publish()
    desk.judged_locked()


def test_while_the_lock_is_unwritten_every_stop_of_the_register_carries_the_code() -> None:
    desk, _ = unwritten_lock({"fail": "before"}, N.REGISTER_WRITE_FAILED)
    desk.world.broken = {"register"}
    desk.not_judged(N.LOSS_LOCK_UNWRITTEN, N.READ_FAILED)
    desk.world.broken = set()
    desk.world.deals = ()
    desk.not_refreshed(N.LOSS_LOCK_UNWRITTEN, N.DEALS_REFUSED)


def test_a_reading_older_than_the_unwritten_lock_is_not_judged() -> None:
    desk, at = unwritten_lock({"fail": "before"}, N.REGISTER_WRITE_FAILED)
    desk.world.store.fail = ""
    desk.world.account["captured_at"] = at - timedelta(seconds=1)
    desk.not_judged(N.LOSS_LOCK_UNWRITTEN, N.LEDGER_REFUSED)


@pytest.mark.parametrize(("fail", "code"), [("before", N.LOSS_LOCK_UNWRITTEN), ("", N.READING_OUTDATED)])
def test_a_lock_seen_during_a_judgement_stops_it(fail: str, code: NotJudgedCode) -> None:
    """La mise à jour voit le creux alors que le jugement a déjà calculé son état : aucune entrée permise ne sort."""
    desk = holding(BACK)
    desk.publish(profit=BACK)
    record = desk.world.record

    def record_then_dip(*args: Any, **over: Any) -> None:
        record(*args, **over)
        desk.world.record = record  # type: ignore[method-assign]
        recovered = dict(desk.world.account)
        desk.publish(profit=DIP, after=1)
        desk.world.store.fail = fail
        desk.refresher.refresh(A)
        desk.world.account = recovered

    desk.world.record = record_then_dip  # type: ignore[method-assign]
    desk.not_judged(code)


def test_a_lock_already_in_the_register_is_not_called_unwritten_after_a_restart() -> None:
    desk = holding()
    desk.publish(profit=DIP)
    desk.refreshed()
    desk.restart()
    desk.publish(after=60)
    desk.world.store.fail = "before"
    desk.not_refreshed(N.REGISTER_WRITE_FAILED)


def test_a_peak_whose_write_failed_is_kept() -> None:
    desk = holding()
    desk.publish(profit="30")
    desk.world.store.fail = "before"
    desk.not_refreshed(N.REGISTER_WRITE_FAILED)
    desk.world.store.fail = ""
    desk.publish(profit="1")
    assert desk.refreshed().written and desk.state.peak_performance_equity == D("129.90")


def test_the_highest_point_written_by_another_process_is_kept() -> None:
    desk = holding()
    other = Desk(desk.world)  # sa propre mémoire
    desk.publish(profit="30")
    other.refreshed()
    desk.publish(profit="1", after=60)
    desk.refreshed()
    assert desk.state.peak_performance_equity == D("129.90")


def test_two_observations_keep_the_first_lock_and_the_highest_point() -> None:
    """Deux calculs simultanés partent de la même mémoire : l'ordre dans lequel ils s'y ajoutent ne compte pas."""
    desk = holding()
    desk.publish(profit=DIP)
    desk.refreshed()
    state = desk.state
    later = state.model_copy(
        update={
            "loss_budget_exhausted_at": state.as_of + timedelta(seconds=5),
            "peak_performance_equity": state.peak_performance_equity + 1,
        }
    )
    expected = Seen(peak=later.peak_performance_equity, exhausted_at=state.as_of)
    assert Seen().with_state(state).with_state(later) == Seen().with_state(later).with_state(state) == expected


def test_a_lock_not_yet_written_is_lost_if_the_process_stops() -> None:
    """Limite connue, écrite dans le plan : seul le registre survit à un arrêt."""
    desk, _ = unwritten_lock({"fail": "before"}, N.REGISTER_WRITE_FAILED)
    desk.world.store.fail = ""
    desk.restart()
    assert not desk.refreshed().locked


def test_the_unwritten_lock_is_logged_as_an_error_without_any_text() -> None:
    with capture_logs() as logs:
        unwritten_lock({"fail": "before"}, N.REGISTER_WRITE_FAILED)
    (entry,) = [e for e in logs if e["event"] == "loss_lock_unwritten"]
    assert entry["log_level"] == "error" and entry["account_ref"] == A
    assert "12345678" not in repr(logs)


def test_the_lock_of_a_mandate_does_not_lock_the_next_one() -> None:
    """Un nouveau mandat signé a son propre registre : c'est la seule façon de lever le verrou."""
    desk, _ = unwritten_lock({"fail": "before"}, N.REGISTER_WRITE_FAILED)
    following = World(mandate=signed(mandate_id="m2-demo"))
    desk.world.mandate, desk.world.store = following.mandate, following.store
    desk.world.account, desk.world.deals = {}, ()
    assert not desk.refreshed().locked


# --- deux écrivains -------------------------------------------------------------------------------------------------


def overtaken_by(desk: Desk, work: Any) -> None:
    """``work`` s'exécute entre la lecture du registre et l'écriture de l'autre."""
    record = desk.world.record

    def late(*args: Any, **over: Any) -> None:
        desk.world.record = record  # type: ignore[method-assign]
        work()
        record(*args, **over)

    desk.world.record = late  # type: ignore[method-assign]


def test_two_writers_on_the_same_reading_write_one_state_and_lose_no_judgement() -> None:
    desk = Desk()
    desk.refreshed()
    desk.world.open()
    desk.publish()
    desk.world.account["captured_at"] = desk.world.clock.now()

    def same_reading() -> None:
        desk.world.clock.advance(1)
        desk.refreshed()

    overtaken_by(desk, same_reading)
    states = len(desk.world.store.states)
    assert isinstance(desk.judge.judge(entry_intent(desk.world)), Judged)
    assert len(desk.world.store.states) == states + 1
    assert [e.kind for e in desk.world.store.entries] == [K.OPENING_CAPITAL, K.COMMISSION]


def test_one_conflict_is_followed_by_one_new_reading_of_the_register() -> None:
    desk = holding()
    desk.publish()
    desk.world.calls.clear()
    desk.world.store.conflicts = 1
    assert isinstance(desk.judge.judge(entry_intent(desk.world)), Judged)
    names = [name for name, _ in desk.world.calls]
    assert (names.count("register"), names.count("record"), names.count("broker_facts")) == (2, 2, 1)


def test_a_second_conflict_stops_without_a_loop() -> None:
    desk = holding()
    desk.publish(after=60)
    desk.world.calls.clear()
    desk.world.store.conflicts = 9
    desk.not_refreshed(N.REGISTER_CONFLICT)
    assert desk.world.store.conflicts == 7
    desk.not_judged(N.REGISTER_CONFLICT)
    assert desk.world.store.conflicts == 5


def test_a_writer_overtaken_by_a_later_reading_writes_nothing() -> None:
    """Son état, plus ancien, ne doit ni s'insérer ni effacer ce que porte le plus récent."""
    desk = holding()
    desk.publish(after=60)

    def newer() -> None:
        desk.publish(profit=DIP, after=1)
        desk.refreshed()

    overtaken_by(desk, newer)
    states = len(desk.world.store.states)
    desk.not_refreshed(N.READING_OUTDATED)
    assert len(desk.world.store.states) == states + 1 and desk.state.entries_locked_by_loss_budget


def test_an_older_lock_is_never_hidden_by_a_later_state_computed_without_it() -> None:
    """Deux processus : l'un écrit le verrou pendant que l'autre calcule sans le savoir. Le second doit relire."""
    desk = holding()
    other = Desk(desk.world)  # sa propre mémoire
    desk.publish(profit=BACK, after=60)
    recovered = dict(desk.world.account)

    def dip_first() -> None:
        at = desk.world.clock.now()
        desk.world.account.update(recovered | {"captured_at": at - timedelta(seconds=1)})
        desk.world.account["positions"] = (position(profit=D(DIP), opened_at=NOW - timedelta(hours=1)),)
        assert other.refreshed().locked
        desk.world.account.clear()
        desk.world.account.update(recovered)

    overtaken_by(desk, dip_first)
    assert desk.refreshed().locked and desk.state.entries_locked_by_loss_budget


# --- refus ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("over", "cause"),
    [
        ({"resting": None}, ReadPiece.RESTING_ORDERS),
        ({"account": None}, ReadPiece.ACCOUNT),
        ({"deals": None}, ReadPiece.DEALS),
        ({"command_owners": None}, ReadPiece.COMMAND_OWNERS),
    ],
)
def test_a_missing_fact_writes_nothing(over: dict[str, Any], cause: ReadPiece) -> None:
    desk = Desk(World(over=over))
    desk.not_refreshed(N.READ_FAILED, cause)
    assert not desk.world.store.states


@pytest.mark.parametrize(
    ("name", "cause"),
    [
        ("broker_facts", ReadPiece.BROKER),
        ("register_facts", ReadPiece.CONTROL),
        ("register", ReadPiece.REGISTER),
    ],
)
def test_a_reading_that_raises_writes_nothing_and_its_text_is_not_logged(name: str, cause: ReadPiece) -> None:
    desk = Desk(World(broken={name}))
    with capture_logs() as logs:
        desk.not_refreshed(N.READ_FAILED, cause)
    assert not desk.world.store.states and "12345678" not in repr(logs)


def test_without_a_mandate_there_is_no_register_to_update() -> None:
    Desk(World(over={"mandate": None})).not_refreshed(N.MANDATE_MISSING)


def test_the_account_must_be_expected() -> None:
    world = World()
    result = refresher_of(world, refs=(B,)).refresh(A)
    assert isinstance(result, NotRefreshed) and result.code is N.ACCOUNT_UNEXPECTED
    assert not world.calls


@pytest.mark.parametrize(
    ("change", "cause"),
    [
        ({"captured_at": NOW - timedelta(seconds=16)}, RiskInputCode.POSITIONS_STALE),
        ({"account_ref": B}, RiskInputCode.POSITIONS_FOREIGN),
        ({"terminal_connected": False}, RiskInputCode.POSITIONS_BLOCKED),
        ({"trade_mode_raw": 1, "trade_mode_reported": ReportedTradeMode.CONTEST}, RiskInputCode.POSITIONS_BLOCKED),
    ],
)
def test_an_unusable_account_writes_nothing(change: dict[str, Any], cause: RiskInputCode) -> None:
    desk = Desk(World(account=change))
    desk.not_refreshed(N.RISK_INPUT_UNKNOWN, cause)
    assert not desk.world.store.states


def test_simulated_readings_never_reach_an_operational_register() -> None:
    world = World()
    result = refresher_of(world, environment=EnvironmentKind.OPERATIONAL).refresh(A)
    assert isinstance(result, NotRefreshed)
    assert (result.code, result.cause) == (N.RISK_INPUT_UNKNOWN, RiskInputCode.POSITIONS_FOREIGN)
    assert not world.store.states


@pytest.mark.parametrize("name", ["trade_allowed", "trade_expert", "terminal_trade_allowed"])
def test_an_account_that_may_not_trade_is_still_followed(name: str) -> None:
    """Le bouton de négociation coupé n'arrête pas une perte : le verrou doit la voir. Les entrées restent refusées."""
    desk = holding()
    desk.world.account[name] = False
    desk.publish(profit=DIP)
    assert desk.refreshed().locked
    desk.not_judged(N.RISK_INPUT_UNKNOWN, RiskInputCode.POSITIONS_BLOCKED)


def test_a_slow_register_makes_the_reading_stale() -> None:
    desk = Desk(World(slow={"register": 16}))
    desk.not_refreshed(N.RISK_INPUT_UNKNOWN, RiskInputCode.POSITIONS_STALE)
    assert not desk.world.store.states


def test_the_position_of_nobody_is_refused_and_counted_apart_from_the_judgements() -> None:
    desk = Desk(World(over={"command_owners": {}}))
    desk.world.open()
    for _ in range(2):
        desk.not_refreshed(N.DEALS_REFUSED, DealCode.UNATTRIBUTED)
    assert desk.refresher.log.not_refreshed == {(N.DEALS_REFUSED, DealCode.UNATTRIBUTED): 2}
    assert desk.refresher.log.refreshed == 0 and not desk.judge.log.not_judged
    desk.world.over = {}
    desk.publish()
    desk.not_refreshed(N.LEDGER_STATE_LOST)


def test_an_unforeseen_error_is_counted_and_its_text_is_not_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: Any, **over: Any) -> None:
        raise RuntimeError("compte 12345678")

    monkeypatch.setattr("traderia.control_service.register.ledger_step", broken)
    with capture_logs() as logs:
        Desk().not_refreshed(N.SERVICE_ERROR)
    assert "12345678" not in repr(logs)


def test_outcomes_carry_closed_codes_only() -> None:
    with pytest.raises(TypeError):
        NotRefreshed(account_ref=A, code=N.READ_FAILED, cause="compte 12345678")  # type: ignore[arg-type]
    assert not hasattr(NotRefreshed(account_ref=A, code=N.READ_FAILED), "intent_id")


def test_costs_of_another_account_update_nothing() -> None:
    desk = holding()
    desk.world.over = {"measures": {GOLD: measures(GOLD, account_ref=B)}}
    desk.publish()
    result = desk.refresher.refresh(A)
    assert isinstance(result, NotRefreshed) and result.code is N.EXPOSURE_UNKNOWN
