"""Parcours d'une entrée sur le courtier factice (jalon 1.7, incrément 3) : lire, juger, signer, envoyer, relire.

Le registre doit suivre le courtier au centime à chaque étape, et rien ne part sans les deux accords."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from tests.control_path_support import REFRESH_STEPS, STEPS, Path, PathSettings, path_mandate
from tests.control_service_support import A, D
from tests.fake_broker_support import GOLD, START
from traderia.control.commands import CommandRefusedError
from traderia.control.compliance import rules as compliance_rules
from traderia.control.exits import ExitStep
from traderia.control.risk import rules as risk_rules
from traderia.control.risk.engine import RiskInputCode
from traderia.control_service.outcomes import Judged, NotJudged, NotJudgedCode, Refreshed
from traderia.core.contracts import LedgerEntryKind, LossBudget, OrderCommand, OrderType, RiskDecisionStatus, Side
from traderia.core.contracts.enums import CommandStatus, ComplianceStatus
from traderia.cycles.deals import DealCode
from traderia.mt5.fake_broker import LoseResponse, Slippage
from traderia.mt5.reconcile import ReconcileQuery, ReconcileStatus, reconcile

pytestmark = pytest.mark.unit

N = NotJudgedCode
K = LedgerEntryKind


def agree(path: Path) -> Judged:
    """Un jugement, puis la comparaison du registre et du courtier."""
    result = path.judge()
    assert isinstance(result, Judged), result
    info = path.broker.account_info()
    state = path.state
    assert (state.equity, state.unrealized_pnl) == (info.equity, info.equity - info.balance)
    assert state.as_of == path.clock.now()
    return result


def failed(result: Judged) -> set[str]:
    return {c.rule_id for d in (result.risk, result.compliance) for c in d.checks if not c.passed}


def kinds(path: Path) -> list[LedgerEntryKind]:
    return [e.kind for e in path.store.entries]


def refused(path: Path, code: NotJudgedCode, cause: Any = None, **over: Any) -> None:
    result = path.judge(**over)
    assert isinstance(result, NotJudged), result
    assert (result.code, result.cause) == (code, cause)


# --- une position, de l'entrée à la sortie --------------------------------------------------------------------------


def test_an_entry_goes_from_the_readings_to_the_broker_and_back_into_the_ledger() -> None:
    path = Path()
    before = agree(path)
    assert (before.risk.status, before.compliance.status) == (RiskDecisionStatus.APPROVED, ComplianceStatus.ALLOWED)

    path.quote("2000.00", after=31)
    command = path.enter()
    assert path.journal.status(command.command_id) is CommandStatus.FILLED
    (held,) = path.broker.positions()
    assert (held.volume, held.stop_loss, held.comment) == (command.volume_lots, D("1998.50"), command.comment)

    path.quote("2001.00")
    agree(path)
    assert kinds(path) == [K.OPENING_CAPITAL, K.COMMISSION]
    assert (path.state.trades_today, path.state.margin_used) == (1, D("20"))
    assert path.state.open_risk == D("1.80")  # 1,70 de distance et 0,10 de coût : le risque approuvé
    assert path.state.open_risk == before.risk.risk_amount

    path.quote("1998.40")  # le serveur ferme au stop
    assert path.broker.positions() == ()
    agree(path)
    assert kinds(path) == [K.OPENING_CAPITAL, K.COMMISSION, K.REALIZED_PNL, K.COMMISSION]
    assert (path.state.open_risk, path.state.margin_used, path.state.consecutive_losses) == (D(0), D(0), 1)


def test_a_partial_close_then_a_night_then_the_final_close_stay_in_step() -> None:
    path = Path()
    path.enter(stop_loss=D("1999.50"))
    (held,) = path.broker.positions()
    assert held.volume == D("0.02")
    path.quote("2001.00")
    agree(path)

    assert path.dispatcher().dispatch(path.closing(held, "0.01")) is CommandStatus.FILLED
    assert [p.volume for p in path.broker.positions()] == [D("0.01")]
    path.quote("2001.50")
    agree(path)
    path.quote("2001.50", after=86_400)  # une nuit : swap
    agree(path)
    assert path.state.trades_today == 0

    duty, advice = path.exit_step(path.duty(held.ticket))
    assert advice.step is ExitStep.ISSUE
    assert path.exit_step(duty)[1].step is ExitStep.DONE
    path.quote("2001.50")
    agree(path)
    assert K.SWAP in kinds(path) and path.state.unrealized_pnl == 0
    assert path.state.equity == path.broker.account_info().balance


def test_a_resting_order_counts_before_and_after_its_execution() -> None:
    path = Path()
    command = path.enter(
        order_type=OrderType.LIMIT,
        entry_price=D("1995.00"),
        stop_loss=D("1993.50"),
        pending_expires_at=START + timedelta(hours=8),
    )
    assert path.journal.status(command.command_id) is CommandStatus.SENT
    path.quote("2000.00")
    agree(path)
    assert (path.state.open_risk, path.state.margin_used) == (D("1.60"), D("20"))
    assert path.broker.account_info().margin == 0  # le courtier ne la compte pas encore

    path.quote("1994.70")
    (held,) = path.broker.positions()
    assert held.comment == command.comment
    path.quote("1994.80")
    agree(path)
    assert (path.state.open_risk, path.state.margin_used) == (D("1.50"), D("20"))
    assert path.state.trades_today == 1


# --- rien ne part sans les deux accords -----------------------------------------------------------------------------


def unsent(path: Path, **over: Any) -> Judged:
    sent = path.broker.send_count
    wanted = path.intent(**over)
    result = path.judge(wanted)
    assert isinstance(result, Judged), result
    with pytest.raises(CommandRefusedError):
        path.sign(wanted, result)
    assert path.broker.send_count == sent
    return result


def test_adding_to_a_losing_position_is_refused_by_compliance_alone() -> None:
    limits = path_mandate().limits.model_copy(update={"max_open_risk_multiple": D(2)})
    path = Path(PathSettings(mandate=path_mandate(limits=limits)))
    path.enter()
    path.quote("1999.50", after=31)
    result = unsent(path)
    assert result.risk.status is not RiskDecisionStatus.REJECTED
    assert failed(result) == {compliance_rules.RULE_AVERAGING_DOWN}


def test_a_gap_beyond_the_stop_locks_the_budget_and_nothing_is_sent() -> None:
    path = Path(PathSettings(mandate=path_mandate(loss_budget=LossBudget(total_usd=D("2.50")))))
    path.enter()
    path.quote("1997.00")  # stop à 1998,50 : le courtier ferme plus bas
    assert path.broker.positions() == ()
    for after in (31, 86_400):
        path.quote("2000.00", after=after)
        assert risk_rules.RULE_LOSS_BUDGET in failed(unsent(path))
    assert path.state.equity == path.broker.account_info().equity == D("96.70")


# --- la demande préparée --------------------------------------------------------------------------------------------


def test_the_request_is_the_signed_command_at_the_current_price() -> None:
    path = Path()
    command = path.enter()
    (request,) = path.requests
    assert (request.volume, request.stop_loss, request.take_profit, request.comment, request.magic) == (
        command.volume_lots,
        command.stop_loss,
        command.take_profit,
        command.comment,
        command.magic,
    )
    assert (request.price, request.deviation_points) == (D("2000.20"), command.max_deviation_points)
    path.quote("2000.50")
    (held,) = path.broker.positions()
    path.dispatcher().dispatch(path.closing(held))
    assert (path.requests[1].price, path.requests[1].position_ticket) == (D("2000.50"), held.ticket)


def accepted(path: Path, **over: Any) -> OrderCommand:
    wanted = path.intent(**over)
    result = path.judge(wanted)
    assert isinstance(result, Judged), result
    return path.sign(wanted, result)


def test_on_a_quiet_market_an_entry_is_not_sent_and_a_close_is() -> None:
    path = Path()
    command = accepted(path)
    path.clock.advance(6)  # aucune cotation depuis
    assert path.dispatcher().dispatch(command) is CommandStatus.REJECTED
    assert path.broker.send_count == 0

    path.quote("2000.00", after=31)
    path.enter()
    path.clock.advance(3600)
    (held,) = path.broker.positions()
    assert path.dispatcher().dispatch(path.closing(held)) is CommandStatus.FILLED


def test_an_entry_whose_stop_is_reached_before_the_send_is_not_sent() -> None:
    path = Path()
    command = accepted(path)
    path.quote("1998.40")
    assert path.dispatcher().dispatch(command) is CommandStatus.REJECTED
    assert path.broker.send_count == 0


def test_a_price_that_moves_before_the_send_takes_more_risk_than_approved() -> None:
    """Limite connue : la commande ne porte ni le prix jugé ni le risque approuvé. À revoir si le prix est signé."""
    path = Path()
    before = agree(path)
    path.quote("2000.00", after=31)
    command = accepted(path)
    path.quote("2005.00")
    assert path.dispatcher().dispatch(command) is CommandStatus.FILLED
    path.quote("2005.00")
    agree(path)
    assert (before.risk.risk_amount, path.state.open_risk) == (D("1.80"), D("6.80"))


def test_a_stop_is_tightened_and_an_order_cancelled_through_the_same_path() -> None:
    path = Path()
    path.enter()
    path.quote("2001.50")
    (held,) = path.broker.positions()
    tighter = path.tightening(held, "1999.50")
    assert path.dispatcher().dispatch(tighter) is CommandStatus.SENT
    (moved,) = path.broker.positions()
    assert (moved.stop_loss, moved.take_profit) == (D("1999.50"), held.take_profit)

    path = Path()
    path.enter(
        order_type=OrderType.LIMIT,
        entry_price=D("1995.00"),
        stop_loss=D("1993.50"),
        pending_expires_at=START + timedelta(hours=8),
    )
    (order,) = path.broker.open_orders()
    cancel = path.cancelling(order)
    assert path.dispatcher().dispatch(cancel) is CommandStatus.SENT
    assert path.broker.open_orders() == ()


def test_a_close_refused_because_the_price_moved_is_asked_again() -> None:
    """Exécution instantanée : sans écart autorisé, le courtier refuse dès que le prix bouge pendant l'envoi."""
    path = Path(PathSettings(gold={"execution_mode_raw": 1}))
    path.enter()
    path.quote("2001.00")
    (held,) = path.broker.positions()
    path.broker.script_send(Slippage(1))
    duty, advice = path.exit_step(path.duty(held.ticket))
    assert advice.step is ExitStep.ISSUE
    (first,) = duty.commands
    assert path.journal.status(first.command_id) is CommandStatus.REJECTED
    path.quote("2000.50")
    duty, advice = path.exit_step(duty)
    assert advice.step is ExitStep.ISSUE and path.broker.positions() == ()
    assert path.exit_step(duty)[1].step is ExitStep.DONE


# --- issue inconnue -------------------------------------------------------------------------------------------------


def test_an_entry_without_an_answer_blocks_the_next_ones_until_it_is_reconciled() -> None:
    path = Path()
    path.broker.script_send(LoseResponse())
    command = path.enter()
    assert path.journal.status(command.command_id) is CommandStatus.UNKNOWN
    path.quote("2001.00", after=31)
    refused(path, N.RISK_INPUT_UNKNOWN, RiskInputCode.ENTRY_UNSETTLED)

    window = int(START.timestamp())
    query = ReconcileQuery(
        comment=command.comment,
        magic=command.magic,
        symbol=GOLD,
        volume=command.volume_lots,
        window_start=window,
        window_end=window + 3600,
    )
    found = reconcile(path.broker, query)
    assert found.status is ReconcileStatus.FILLED
    assert path.dispatcher().settle(command, found.status) is CommandStatus.FILLED
    refused(path, N.RISK_INPUT_UNKNOWN, RiskInputCode.ENTRY_UNSETTLED)  # même instant : pas encore sûr
    path.quote("2001.00")
    agree(path)
    assert path.broker.send_count == 1 and path.state.trades_today == 1


def test_a_manual_position_on_the_judged_account_stops_every_judgement() -> None:
    """Ouverte à la main, avec ou sans stop : aucun mandat ne la porte, donc aucun jugement, et la cause se compte."""
    for stop in (D("1990.00"), None):
        path = Path()
        agree(path)
        before = path.store.reading()
        path.broker.inject_position(GOLD, Side.BUY, D("0.01"), stop_loss=stop)
        for count in (1, 2):
            path.quote("2000.50")
            refused(path, N.DEALS_REFUSED, DealCode.UNATTRIBUTED)
            assert path.service.log.not_judged == {(N.DEALS_REFUSED, DealCode.UNATTRIBUTED): count}
        assert path.service.log.judged == 1
        assert path.store.reading() == before


def test_closing_the_manual_position_does_not_resume_the_judgements() -> None:
    """Son résultat reste dans le solde du compte, sans mandat : le registre ne peut plus suivre. Reprendre demandera
    une décision du propriétaire, jamais un simple délai."""
    path = Path()
    agree(path)
    ticket = path.broker.inject_position(GOLD, Side.BUY, D("0.01"), stop_loss=D("1999.00"))
    path.quote("1998.90")
    assert ticket not in {p.ticket for p in path.broker.positions()}
    for after in (1, 86_400):
        path.quote("2000.00", after=after)
        refused(path, N.DEALS_REFUSED, DealCode.UNATTRIBUTED)


def test_our_own_position_still_closes_while_a_manual_one_stops_the_judgements() -> None:
    path = Path()
    path.enter()
    (own,) = path.broker.positions()
    manual = path.broker.inject_position(GOLD, Side.SELL, D("0.01"))
    path.quote("2000.50")
    refused(path, N.DEALS_REFUSED, DealCode.UNATTRIBUTED)
    duty, _ = path.exit_step(path.duty(own.ticket))
    assert path.exit_step(duty)[1].step is ExitStep.DONE
    assert {p.ticket for p in path.broker.positions()} == {manual}  # on ne touche jamais à celle du propriétaire


# --- le banc lui-même -----------------------------------------------------------------------------------------------


def test_the_bench_sees_every_step_of_a_judgement() -> None:
    path = Path()
    seen: list[str] = []
    path.hook = seen.append
    agree(path)
    assert tuple(seen) == STEPS


def test_the_bench_sees_every_step_of_a_refresh() -> None:
    path = Path()
    seen: list[str] = []
    path.hook = seen.append
    assert isinstance(path.refresher.refresh(A), Refreshed)
    assert tuple(seen) == REFRESH_STEPS


def test_the_register_follows_the_broker_without_any_intent() -> None:
    path = Path()
    path.enter()
    for bid in ("2000.50", "2001.30", "1999.40", "1998.00"):  # le dernier passe le stop
        path.quote(bid, after=60)
        assert isinstance(path.refresher.refresh(A), Refreshed)
        assert path.state.equity == path.broker.account_info().equity
    assert path.broker.positions() == () and path.state.cycle_realized_pnl < 0
