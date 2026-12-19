"""Séance de trading simulé (MVP 3) de bout en bout sur le banc du chantier 1 : EURUSD fictif, SIMULATED seulement.

Intentions des stratégies de la bibliothèque -> Risk Engine -> Compliance Engine -> commande signée -> préparation ->
passerelle -> courtier factice. Le compte rendu (R seulement) se tire de l'historique des transactions du courtier.
"""

from __future__ import annotations

import json

import pytest

from tests.simulated_session_support import EURUSD, SEED, SESSION_BARS, SimulatedSession, strategy_ids
from traderia.core.contracts import Approach, DataOrigin, OrderType
from traderia.core.contracts.enums import CommandStatus, ComplianceStatus, RiskDecisionStatus
from traderia.core.ports import BrokerOrderType, DealEntryRaw, TradeAction
from traderia.lab.simulated_session import HEADER, to_json, to_markdown
from traderia.strategies import MEAN_REVERSION, TREND_BREAKOUT

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def session() -> SimulatedSession:
    return SimulatedSession().run()


def test_both_library_strategies_propose_and_some_entries_are_sent(session: SimulatedSession) -> None:
    assert strategy_ids(session.intents) == {MEAN_REVERSION.strategy_id, TREND_BREAKOUT.strategy_id}
    assert session.signed, "la séance doit envoyer au moins une entrée"
    assert session.bar_count == SESSION_BARS


def test_every_send_is_a_signed_command_with_both_decisions(session: SimulatedSession) -> None:
    broker = session.path.broker
    assert broker.send_count == len(session.signed) == len(session.path.requests)
    for command in session.signed:
        judged = session.judged[command.intent_id]
        assert judged.risk.status is not RiskDecisionStatus.REJECTED
        assert judged.compliance.status is not ComplianceStatus.REJECTED
        assert (command.risk_decision_id, command.compliance_decision_id) == (
            judged.risk.decision_id,
            judged.compliance.decision_id,
        )
        assert session.path.journal.status(command.command_id) is CommandStatus.FILLED


def test_what_either_engine_refuses_is_never_signed_nor_sent(session: SimulatedSession) -> None:
    assert len(session.signed) + len(session.refused) == len(session.intents)
    assert not {c.intent_id for c in session.signed} & {i.intent_id for i in session.refused}
    for wanted in session.refused:
        judged = session.judged[wanted.intent_id]
        assert (
            RiskDecisionStatus.REJECTED is judged.risk.status or ComplianceStatus.REJECTED is judged.compliance.status
        )


def test_only_market_entries_reach_the_broker_and_no_stop_is_ever_moved(session: SimulatedSession) -> None:
    by_id = {i.intent_id: i for i in session.intents}
    assert {r.action for r in session.path.requests} == {TradeAction.DEAL}  # ni SLTP, ni ordre en attente
    assert {r.order_type for r in session.path.requests} <= {BrokerOrderType.BUY, BrokerOrderType.SELL}
    assert all(i.order_type is OrderType.MARKET for i in session.intents)
    for command, request in zip(session.signed, session.path.requests, strict=True):
        wanted = by_id[command.intent_id]
        assert request.stop_loss == command.stop_loss == wanted.stop_loss
        assert request.take_profit == command.take_profit == wanted.take_profit
    for position in session.path.broker.positions():
        command = next(c for c in session.signed if c.comment == position.comment)
        assert position.stop_loss == command.stop_loss


def test_never_two_positions_at_once(session: SimulatedSession) -> None:
    assert session.most_open == 1


def test_the_session_trades_eurusd_only_on_simulated_data(session: SimulatedSession) -> None:
    assert session.path.broker.symbol_names() == (EURUSD,)
    assert session.path.broker.data_origin is DataOrigin.SIMULATED
    assert {i.symbol for i in session.intents} == {EURUSD}
    assert {i.data_origin for i in session.intents} == {DataOrigin.SIMULATED}
    assert {i.source.approach for i in session.intents} == {Approach.DETERMINISTIC}
    assert session.path.settings.mandate.allowed_symbols == (EURUSD,)


def test_the_report_follows_the_broker_deals(session: SimulatedSession) -> None:
    record = session.record()
    deals = session.deals()
    outs = [d for d in deals if d.entry_raw == DealEntryRaw.OUT]
    assert len(record.trades) == len(outs)
    assert len(record.trades) + record.open_positions == len(session.signed)
    assert (record.intents, record.signed, record.sent) == (
        len(session.intents),
        len(session.signed),
        session.path.broker.send_count,
    )
    assert sorted(t.exit for t in record.trades) == sorted(d.price for d in outs)
    assert sum(n for _, n in record.refusals) >= len(session.refused)


def test_the_report_is_simulated_and_headed_as_such(session: SimulatedSession) -> None:
    payload = json.loads(to_json(session.record()))
    assert payload["header"] == HEADER
    assert payload["data_origin"] == "SIMULATED"
    assert payload["seed"] == SEED
    assert payload["bar_count"] == SESSION_BARS
    assert to_markdown(session.record()).startswith(f"# {HEADER}\n")


def test_two_sessions_with_the_same_seed_give_byte_identical_reports(session: SimulatedSession) -> None:
    again = SimulatedSession().run()
    assert to_json(again.record()).encode() == to_json(session.record()).encode()
    assert to_markdown(again.record()).encode() == to_markdown(session.record()).encode()


def test_another_seed_gives_another_session(session: SimulatedSession) -> None:
    other = SimulatedSession(seed=SEED + 1).run()
    assert to_json(other.record()) != to_json(session.record())
