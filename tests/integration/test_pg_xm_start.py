"""Le démarrage du service XM sur une vraie base : version, limites de durée, bail, et ce que la base sait d'une
position peut-être ouverte (ADR 0058, § 7). Prouvé en CI seulement.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import Engine, create_engine, text

from tests.factories import NOW, account
from tests.integration.pg_command_journal_support import journal, ordered
from tests.integration.test_pg_service_limits import limited
from tests.pg_support import PgTestDatabase
from tests.simulation_support import SESSION
from traderia.control.exit_book import ExitOpened
from traderia.control.exit_store_pg import PgExitDutyStore
from traderia.core.contracts.account import PositionState
from traderia.core.contracts.enums import CommandStatus, ManagementReason, Side
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.runtime.xm_bases import ControlBase, ExecutionBase
from traderia.runtime.xm_scope import CONTROL_ROLE, EXECUTION_ROLE
from traderia.runtime.xm_stores import LimitedEngine
from traderia.storage.db.budget import LeaseError
from traderia.storage.db.records import ContractStore
from traderia.storage.db.simulation import (
    LONGEST_IDLE,
    SimulationDatabaseRefusedError,
    cap_idle_transactions,
    read_waits,
    require_service_limits,
    reread_limits,
)

pytestmark = pytest.mark.integration

S = CommandStatus
IDLE = "idle_in_transaction_session_timeout"


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    """Aucune limite des transactions inactives n'y est posée : le service demande la sienne."""
    with pg_db.child(EnvironmentKind.SIMULATION) as made:
        yield made


def idle(db: PgTestDatabase, value: str) -> None:
    """Posée sur la base ; vaut pour les connexions ouvertes ensuite."""
    with db.engine.begin() as connection:
        connection.execute(text(f'ALTER DATABASE "{db.name}" SET {IDLE} = {value}'))


def capped(db: PgTestDatabase, role: str) -> Engine:
    """Comme ``service_connection``, sous un rôle pris par l'administrateur."""
    return cap_idle_transactions(limited(db, role), role)


@pytest.fixture
def control(db: PgTestDatabase) -> Iterator[ControlBase]:
    engine = capped(db, CONTROL_ROLE)
    yield ControlBase(engine=LimitedEngine(engine), stop_accounts=(SESSION,))
    engine.dispose()


@pytest.fixture
def execution(db: PgTestDatabase) -> Iterator[ExecutionBase]:
    engine = capped(db, EXECUTION_ROLE)
    yield ExecutionBase(engine=LimitedEngine(engine))
    engine.dispose()


def grant_the_version(db: PgTestDatabase) -> None:
    """Droit posé par l'administrateur, jamais par une migration."""
    with db.engine.begin() as connection:
        connection.execute(text(f"GRANT SELECT ON public.alembic_version TO {CONTROL_ROLE}"))


# --- la base elle-même ------------------------------------------------------------------------------------------------


def test_the_two_connections_of_the_service_are_accepted(
    db: PgTestDatabase, control: ControlBase, execution: ExecutionBase
) -> None:
    grant_the_version(db)
    control.require()
    execution.require()


def test_a_version_that_cannot_be_read_refuses(control: ControlBase) -> None:
    with pytest.raises(SimulationDatabaseRefusedError, match="lecture impossible"):
        control.require()


def test_an_older_version_refuses(db: PgTestDatabase, control: ControlBase) -> None:
    grant_the_version(db)
    with db.engine.begin() as connection:
        connection.execute(text("UPDATE public.alembic_version SET version_num = '0001'"))
    with pytest.raises(SimulationDatabaseRefusedError, match="révision"):
        control.require()


@pytest.mark.parametrize("role", LONGEST_IDLE)
@pytest.mark.parametrize("in_place", ["0", "'1h'"], ids=["aucune", "plus-longue"])
def test_a_missing_or_longer_idle_limit_is_brought_back_to_that_of_the_role(
    db: PgTestDatabase, role: str, in_place: str
) -> None:
    idle(db, in_place)
    engine = capped(db, role)
    try:
        assert read_waits(engine) == reread_limits(role)
        engine.dispose()  # une connexion neuve, plus tard, la reçoit aussi
        assert read_waits(engine) == reread_limits(role)
    finally:
        engine.dispose()


@pytest.mark.parametrize("role", LONGEST_IDLE)
def test_the_idle_limit_survives_a_transaction_taken_back(db: PgTestDatabase, role: str) -> None:
    """Demandée sans être validée, elle tomberait avec la première transaction annulée de cette connexion."""
    engine = capped(db, role)
    shown = text("SELECT setting FROM pg_settings WHERE name = :name")
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
            connection.rollback()
            left = int(connection.execute(shown, {"name": IDLE}).scalar_one())
    finally:
        engine.dispose()
    assert timedelta(milliseconds=left) == LONGEST_IDLE[role]


@pytest.mark.parametrize("role", LONGEST_IDLE)
def test_an_idle_limit_already_in_place_is_never_made_longer(db: PgTestDatabase, role: str) -> None:
    idle(db, "'3s'")
    engine = capped(db, role)
    try:
        assert read_waits(engine)[IDLE] == timedelta(seconds=3)
    finally:
        engine.dispose()


@pytest.mark.parametrize("role", LONGEST_IDLE)
def test_a_connection_that_does_not_ask_for_its_idle_limit_refuses(db: PgTestDatabase, role: str) -> None:
    """La base ne fermerait jamais la transaction d'un programme figé : ses verrous retiendraient un autre service."""
    engine = limited(db, role)
    try:
        with pytest.raises(SimulationDatabaseRefusedError) as error:
            require_service_limits(engine, longest=reread_limits(role))
    finally:
        engine.dispose()
    [reason] = error.value.refusals
    assert IDLE in reason


def test_a_forgotten_idle_limit_does_not_hide_an_open_position(db: PgTestDatabase) -> None:
    grant_the_version(db)
    entered(db, S.SENDING, S.FILLED)
    engine = limited(db, CONTROL_ROLE)
    control = ControlBase(engine=LimitedEngine(engine), stop_accounts=(SESSION,))
    try:
        with pytest.raises(SimulationDatabaseRefusedError, match=IDLE):
            control.require()
        assert control.knows_open(SESSION)
    finally:
        engine.dispose()


def test_an_ordinary_connection_has_no_limit_and_refuses(db: PgTestDatabase) -> None:
    longest = reread_limits(EXECUTION_ROLE)
    with pytest.raises(SimulationDatabaseRefusedError) as error:
        require_service_limits(db.as_role(EXECUTION_ROLE), longest=longest)
    assert len(error.value.refusals) == len(longest)


@pytest.fixture
def slow(db: PgTestDatabase) -> Iterator[Engine]:
    options = "-c lock_timeout=5s -c statement_timeout=11s"
    engine = create_engine(db.url().update_query_dict({"options": options}), hide_parameters=True)
    yield cap_idle_transactions(engine, CONTROL_ROLE)
    engine.dispose()


def test_a_limit_one_second_too_long_refuses(slow: Engine) -> None:
    with pytest.raises(SimulationDatabaseRefusedError, match="statement_timeout"):
        require_service_limits(slow, longest=reread_limits(CONTROL_ROLE))


# --- le bail ----------------------------------------------------------------------------------------------------------


def test_a_lease_given_back_is_free_at_once(execution: ExecutionBase) -> None:
    clock = FixedClock(NOW)
    first, second = (execution.side(account_ref=SESSION, clock=clock) for _ in range(2))
    first.side.lease.acquire()
    with pytest.raises(LeaseError):
        second.side.lease.acquire()
    first.release()
    second.side.lease.acquire()


# --- ce que la base sait d'une position -------------------------------------------------------------------------------


def photographed(db: PgTestDatabase, at: datetime, *positions: PositionState) -> None:
    seen = account(account_ref=SESSION, captured_at=at, server_time=at, positions=positions)
    execution_store(db).put(seen)


def execution_store(db: PgTestDatabase) -> ContractStore:
    return ContractStore(db.as_role(EXECUTION_ROLE))


def position() -> PositionState:
    return PositionState(
        position_ticket=7,
        symbol="XAUUSD",
        side=Side.BUY,
        volume_lots=Decimal("0.01"),
        open_price=Decimal(2000),
        opened_at=NOW,
        magic=101,
        profit=Decimal(0),
        swap=Decimal(0),
    )


def entered(db: PgTestDatabase, *states: CommandStatus) -> None:
    order = ordered(db, SESSION)
    journal(db, SESSION).through(order, *states)


def owes(db: PgTestDatabase) -> None:
    PgExitDutyStore(db.as_role(CONTROL_ROLE)).append(
        ExitOpened(account_ref=SESSION, position_ticket=7, reason=ManagementReason.RISK_ENGINE, at=NOW)
    )


@pytest.mark.parametrize(
    "prepared",
    [
        lambda db: photographed(db, NOW, position()),
        owes,
        lambda db: entered(db, S.SENDING),
        lambda db: entered(db, S.SENDING, S.FILLED),  # exécutée, jamais photographiée
    ],
    ids=["photographie", "fermeture-due", "en-route", "executee"],
)
def test_the_base_remembers_what_may_still_be_open(
    db: PgTestDatabase, control: ControlBase, prepared: Callable[[PgTestDatabase], None]
) -> None:
    assert not control.knows_open(SESSION)
    prepared(db)
    assert control.knows_open(SESSION)


def test_an_execution_followed_by_an_empty_photograph_is_over(db: PgTestDatabase, control: ControlBase) -> None:
    entered(db, S.SENDING, S.FILLED)
    photographed(db, NOW + timedelta(minutes=1))
    assert not control.knows_open(SESSION)
