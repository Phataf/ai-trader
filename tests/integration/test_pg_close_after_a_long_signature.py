"""Une fermeture dont la signature dure, sur un vrai serveur (ADR 0058, § 8). CI seulement.

Trente secondes après le dernier battement, la base refuse la lecture du compte, puis le départ de la commande. Le bail
battu de nouveau, la même fermeture part, une seule fois. Pris par un autre entre-temps, il arrête tout.

Vrais : la base, le bail, le quota commun, le journal des commandes, et le connecteur jusqu'au faux courtier. Le silence
du bail s'écrit en base et sur l'horloge de l'essai : personne n'attend trente secondes.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest

from tests.fake_broker_support import close as closing_request
from tests.integration.pg_command_journal_support import STALE, age_heartbeat, journal, refused_send
from tests.integration.pg_connector_support import Program
from tests.mt5_support import FakeTime
from tests.pg_support import PgTestDatabase
from traderia.control_service.xm_loop import Halt, ServiceHaltError
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import BrokerOrderType
from traderia.core.provenance import EnvironmentKind
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_lease import LeaseInHand
from traderia.storage.db.budget import ConnectorLease, SharedBudgetUnavailableError
from traderia.storage.db.command_journal import MoveRefusal

pytestmark = pytest.mark.integration

S = CommandStatus
READ = 15  # âge du bail quand la position se lit ; la signature dure jusqu'à ``STALE``


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def program(db: PgTestDatabase) -> Iterator[Program]:
    made = Program(db, FakeTime()).with_a_position()
    yield made
    made.quota.dispose()


@pytest.fixture
def held(program: Program) -> LeaseInHand:
    """Le bail tel que la boucle le tient, battu au début du passage."""
    failures = XmFailures(account_ref=program.account, lease_taken=program.lease.excluded)
    lease = LeaseInHand(
        program.lease, account_ref=program.account, failures=failures, monotonic=program.clock.monotonic
    )
    lease.heartbeat()
    return lease


def test_a_close_whose_signature_lasted_leaves_once_the_lease_is_beaten_again(
    db: PgTestDatabase, program: Program, held: LeaseInHand
) -> None:
    age_heartbeat(db, program.account, READ)
    program.clock.sleep(READ)
    [position] = program.adapter.positions()
    age_heartbeat(db, program.account)  # la commande se signe pendant ce temps
    program.clock.sleep(STALE - READ)

    with pytest.raises(SharedBudgetUnavailableError):
        program.adapter.account_info()
    the_journal = journal(db, program.account, held=program.lease)
    assert the_journal.status(program.exit.command_id) is S.PENDING
    assert refused_send(the_journal, program.exit) is MoveRefusal.LEASE_STALE
    assert not program.sent()

    assert held.ready() and not program.lease.excluded()
    program.adapter.account_info()
    order = closing_request(program.ticket, BrokerOrderType.SELL, "0.05")
    call = program.adapter.prepare_send(order, closing=position)
    the_journal.move(program.exit.command_id, S.PENDING, S.SENDING, "appel")
    call()
    assert program.sent()


def test_a_lease_taken_during_the_signature_lets_nothing_leave(
    db: PgTestDatabase, program: Program, held: LeaseInHand
) -> None:
    age_heartbeat(db, program.account)
    program.clock.sleep(STALE)
    ConnectorLease(db.as_role("tia_exec"), program.lease.terminal_ref, program.account, uuid.uuid4()).acquire()
    with pytest.raises(ServiceHaltError) as halted:
        held.ready()
    assert halted.value.reason is Halt.LEASE_TAKEN
    assert program.lease.excluded() and not program.sent()
