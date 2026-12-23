"""Intentions perdues (preuve d'audit) : comptées avec les refus non enregistrés, jamais prises pour zéro.

Une intention perdue est échue sans issue prouvée : la trace dit la perte, pas son motif. Tant que la base ne porte pas
la table des issues, rien ne l'inscrit : le comptage est indisponible, ce qui n'est pas « aucune perte ».
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from tests.unit.test_api_read import NOW, FakeRepository
from tests.unit.test_api_simulated_sessions import audit_stream, rows_of
from traderia.api import simulation_chain
from traderia.api.accounts import DeclaredAccounts
from traderia.api.schemas import Availability, IncidentsResponse, ResponseMeta
from traderia.api.simulation_chain import SimulationRows, incidents_response
from traderia.api.views import Assembler
from traderia.core.contracts import AuditEvent
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.storage.audit import AuditLog

pytestmark = pytest.mark.unit

LOST = "entry_intent.lost"
INTENT = UUID("01890a5d-ac96-774b-bcce-b302099a8057")
OTHER = UUID("01890a5d-ac96-774b-bcce-b302099a8058")
DECIDED = datetime(2026, 12, 8, 7, 0, tzinfo=UTC)


def meta() -> ResponseMeta:
    return ResponseMeta(generated_at=DECIDED, database=Availability.AVAILABLE, environment=EnvironmentKind.SIMULATION)


def lost_event(subject: str | None) -> AuditEvent:
    return AuditEvent(
        event_id=OTHER,
        seq=0,
        occurred_at=DECIDED,
        actor="control",
        category="ORDER",
        action=LOST,
        subject_id=subject,
        payload={"account_ref": "sim-s01"},
        prev_hash="0" * 64,
    )


def counted(rows: SimulationRows, refused: set[UUID], lost: set[UUID]) -> IncidentsResponse:
    return incidents_response(meta(), rows, Availability.AVAILABLE, frozenset(refused), frozenset(lost))


def rejected_row(intent_id: UUID) -> dict[str, Any]:
    return {
        "intent_id": intent_id,
        "decided_at": DECIDED,
        "status": "REJECTED",
        "failed_rules": ["max-open-risk"],
        "data_origin": "SIMULATED",
    }


def test_without_the_outcome_table_the_count_of_losses_is_unavailable_and_not_zero() -> None:
    response = counted(SimulationRows(outcomes_recorded=False), {INTENT}, set())
    assert (response.unrecorded_refusals, response.lost_intents) == (1, None)


def test_with_the_table_and_no_loss_the_count_of_losses_is_zero() -> None:
    response = counted(SimulationRows(outcomes_recorded=True), set(), set())
    assert (response.unrecorded_refusals, response.lost_intents) == (0, 0)


def test_a_loss_is_counted_with_the_unrecorded_refusals() -> None:
    response = counted(SimulationRows(outcomes_recorded=True), {INTENT}, {OTHER})
    assert (response.unrecorded_refusals, response.lost_intents) == (2, 1)


def test_an_intent_both_refused_and_lost_is_counted_once_and_keeps_its_known_refusal() -> None:
    response = counted(SimulationRows(outcomes_recorded=True), {INTENT}, {INTENT})
    assert (response.unrecorded_refusals, response.lost_intents) == (1, 0)


def test_a_lost_intent_already_listed_as_a_refusal_is_not_counted_again() -> None:
    rows = SimulationRows(outcomes_recorded=True, risk=(rejected_row(INTENT),))
    response = counted(rows, set(), {INTENT})
    assert [item.intent_id for item in response.refusals] == [INTENT]
    assert (response.unrecorded_refusals, response.lost_intents) == (0, 0)


def test_a_written_loss_is_counted_even_if_the_table_was_not_found() -> None:
    response = counted(SimulationRows(outcomes_recorded=False), set(), {INTENT})
    assert (response.unrecorded_refusals, response.lost_intents) == (1, 1)


@pytest.mark.parametrize("subject", [None, "intention"])
def test_a_loss_without_a_readable_intent_makes_the_count_unknown(subject: str | None) -> None:
    assert simulation_chain.audited_losses([lost_event(str(INTENT)), lost_event(subject)]) is None


def test_only_loss_events_are_read_as_losses() -> None:
    other = lost_event(str(OTHER)).model_copy(update={"action": "order_command.refused"})
    assert simulation_chain.audited_losses([lost_event(str(INTENT)), other]) == frozenset({INTENT})


@pytest.mark.parametrize(("refused", "lost"), [(None, frozenset()), (frozenset(), None)])
def test_an_unread_audit_leaves_both_counts_unknown(
    refused: frozenset[UUID] | None, lost: frozenset[UUID] | None
) -> None:
    rows = SimulationRows(outcomes_recorded=True)
    response = incidents_response(meta(), rows, Availability.AVAILABLE, refused, lost)
    assert (response.unrecorded_refusals, response.lost_intents) == (None, None)


class Reads:
    def simulation_rows(self) -> SimulationRows:
        return SimulationRows()


def test_the_served_incidents_read_the_losses_from_the_verified_journal(tmp_path: Path) -> None:
    clock = FixedClock(NOW)
    journal = AuditLog(tmp_path / "audit.jsonl", clock, actor="control")
    journal.record("ORDER", LOST, subject_id=str(INTENT), payload={"account_ref": "sim-s01"})
    bodies = [event.model_dump(mode="json") for event in journal.events()]
    assembler = Assembler(
        FakeRepository(chain_streams=(audit_stream(rows_of(bodies)),)),
        clock,
        lambda: DeclaredAccounts(Availability.NOT_DEPLOYED),
        simulation_reads=Reads(),
    )
    response = assembler.incidents()
    assert (response.unrecorded_refusals, response.lost_intents) == (1, 1)
