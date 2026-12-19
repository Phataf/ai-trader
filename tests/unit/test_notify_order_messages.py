"""Gabarits des messages d'ordre (tâche 4.11, E1 à E5) et sortie au journal seul pour le premier ordre (Q3).

Un message ne dit que ce qui est établi : « exécution complète » seulement sur une exécution complète, rien
d'« exécuté » ni de « non exécuté » tant que l'issue est incertaine, jamais une non-transmission (une absence de trace
n'en est pas la preuve), un stop « vérifié » seulement après relecture. Une provenance simulée ne porte jamais
l'étiquette XM. Tests d'abord.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from structlog.testing import capture_logs

from tests.unit.test_core_order_notices import AT, COMMAND, OTHER, event
from traderia.core.contracts.enums import (
    DEMO_EXECUTION_ORIGINS,
    CommandStatus,
    DataOrigin,
    TradingMode,
    execution_origin_allowed,
)
from traderia.core.ids import order_comment
from traderia.core.order_notices import (
    NOT_EXECUTED_STATUSES,
    SETTLED_STATUSES,
    CommandKind,
    OrderEvent,
    OrderEventKind,
    OrderNotifier,
    SettledBy,
)
from traderia.core.ports import FixedClock
from traderia.notify.messages import TELEGRAM_TEXT_LIMIT
from traderia.notify.order_messages import (
    COMMAND_KIND_LABELS,
    MODE_LABELS,
    ORIGIN_LABELS,
    OUTCOME_LABELS,
    LogOrderNotifier,
    render_order_event,
)

pytestmark = pytest.mark.unit

FULL = "exécution complète"
PARTIAL = "exécution partielle"
# Formes qui présenteraient une absence de trace comme une non-transmission.
NOT_SENT = ("non transmis", "pas transmis", "pas été transmis", "non-transmission", "jamais transmis")


def every_event() -> list[OrderEvent]:
    events = [event(kind) for kind in OrderEventKind]
    events += [event(OrderEventKind.NOT_EXECUTED, status=s, broker_retcode=10006) for s in NOT_EXECUTED_STATUSES]
    events += [
        event(OrderEventKind.OUTCOME_SETTLED, status=s, settled_by=b) for s in SETTLED_STATUSES for b in SettledBy
    ]
    return [e for base in events for e in (base, replace(base, command_kind=CommandKind.MANAGEMENT))]


def test_labels_cover_every_closed_value() -> None:
    assert set(COMMAND_KIND_LABELS) == set(CommandKind)
    assert set(MODE_LABELS) == set(TradingMode)
    allowed = {o for o in DataOrigin if any(execution_origin_allowed(m, o) for m in TradingMode)}
    assert set(ORIGIN_LABELS) == allowed
    assert set(OUTCOME_LABELS) == set(SETTLED_STATUSES)


@pytest.mark.parametrize("e", every_event(), ids=lambda e: f"{e.kind}-{e.status}-{e.settled_by}-{e.command_kind}")
def test_every_message_is_one_fixed_line_naming_reference_time_mode_and_origin(e: OrderEvent) -> None:
    text = render_order_event(e)
    assert text.startswith(("Trader IA – ", "Trader IA – ALERTE – ", "Trader IA – Rappel – "))
    assert "\n" not in text and len(text) <= TELEGRAM_TEXT_LIMIT
    assert order_comment(e.command_id) in text
    assert "2026-12-17 08:40 UTC" in text
    assert f"mode {MODE_LABELS[e.mode]}" in text
    assert f"provenance {ORIGIN_LABELS[e.data_origin]}" in text
    assert COMMAND_KIND_LABELS[e.command_kind] in text
    lowered = text.lower()
    assert not any(form in lowered for form in NOT_SENT)


@pytest.mark.parametrize("e", every_event(), ids=lambda e: f"{e.kind}-{e.status}-{e.settled_by}-{e.command_kind}")
def test_a_full_execution_is_announced_only_on_a_full_execution(e: OrderEvent) -> None:
    text = render_order_event(e)
    full = e.kind is OrderEventKind.FILLED or (
        e.kind is OrderEventKind.OUTCOME_SETTLED and e.status is CommandStatus.FILLED
    )
    assert (FULL in text) is full
    partial = e.kind is OrderEventKind.PARTIALLY_FILLED or (
        e.kind is OrderEventKind.OUTCOME_SETTLED and e.status is CommandStatus.PARTIALLY_FILLED
    )
    assert (PARTIAL in text) is partial


def test_a_transmission_is_not_an_execution() -> None:
    text = render_order_event(event(OrderEventKind.TRANSMITTED))
    assert "transmission au courtier" in text
    assert "exécution non confirmée par ce message" in text


def test_an_execution_rests_on_an_execution_report() -> None:
    for kind in (OrderEventKind.FILLED, OrderEventKind.PARTIALLY_FILLED):
        assert "constatée par un rapport d'exécution" in render_order_event(event(kind))


@pytest.mark.parametrize("status", sorted(NOT_EXECUTED_STATUSES))
def test_a_non_execution_gives_its_status_and_number_only(status: CommandStatus) -> None:
    text = render_order_event(event(OrderEventKind.NOT_EXECUTED, status=status, broker_retcode=10019))
    assert OUTCOME_LABELS[status] in text
    assert "code de retour 10019" in text
    assert "aucun renvoi automatique" in text
    assert "code de retour" not in render_order_event(event(OrderEventKind.NOT_EXECUTED, status=status))


@pytest.mark.parametrize("kind", [OrderEventKind.OUTCOME_UNKNOWN, OrderEventKind.OUTCOME_STILL_UNKNOWN])
def test_an_uncertain_outcome_claims_neither_execution_nor_non_execution(kind: OrderEventKind) -> None:
    text = render_order_event(event(kind))
    assert "issue incertaine" in text or "issue toujours incertaine" in text
    assert "réconciliation en cours, aucun renvoi automatique" in text
    assert "exécut" not in text.lower()


def test_a_reminder_says_since_when_and_what_ends_it() -> None:
    text = render_order_event(event(OrderEventKind.OUTCOME_STILL_UNKNOWN, unknown_since=AT - timedelta(minutes=20)))
    assert text.startswith("Trader IA – Rappel – ")
    assert "depuis 2026-12-17 08:20 UTC" in text
    assert "une relecture ou une décision du propriétaire" in text


def test_a_settled_outcome_says_how_it_was_settled() -> None:
    read = render_order_event(event(OrderEventKind.OUTCOME_SETTLED, settled_by=SettledBy.BROKER_READ))
    owner = render_order_event(event(OrderEventKind.OUTCOME_SETTLED, settled_by=SettledBy.OWNER_DECISION))
    assert "issue établie par relecture" in read and "propriétaire" not in read
    assert "issue fixée par décision du propriétaire" in owner and "relecture" not in owner


def test_a_server_stop_is_verified_only_by_reading_it_back() -> None:
    verified = render_order_event(event(OrderEventKind.STOP_VERIFIED))
    unverified = render_order_event(event(OrderEventKind.STOP_UNVERIFIED))
    assert "stop serveur vérifié par relecture" in verified
    assert unverified.startswith("Trader IA – ALERTE – ")
    assert "stop serveur non vérifié" in unverified
    assert "aucune relecture n'a montré le stop demandé" in unverified
    assert "vérifié par relecture" not in unverified


def test_a_simulated_origin_never_wears_the_xm_label() -> None:
    simulated = [e for e in every_event() if e.data_origin is DataOrigin.SIMULATED]
    assert simulated
    for e in simulated:  # la référence, aléatoire, est retirée : elle pourrait contenir ces deux lettres
        assert "XM" not in render_order_event(e).replace(e.reference, "")
    for origin in DEMO_EXECUTION_ORIGINS - {DataOrigin.SIMULATED}:
        e = event(data_origin=origin)
        assert "XM" in render_order_event(e).replace(e.reference, "")


# --- Sortie au journal seul (Q3 : journal et interface pour le premier ordre ; Telegram demande un accord distinct).


def test_the_log_notifier_writes_the_closed_fields_and_the_fixed_text() -> None:
    sink = LogOrderNotifier(FixedClock(AT))
    assert isinstance(sink, OrderNotifier)
    e = event(OrderEventKind.NOT_EXECUTED, broker_retcode=10019)
    with capture_logs() as logs:
        sink.notify(e)
    assert logs == [
        {
            "event": "notify.order",
            "log_level": "info",
            "kind": "NOT_EXECUTED",
            "reference": order_comment(COMMAND),
            "status": "REJECTED",
            "retcode": 10019,
            "settled_by": None,
            "mode": "DEMO",
            "data_origin": "SIMULATED",
            "at": AT.isoformat(),
            "text": render_order_event(e),
        }
    ]


def test_a_repeated_reminder_is_logged_once_per_window_and_again_after_it() -> None:
    clock = FixedClock(AT)
    sink = LogOrderNotifier(clock)
    reminder = event(OrderEventKind.OUTCOME_STILL_UNKNOWN)
    with capture_logs() as logs:
        sink.notify(reminder)
        clock.advance(899)
        sink.notify(reminder)
        sink.notify(event(OrderEventKind.OUTCOME_STILL_UNKNOWN, command_id=OTHER))
        clock.advance(1)
        sink.notify(reminder)
    assert [(entry["event"], entry["reference"]) for entry in logs] == [
        ("notify.order", order_comment(COMMAND)),
        ("notify.order_duplicate", order_comment(COMMAND)),
        ("notify.order", order_comment(OTHER)),
        ("notify.order", order_comment(COMMAND)),
    ]
    assert "text" not in logs[1]


def test_distinct_transitions_of_one_command_are_never_merged() -> None:
    sink = LogOrderNotifier(FixedClock(AT))
    with capture_logs() as logs:
        for kind in (OrderEventKind.TRANSMITTED, OrderEventKind.OUTCOME_UNKNOWN, OrderEventKind.OUTCOME_SETTLED):
            sink.notify(event(kind))
    assert [entry["event"] for entry in logs] == ["notify.order"] * 3
