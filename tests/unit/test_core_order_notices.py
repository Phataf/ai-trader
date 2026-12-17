"""Port des notifications d'ordre (tâche 4.11, E1 à E5) : l'événement est en liste fermée, sans montant ni texte libre.

Le producteur (passerelle d'exécution, chantier 1) appelle ``OrderNotifier.notify`` à chaque transition de commande ;
le port vit dans le noyau pour qu'aucun paquet producteur n'ait à importer ``traderia.notify``. Tests d'abord.
"""

from __future__ import annotations

from dataclasses import fields
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import pytest

from traderia.core.contracts.enums import CommandStatus, DataOrigin, TradingMode, execution_origin_allowed
from traderia.core.ids import order_comment
from traderia.core.order_notices import (
    NOT_EXECUTED_STATUSES,
    SETTLED_STATUSES,
    CommandKind,
    OrderEvent,
    OrderEventKind,
    OrderNotifier,
    RecordingOrderNotifier,
    SettledBy,
)

pytestmark = pytest.mark.unit

AT = datetime(2026, 12, 17, 8, 40, tzinfo=UTC)
COMMAND = UUID("01937a2e-5f00-7abc-8def-0123456789ab")
OTHER = UUID("01937a2e-5f00-7abc-8def-ba9876543210")


def event(kind: OrderEventKind = OrderEventKind.TRANSMITTED, **change: Any) -> OrderEvent:
    values: dict[str, Any] = {
        "kind": kind,
        "command_id": COMMAND,
        "command_kind": CommandKind.ORDER,
        "occurred_at": AT,
        "mode": TradingMode.DEMO,
        "data_origin": DataOrigin.SIMULATED,
    }
    if kind is OrderEventKind.NOT_EXECUTED:
        values["status"] = CommandStatus.REJECTED
    if kind is OrderEventKind.OUTCOME_SETTLED:
        values |= {"status": CommandStatus.FILLED, "settled_by": SettledBy.BROKER_READ}
    if kind is OrderEventKind.OUTCOME_STILL_UNKNOWN:
        values["unknown_since"] = AT - timedelta(minutes=20)
    return OrderEvent(**(values | change))


def test_the_event_carries_a_closed_set_of_fields_without_amounts_or_broker_text() -> None:
    names = {f.name for f in fields(OrderEvent)}
    assert names == {
        "kind",
        "command_id",
        "command_kind",
        "occurred_at",
        "mode",
        "data_origin",
        "status",
        "broker_retcode",
        "settled_by",
        "unknown_since",
    }
    # Ni prix, ni volume, ni ticket, ni identité de compte, ni texte libre du courtier.
    assert not names & {"broker_comment", "price", "fill_price", "volume_lots", "order_ticket", "account_ref"}


@pytest.mark.parametrize("kind", list(OrderEventKind))
def test_every_kind_builds_with_its_required_fields(kind: OrderEventKind) -> None:
    assert event(kind).kind is kind


@pytest.mark.parametrize("at", [AT.replace(tzinfo=None), AT.astimezone(timezone(timedelta(hours=1)))])
def test_the_instant_is_utc_with_an_explicit_zone(at: datetime) -> None:
    with pytest.raises(ValueError, match="UTC"):
        event(occurred_at=at)


@pytest.mark.parametrize("mode", list(TradingMode))
@pytest.mark.parametrize("origin", list(DataOrigin))
def test_mode_and_origin_follow_the_execution_rule(mode: TradingMode, origin: DataOrigin) -> None:
    if execution_origin_allowed(mode, origin):
        assert event(mode=mode, data_origin=origin).data_origin is origin
    else:
        with pytest.raises(ValueError, match="provenance"):
            event(mode=mode, data_origin=origin)


def test_not_executed_names_one_final_status_without_a_fill() -> None:
    assert (
        frozenset({CommandStatus.REJECTED, CommandStatus.FAILED, CommandStatus.CANCELLED, CommandStatus.EXPIRED})
        == NOT_EXECUTED_STATUSES
    )
    for status in CommandStatus:
        if status in NOT_EXECUTED_STATUSES:
            assert event(OrderEventKind.NOT_EXECUTED, status=status).status is status
        else:
            with pytest.raises(ValueError, match="statut"):
                event(OrderEventKind.NOT_EXECUTED, status=status)
    with pytest.raises(ValueError, match="statut"):
        event(OrderEventKind.NOT_EXECUTED, status=None)


def test_a_settled_outcome_is_never_uncertain_nor_in_flight() -> None:
    assert frozenset({CommandStatus.UNKNOWN, CommandStatus.PENDING, CommandStatus.SENDING}).isdisjoint(SETTLED_STATUSES)
    for status in CommandStatus:
        if status in SETTLED_STATUSES:
            assert event(OrderEventKind.OUTCOME_SETTLED, status=status).status is status
        else:
            with pytest.raises(ValueError, match="statut"):
                event(OrderEventKind.OUTCOME_SETTLED, status=status)


def test_a_settled_outcome_names_who_settled_it() -> None:
    with pytest.raises(ValueError, match="établie"):
        event(OrderEventKind.OUTCOME_SETTLED, settled_by=None)
    for kind in OrderEventKind:
        if kind is not OrderEventKind.OUTCOME_SETTLED:
            with pytest.raises(ValueError, match="établie"):
                event(kind, settled_by=SettledBy.OWNER_DECISION)


@pytest.mark.parametrize(
    "kind", [k for k in OrderEventKind if k not in (OrderEventKind.NOT_EXECUTED, OrderEventKind.OUTCOME_SETTLED)]
)
def test_a_status_appears_only_where_it_means_something(kind: OrderEventKind) -> None:
    with pytest.raises(ValueError, match="statut"):
        event(kind, status=CommandStatus.FILLED)


def test_the_return_code_is_a_bounded_number_on_a_non_execution_only() -> None:
    assert event(OrderEventKind.NOT_EXECUTED, broker_retcode=10019).broker_retcode == 10019
    assert event(OrderEventKind.NOT_EXECUTED).broker_retcode is None
    for bad in (-1, 100_000, True):
        with pytest.raises(ValueError, match="code de retour"):
            event(OrderEventKind.NOT_EXECUTED, broker_retcode=bad)
    for kind in OrderEventKind:
        if kind is not OrderEventKind.NOT_EXECUTED:
            with pytest.raises(ValueError, match="code de retour"):
                event(kind, broker_retcode=10009)


def test_a_reminder_says_since_when_the_outcome_is_uncertain() -> None:
    with pytest.raises(ValueError, match="depuis"):
        event(OrderEventKind.OUTCOME_STILL_UNKNOWN, unknown_since=None)
    with pytest.raises(ValueError, match="depuis"):
        event(OrderEventKind.OUTCOME_STILL_UNKNOWN, unknown_since=AT + timedelta(seconds=1))
    with pytest.raises(ValueError, match="UTC"):
        event(OrderEventKind.OUTCOME_STILL_UNKNOWN, unknown_since=AT.replace(tzinfo=None))
    for kind in OrderEventKind:
        if kind is not OrderEventKind.OUTCOME_STILL_UNKNOWN:
            with pytest.raises(ValueError, match="depuis"):
                event(kind, unknown_since=AT)


def test_the_reference_is_the_comment_placed_on_the_broker_order() -> None:
    assert event().reference == order_comment(COMMAND)


def test_reminders_of_one_command_share_a_key_and_other_events_do_not() -> None:
    first = event(OrderEventKind.OUTCOME_STILL_UNKNOWN)
    later = event(OrderEventKind.OUTCOME_STILL_UNKNOWN, occurred_at=AT + timedelta(minutes=5))
    assert first.dedup_key == later.dedup_key
    assert first.dedup_key != event(OrderEventKind.OUTCOME_STILL_UNKNOWN, command_id=OTHER).dedup_key
    keys = {event(kind).dedup_key for kind in OrderEventKind}
    assert len(keys) == len(OrderEventKind)
    settled = {event(OrderEventKind.OUTCOME_SETTLED, status=s).dedup_key for s in SETTLED_STATUSES}
    assert len(settled) == len(SETTLED_STATUSES)
    assert order_comment(COMMAND) in first.dedup_key


def test_the_recording_notifier_keeps_every_event_in_order_and_fits_the_port() -> None:
    sink = RecordingOrderNotifier()
    assert isinstance(sink, OrderNotifier)
    first, second = event(), event(OrderEventKind.FILLED)
    sink.notify(first)
    sink.notify(second)
    assert sink.events == [first, second]
