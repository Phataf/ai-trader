"""L'âge d'un incident : d'où vient l'heure, et quelles entrées comptent."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from tests.unit.test_control_service_stop_exits import Bench
from tests.unit.test_control_service_stop_exits_age import MISSING, unsettled
from tests.unit.test_runtime_xm_entries import Base
from traderia.core.contracts.enums import CommandStatus
from traderia.storage.db.command_journal import CommandState

pytestmark = pytest.mark.unit


class LaterState(Base):
    """Le dernier état s'est écrit une minute après la signature."""

    def states(self, account_ref: str) -> tuple[CommandState, ...]:
        return tuple(replace(state, noted_at=NOW + timedelta(minutes=1)) for state in super().states(account_ref))


@pytest.mark.parametrize("status", [CommandStatus.UNKNOWN, CommandStatus.REJECTED])
def test_the_hour_is_the_one_of_the_signed_command(status: CommandStatus) -> None:
    """Jamais celle du dernier état : l'âge repartirait à chaque changement. Hors de l'égalité de ``EntryRecord``, donc
    aucun autre essai ne la verrait manquer."""
    base = LaterState()
    base.add(status, before=[])
    [record] = base.read()
    assert record.signed_at == NOW


@pytest.mark.parametrize("other", ["autre-position", "deja-reglee"])
def test_an_older_entry_that_explains_nothing_here_is_not_counted(other: str) -> None:
    bench = Bench()
    bench.open()
    (position,) = bench.broker.positions()
    older = unsettled(NOW - timedelta(hours=1))
    if other == "autre-position":
        older = replace(older, numbers=frozenset({position.identifier + 1}))
    else:
        older = replace(older, status=CommandStatus.REJECTED)
    bench.entries = [unsettled(NOW), older]
    with capture_logs() as logs:
        bench.decide()
    (told,) = [log for log in logs if log["event"] == MISSING]
    assert (told["entries_unsettled"], told["oldest_signed_at"]) == (1, NOW.isoformat())
