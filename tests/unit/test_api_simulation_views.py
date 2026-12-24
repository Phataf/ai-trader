"""Assemblage des écrans de la simulation à partir des lignes des vues (sans base).

Les requêtes et les vues sont prouvées sur PostgreSQL (``tests/integration/test_pg_ui_simulation_views.py``) ; ici, les
règles d'assemblage : une décision par intention, jamais « aucun refus » si l'audit en compte, et jamais une liste
amputée sans le dire.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest

from traderia.api.schemas import Availability, LimitUsageView, MandateRiskView, ResponseMeta, RiskResponse
from traderia.api.simulation_chain import (
    SimulationRows,
    audited_refusals,
    chain_response,
    incidents_response,
    with_consumption,
)
from traderia.core.contracts import AuditEvent
from traderia.core.provenance import EnvironmentKind

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 8, 7, 0, tzinfo=UTC)
INTENT = UUID("01890a5d-ac96-774b-bcce-b302099a8057")
OTHER = UUID("01890a5d-ac96-774b-bcce-b302099a8058")
COMMAND = UUID("01890a5d-ac96-774b-bcce-b302099a8059")


def meta() -> ResponseMeta:
    return ResponseMeta(generated_at=NOW, database=Availability.AVAILABLE, environment=EnvironmentKind.SIMULATION)


def intent_row(intent_id: UUID = INTENT, **over: Any) -> dict[str, Any]:
    return {
        "intent_id": intent_id,
        "account_ref": "sim-s01",
        "created_at": NOW,
        "symbol": "XAUUSD",
        "side": "BUY",
        "order_type": "MARKET",
        "strategy_id": "xau-orb",
        "data_origin": "SIMULATED",
        **over,
    }


def risk_row(intent_id: UUID = INTENT, **over: Any) -> dict[str, Any]:
    return {
        "intent_id": intent_id,
        "decided_at": NOW,
        "status": "APPROVED",
        "volume_lots": Decimal("0.02"),
        "failed_rules": [],
        "risk_amount": Decimal("2.5"),
        "margin_required": Decimal("10"),
        "ledger_equity_before": Decimal("100"),
        "data_origin": "SIMULATED",
        **over,
    }


def refused_row(intent_id: UUID = INTENT, **over: Any) -> dict[str, Any]:
    rejected: dict[str, Any] = {"status": "REJECTED", "volume_lots": None, "failed_rules": ["max-open-risk"]}
    return risk_row(intent_id, **{**rejected, "risk_amount": None, "margin_required": None, **over})


def command_row(intent_id: UUID = INTENT) -> dict[str, Any]:
    return {
        "command_id": COMMAND,
        "intent_id": intent_id,
        "created_at": NOW + timedelta(seconds=1),
        "expires_at": NOW + timedelta(seconds=31),
        "data_origin": "SIMULATED",
    }


def position_row(**over: Any) -> dict[str, Any]:
    return {
        "position_id": OTHER,
        "account_ref": "sim-s01",
        "symbol": "XAUUSD",
        "side": "BUY",
        "opened_at": NOW,
        "closed_at": None,
        "volume_lots": Decimal("0.02"),
        "entry_price": Decimal("4560"),
        "exit_price": None,
        "net_profit": None,
        "data_origin": "SIMULATED",
        **over,
    }


def consumed(rows: SimulationRows, limit: str) -> tuple[str | None, Availability]:
    """Part consommée d'une seule limite d'un seul mandat ; les autres champs ne servent pas au compte."""
    usage_fields: dict[str, Any] = {"limit": limit, "used": None}
    usage = LimitUsageView.model_construct(**usage_fields)
    mandate_fields: dict[str, Any] = {"account_refs": ("sim-s01",), "simulated_account_refs": (), "limits": (usage,)}
    response_fields: dict[str, Any] = {"mandates": (MandateRiskView.model_construct(**mandate_fields),)}
    response = RiskResponse.model_construct(**response_fields)
    (found,) = with_consumption(response, rows, Availability.AVAILABLE, NOW.date()).mandates[0].limits
    return found.used, found.used_availability


def refusal_event(subject: str | None, reason: str = "assembly") -> AuditEvent:
    return AuditEvent(
        event_id=OTHER,
        seq=0,
        occurred_at=NOW,
        actor="control",
        category="ORDER",
        action="order_command.refused",
        subject_id=subject,
        payload={"reason": reason},
        prev_hash="0" * 64,
    )


def test_a_later_decision_never_replaces_the_one_of_the_command() -> None:
    later = refused_row(decided_at=NOW + timedelta(seconds=5))
    rows = SimulationRows(intents=(intent_row(),), risk=(later, risk_row()), commands=(command_row(),))
    response = chain_response(meta(), rows, Availability.AVAILABLE)
    (chain,) = response.chains
    assert chain.risk is not None
    assert (chain.risk.status, chain.risk.risk_amount) == ("APPROVED", "2.5")


def test_without_a_command_the_latest_decision_is_shown_once() -> None:
    later = refused_row(decided_at=NOW + timedelta(seconds=5))
    rows = SimulationRows(intents=(intent_row(),), risk=(later, risk_row()))
    (chain,) = chain_response(meta(), rows, Availability.AVAILABLE).chains
    assert chain.risk is not None
    assert (chain.risk.status, chain.command) == ("REJECTED", None)


@pytest.mark.parametrize("reason", ["assembly", "intent_not_recorded", "replay", "decision_conflict"])
def test_every_audited_refusal_is_counted_whatever_its_reason(reason: str) -> None:
    assert audited_refusals([refusal_event(str(INTENT), reason)]) == frozenset({INTENT})


@pytest.mark.parametrize("subject", [None, "intention"])
def test_a_refusal_without_a_readable_intent_makes_the_count_unknown(subject: str | None) -> None:
    assert audited_refusals([refusal_event(str(OTHER)), refusal_event(subject)]) is None


def test_an_audited_refusal_without_a_rejected_decision_is_counted_apart() -> None:
    rows = SimulationRows(risk=(risk_row(), refused_row(OTHER)))
    response = incidents_response(meta(), rows, Availability.AVAILABLE, frozenset({INTENT, OTHER}))
    assert [item.intent_id for item in response.refusals] == [OTHER]
    assert response.unrecorded_refusals == 1


def test_a_refused_replay_of_a_commanded_intent_is_not_a_refused_order() -> None:
    rows = SimulationRows(risk=(risk_row(),), commands=(command_row(),))
    refused = audited_refusals([refusal_event(str(INTENT), "replay")])
    assert incidents_response(meta(), rows, Availability.AVAILABLE, refused).unrecorded_refusals == 0


def test_an_unread_audit_leaves_the_count_unknown() -> None:
    response = incidents_response(meta(), SimulationRows(), Availability.AVAILABLE, None)
    assert (response.refusals, response.unrecorded_refusals) == ((), None)


@pytest.mark.parametrize(("field", "value"), [("symbol", None), ("account_ref", "autre"), ("side", "HOLD")])
def test_one_unreadable_row_makes_the_section_unavailable(field: str, value: str | None) -> None:
    rows = SimulationRows(intents=(intent_row(), intent_row(OTHER, **{field: value})))
    response = chain_response(meta(), rows, Availability.AVAILABLE)
    expected = Availability.AVAILABLE if field == "account_ref" else Availability.UNAVAILABLE
    assert response.availability is expected
    assert len(response.chains) == (2 if field == "account_ref" else 0)


@pytest.mark.parametrize("status", ["SENDING", "UNKNOWN", "FILLED", None])
def test_the_outcome_is_shown_as_written_and_nothing_of_the_broker_is_invented(status: str | None) -> None:
    reported = None if status is None else NOW  # état inconnu : son heure aussi
    execution = {"command_id": COMMAND, "reported_at": reported, "status": status, "data_origin": "SIMULATED"}
    rows = SimulationRows(intents=(intent_row(),), commands=(command_row(),), executions=(execution,))
    (chain,) = chain_response(meta(), rows, Availability.AVAILABLE).chains
    assert chain.execution is not None
    assert (chain.execution.status, chain.execution.reported_at) == (status, reported)
    assert chain.execution.broker_ticket_present == "UNREAD"
    assert (chain.execution.fill_price, chain.execution.filled_volume_lots) == (None, None)
    assert (chain.execution.broker_retcode, chain.execution.slippage_points) == (None, None)


def test_an_empty_view_of_blocks_never_says_there_is_no_block() -> None:
    response = incidents_response(meta(), SimulationRows(), Availability.AVAILABLE, frozenset())
    assert (response.blocks_availability, response.blocks) == (Availability.NOT_DEPLOYED, ())
    assert response.refusals_availability is Availability.AVAILABLE


@pytest.mark.parametrize("row", [risk_row, refused_row], ids=["approved", "rejected"])
def test_unreadable_checks_are_unread_and_never_no_rule(row: Callable[..., dict[str, Any]]) -> None:
    rows = SimulationRows(intents=(intent_row(),), risk=(row(failed_rules=None),))
    (chain,) = chain_response(meta(), rows, Availability.AVAILABLE).chains
    assert chain.risk is not None
    assert chain.risk.failed_rules is None
    incidents = incidents_response(meta(), rows, Availability.AVAILABLE, frozenset())
    assert [item.failed_rules for item in incidents.refusals] == ([None] if row is refused_row else [])


def test_a_damaged_position_stays_shown_with_an_unknown_state_and_result() -> None:
    damaged = position_row(symbol=None, side=None, opened_at=None, volume_lots=None, entry_price=None)
    response = chain_response(meta(), SimulationRows(positions=(damaged,)), Availability.AVAILABLE)
    (position,) = response.positions
    assert (position.status, position.volume_lots, position.net_profit) == (None, None, None)


def test_a_damaged_transaction_tied_to_no_position_makes_the_section_say_so() -> None:
    rows = SimulationRows(positions=(position_row(position_id=None),))
    assert chain_response(meta(), rows, Availability.AVAILABLE).availability is Availability.UNAVAILABLE
    assert consumed(rows, "max_positions") == (None, Availability.UNAVAILABLE)


@pytest.mark.parametrize(
    ("limit", "over", "expected"),
    [
        ("max_positions", {}, ("1", Availability.AVAILABLE)),
        ("max_positions", {"volume_lots": None}, (None, Availability.UNKNOWN)),
        ("max_trades_per_day", {}, ("1", Availability.AVAILABLE)),
        ("max_trades_per_day", {"opened_at": None}, (None, Availability.UNKNOWN)),
    ],
    ids=["open", "open-unknown", "today", "today-unknown"],
)
def test_an_unknown_position_is_never_a_partial_count(
    limit: str, over: dict[str, Any], expected: tuple[str | None, Availability]
) -> None:
    assert consumed(SimulationRows(positions=(position_row(**over),)), limit) == expected


@pytest.mark.parametrize("availability", [Availability.UNAVAILABLE, Availability.NOT_DEPLOYED])
def test_unread_views_say_so_and_never_an_empty_success(availability: Availability) -> None:
    chain = chain_response(meta(), None, availability)
    incidents = incidents_response(meta(), None, availability, frozenset({INTENT}))
    assert (chain.availability, chain.chains, chain.positions) == (availability, (), ())
    assert (incidents.refusals_availability, incidents.unrecorded_refusals) == (availability, None)
