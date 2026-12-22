"""Chaque lecture des sessions passées, seule, sous ``tia_control`` : la requête existe pour le serveur, et le rôle a le
droit de la faire. Sans cela, une seule requête fausse arrête tout le service avant son premier passage, et cache les
suivantes. Le contenu se vérifie sur des sessions entières dans ``test_pg_simulated_service.py``.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tests.integration.test_pg_exit_issuance import close, issue
from tests.integration.test_pg_issuance import AT, approvals, issuer, recorded_intent
from tests.pg_support import PgTestDatabase
from traderia.core.contracts import ManagementCommand, OrderCommand
from traderia.core.ids import uuid7
from traderia.storage.db.simulation_records import SimulationRecords

pytestmark = pytest.mark.integration

UNKNOWN = "sim-s98"


def records(db: PgTestDatabase) -> SimulationRecords:
    return SimulationRecords(db.as_role("tia_control"))


@pytest.mark.parametrize(
    ("read", "nothing"),
    [
        pytest.param(lambda r: r.last_state(UNKNOWN), None, id="last_state"),
        pytest.param(lambda r: r.register_states(UNKNOWN, UNKNOWN), (), id="register_states"),
        pytest.param(lambda r: r.transactions(UNKNOWN), (), id="transactions"),
        pytest.param(lambda r: r.last_snapshot(UNKNOWN), None, id="last_snapshot"),
        pytest.param(lambda r: r.accounts_with_commands() & {UNKNOWN}, frozenset(), id="accounts_with_commands"),
        pytest.param(lambda r: r.names_of_number(98, UNKNOWN), frozenset(), id="names_of_number"),
        pytest.param(lambda r: r.command(uuid7()), None, id="command"),
    ],
)
def test_each_reading_runs_and_finds_nothing_for_an_unknown_account(
    pg_db: PgTestDatabase, read: Callable[[SimulationRecords], object], nothing: object
) -> None:
    assert read(records(pg_db)) == nothing


def ordered(db: PgTestDatabase) -> OrderCommand:
    wanted = recorded_intent(db)
    risk, compliance = approvals(wanted)
    return issuer(db).issue(intent=wanted, risk=risk, compliance=compliance, now=AT)


def closed(db: PgTestDatabase) -> ManagementCommand:
    return issue(db, close(501))


@pytest.mark.parametrize("signed", [ordered, closed])
def test_an_account_with_one_command_of_either_kind_is_named_once(
    pg_db: PgTestDatabase, signed: Callable[[PgTestDatabase], OrderCommand | ManagementCommand]
) -> None:
    with pg_db.child() as db:
        assert records(db).accounts_with_commands() == frozenset()
        command = signed(db)
        assert records(db).accounts_with_commands() == {command.account_ref}
        assert records(db).command(command.command_id) == command
