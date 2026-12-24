"""Sorties décidées quand l'heure d'ouverture d'une position est refusée : ``MandateExits`` et ``SessionExits``.

L'arrêt demandé ne lit aucune heure. La durée de détention, elle, ne se devine pas : elle se dit inconnue, l'étape
échoue, donc aucune entrée ne part, et les autres règles s'appliquent quand même.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import pytest
from structlog.testing import capture_logs

from tests.unit.test_control_service_mandate_exits import CUTOFF, FRIDAY, MAGIC, THURSDAY, A, Bench, position
from tests.unit.test_control_service_session_closing import exits
from traderia.control_service.session_closing import SessionExits
from traderia.core.contracts.cycles import HoldingRules

pytestmark = pytest.mark.unit

OLD = THURSDAY - timedelta(days=30)
LIMITED = HoldingRules(max_holding_days=1, weekend_positions_allowed=True)


@dataclass(frozen=True)
class Held:
    position_ticket: int = 1
    magic: int = MAGIC
    opened_at: datetime | None = None


def stopping(bench: Bench) -> SessionExits:
    session = exits(bench)
    session.close_everything()
    return session


# --- durée maximale ---------------------------------------------------------------------------------------------------


def test_an_unknown_opening_hour_is_told_and_guessed_by_nobody() -> None:
    bench = Bench(THURSDAY, holding=LIMITED)
    with capture_logs() as logs:
        assert bench.exits().decide([Held(1), position(2, opened_at=OLD)], server_offset_seconds=7200) is False
    assert bench.due() == [2]  # l'heure connue de l'une se lit toujours
    (told,) = [log for log in logs if log["event"] == "mandate_exits.holding_unknown"]
    assert (told["log_level"], told["account_ref"], told["position_tickets"]) == ("critical", A, [1])


def test_without_a_maximum_duration_no_hour_is_needed() -> None:
    bench = Bench(THURSDAY, holding=HoldingRules(max_holding_days=None))
    assert bench.exits().decide([Held(1)], server_offset_seconds=7200) is True
    assert bench.due() == []


@pytest.mark.parametrize("offset", [7200, None])
def test_the_weekend_closes_a_position_without_an_hour(offset: int | None) -> None:
    bench = Bench(CUTOFF if offset else FRIDAY, holding=HoldingRules(max_holding_days=1))
    with capture_logs() as logs:
        assert bench.exits().decide([Held(1)], server_offset_seconds=offset) is True
    assert bench.due() == [1]  # elle se ferme : sa durée n'a plus à être connue
    assert "mandate_exits.holding_unknown" not in [log["event"] for log in logs]


def test_a_position_already_due_is_no_longer_unknown() -> None:
    bench = Bench(THURSDAY, holding=LIMITED)
    bench.exits().decide([position(1, opened_at=OLD)], server_offset_seconds=7200)
    assert bench.due() == [1]
    assert bench.exits().decide([Held(1)], server_offset_seconds=7200) is True


# --- arrêt demandé ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("offset", [7200, None])
def test_the_requested_stop_closes_everything_without_any_hour(offset: int | None) -> None:
    bench = Bench(THURSDAY, holding=LIMITED)
    session = stopping(bench)
    with capture_logs() as logs:
        assert session.decide([Held(1), Held(2)], server_offset_seconds=offset) is True
    assert bench.due() == [1, 2]
    assert [log["event"] for log in logs if log["log_level"] == "critical"] == []


def test_the_requested_stop_never_waits_for_the_rules_of_the_mandate() -> None:
    """Même si la lecture du mandat casse, tout est déjà inscrit."""
    bench = Bench(THURSDAY, holding=LIMITED)

    def crash() -> None:
        raise ZeroDivisionError

    mandate = bench.exits()
    mandate._mandate = crash
    session = SessionExits(bench.recovery, mandate, account_ref=A, magic=MAGIC)
    session.close_everything()
    with pytest.raises(ZeroDivisionError):  # un défaut reste visible
        session.decide([Held(1), Held(2)], server_offset_seconds=None)
    assert bench.due() == [1, 2]


def test_a_position_of_another_program_without_an_hour_stays_untouched() -> None:
    bench = Bench(THURSDAY)
    session = stopping(bench)
    assert session.decide([Held(1), Held(2, magic=MAGIC + 1)], server_offset_seconds=None) is False
    assert bench.due() == [1]
