"""Le quota commun à tous les comptes, demandé sur une connexion à part, sur un vrai serveur. CI seulement.

- **Programme figé** : la base a déjà validé sa réservation. Un autre compte ferme, jusqu'à l'envoi.
- **Verrou tenu quand même**, demande trop lente, connexion prise ou refusée, réponse perdue : rien ne part, le bail
  n'est pas perdu, et la même fermeture part une seule fois au passage suivant.
- **Le plafond tient** entre deux programmes simultanés.
- **Démarrage** : sans cette connexion et ses limites, le service refuse.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest
from sqlalchemy import event, text

from tests.integration.pg_command_journal_support import AT
from tests.integration.pg_connector_support import Program, as_connector, slowed, take_common_locks
from tests.mt5_support import FakeTime
from tests.pg_support import PgTestDatabase
from traderia.core.contracts.enums import RequestCategory
from traderia.core.ports import BrokerDisconnectedError
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.budget import (
    ConnectorLease,
    LeaseError,
    PgSharedBudget,
    SharedBudgetUnavailableError,
    sync_ceilings,
)
from traderia.storage.db.connector_limits import (
    QUOTA_LIMITS,
    ConnectorLimitError,
    check_connections,
    committing_itself,
)
from traderia.storage.db.simulation import SERVICE_LIMITS

pytestmark = pytest.mark.integration

RESERVE = "tia.reserve_broker_budget("
RESERVATIONS = "tia.broker_budget_reservations"
TRADE = RequestCategory.TRADE


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def program(db: PgTestDatabase) -> Iterator[Callable[[], Program]]:
    """Programmes d'un même essai : une horloge, et une connexion du quota par programme, comme en service."""
    clock = FakeTime()
    made: list[Program] = []

    def make() -> Program:
        made.append(Program(db, clock))
        return made[-1]

    yield make
    for one in made:
        one.quota.dispose()


def refused_for(program: Program, at_least: float, below: float) -> bool:
    """Un passage où le quota ne répond pas : rien ne part, dans ce délai."""
    begun = time.monotonic()
    with pytest.raises(BrokerDisconnectedError):
        program.close()
    return at_least <= time.monotonic() - begun < below and program.unharmed()


@contextmanager
def frozen_after_its_quota(program: Program) -> Iterator[None]:
    """La base a répondu à la demande de quota, et le programme se fige avant toute suite."""
    reached, wake = threading.Event(), threading.Event()

    def freeze(_c: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if RESERVE in statement:
            reached.set()
            wake.wait(60)

    waits: list[float] = []
    thread = threading.Thread(target=lambda: waits.append(program.budget.reserve(program.common(TRADE), AT)))
    event.listen(program.quota, "after_cursor_execute", freeze)
    try:
        thread.start()
        assert reached.wait(30)
        yield
        assert thread.is_alive()  # encore figé : rien n'a dépendu de son réveil
    finally:
        wake.set()
        thread.join(30)
        event.remove(program.quota, "after_cursor_execute", freeze)
    assert waits == [0.0]


# --- un programme figé, un autre compte -------------------------------------------------------------------------------


def test_a_program_frozen_in_its_quota_holds_no_exit_of_another_account(program: Callable[[], Program]) -> None:
    frozen, other = program(), program().with_a_position()
    with frozen_after_its_quota(frozen):
        other.close()
        assert other.sent()


def test_a_quota_lock_held_elsewhere_is_waited_two_seconds_and_excludes_nobody(
    db: PgTestDatabase, program: Callable[[], Program]
) -> None:
    """Une transaction ordinaire, ouverte ailleurs, garde les verrous communs. C'est aussi ce que ferait un programme
    figé si le quota passait par la connexion du bail : la fermeture de l'autre compte n'en dépend plus sans fin."""
    other = program().with_a_position()
    with db.as_role("tia_exec").connect() as connection:
        transaction = connection.begin()
        take_common_locks(connection, other, TRADE)
        assert refused_for(other, 1.9, 4.5)
        transaction.rollback()
    other.close()  # la même commande
    assert other.sent()


# --- la demande n'aboutit pas : rien ne part, puis une seule fois -----------------------------------------------------


def test_a_reservation_longer_than_five_seconds_is_cut_by_the_base(
    db: PgTestDatabase, program: Callable[[], Program]
) -> None:
    mine = program().with_a_position()
    before = mine.spent(TRADE)
    with slowed(db, RESERVATIONS, 6):
        assert refused_for(mine, 4.9, 8)
    assert mine.spent(TRADE) == before  # la demande coupée n'a rien pris
    mine.close()
    assert mine.sent()


def test_a_connection_already_taken_is_waited_two_seconds(program: Callable[[], Program]) -> None:
    mine = program().with_a_position()
    with mine.quota.connect() as taken:
        taken.execute(text("SELECT 1"))
        assert refused_for(mine, 1.9, 4.5)
    mine.close()
    assert mine.sent()


def test_a_refused_connection_sends_nothing(db: PgTestDatabase, program: Callable[[], Program]) -> None:
    """La base répond au bail, mais refuse toute connexion neuve au quota."""
    mine = program().with_a_position()
    ports = [1, db.url().port or 5432]  # rien n'écoute sur le premier

    def aim(_dialect: Any, _record: Any, _args: Any, parameters: dict[str, Any]) -> None:
        parameters["port"] = ports[0]

    event.listen(mine.quota, "do_connect", aim)
    mine.quota.dispose()
    assert refused_for(mine, 0, 8)
    ports.pop(0)
    mine.close()
    assert mine.sent()


def test_a_granted_reservation_whose_answer_is_lost_costs_one_unit_and_no_send(
    program: Callable[[], Program],
) -> None:
    mine = program().with_a_position()
    before = mine.spent(TRADE)
    lost: list[str] = []

    def lose(_c: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if RESERVE in statement and not lost:
            lost.append(statement)
            raise psycopg.OperationalError("réponse perdue")

    event.listen(mine.quota, "after_cursor_execute", lose)
    assert refused_for(mine, 0, 2)
    assert (len(lost), mine.spent(TRADE)) == (1, before + 1)
    mine.close()
    assert mine.sent() and mine.spent(TRADE) == before + 2


# --- le plafond commun, et le bail ------------------------------------------------------------------------------------


def test_two_programs_at_once_never_pass_the_common_ceiling(db: PgTestDatabase, program: Callable[[], Program]) -> None:
    programs = [program(), program()]
    key = f"system:{RequestCategory.HISTORY}"
    sync_ceilings(db.as_role("tia_ops"), {key: (10, 60)}, config_sha256="b" * 64)
    waits: list[float] = []

    def ask(one: Program) -> None:
        for _ in range(10):
            waits.append(one.budget.reserve({key: 0}, AT))

    threads = [threading.Thread(target=ask, args=(one,)) for one in programs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert (len(waits), waits.count(0.0)) == (20, 10)
    with db.engine.connect() as connection:
        taken = connection.execute(
            text("SELECT count(*) FROM tia.broker_budget_reservations WHERE budget_key = :k"), {"k": key}
        ).scalar_one()
    assert taken == 10


def test_a_replaced_program_takes_no_quota(db: PgTestDatabase, program: Callable[[], Program]) -> None:
    """Le refus du bail porte le même code qu'une attente trop longue. Ni l'un ni l'autre n'exclut ; le battement
    refusé, si."""
    former = program()
    with db.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE tia.connector_leases SET heartbeat_at = clock_timestamp() - interval '31 seconds' "
                "WHERE account_ref = :a"
            ),
            {"a": former.account},
        )
    ConnectorLease(db.as_role("tia_exec"), former.lease.terminal_ref, former.account, uuid.uuid4()).acquire()
    with pytest.raises(SharedBudgetUnavailableError):
        former.budget.reserve(former.common(RequestCategory.INFO), AT)
    assert not former.lease.excluded()
    with pytest.raises(LeaseError):
        former.lease.heartbeat()
    assert former.lease.excluded()


# --- le démarrage -----------------------------------------------------------------------------------------------------


def lease_on(db: PgTestDatabase, options: str, *, committing: bool = False) -> ConnectorLease:
    engine = as_connector(db, options)
    return ConnectorLease(committing_itself(engine) if committing else engine, "term-x", "sim-x", uuid.uuid4())


def test_the_service_starts_with_its_two_connections(db: PgTestDatabase, program: Callable[[], Program]) -> None:
    check_connections(PgSharedBudget(lease_on(db, SERVICE_LIMITS), "vps-1", engine=program().quota))


@pytest.mark.parametrize(
    ("options", "said"),
    [("", "lock_timeout"), ("-c lock_timeout=3s -c statement_timeout=5s", "3 s"), ("-c lock_timeout=2s", "statement")],
    ids=["aucune-limite", "verrou-trop-long", "duree-sans-borne"],
)
def test_a_quota_without_its_limits_refuses_the_start(db: PgTestDatabase, options: str, said: str) -> None:
    quota = committing_itself(as_connector(db, options))
    with pytest.raises(ConnectorLimitError, match=said):
        check_connections(PgSharedBudget(lease_on(db, SERVICE_LIMITS), "vps-1", engine=quota))


def test_a_quota_the_base_does_not_commit_itself_refuses_the_start(db: PgTestDatabase) -> None:
    quota = as_connector(db, QUOTA_LIMITS)
    with pytest.raises(ConnectorLimitError, match="valide pas"):
        check_connections(PgSharedBudget(lease_on(db, SERVICE_LIMITS), "vps-1", engine=quota))


def test_a_lease_without_a_bound_or_a_transaction_refuses_the_start(
    db: PgTestDatabase, program: Callable[[], Program]
) -> None:
    quota = program().quota
    with pytest.raises(ConnectorLimitError, match="bail : statement_timeout"):
        check_connections(PgSharedBudget(lease_on(db, ""), "vps-1", engine=quota))
    with pytest.raises(ConnectorLimitError, match="sans transaction"):
        check_connections(PgSharedBudget(lease_on(db, SERVICE_LIMITS, committing=True), "vps-1", engine=quota))
