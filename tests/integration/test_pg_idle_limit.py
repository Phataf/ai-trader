"""Une transaction du connecteur restée inactive est coupée par la base, sur un vrai serveur. CI seulement.

- **La limite** : la base n'en donne aucune d'elle-même ; chaque connexion la demande, et la garde.
- **Programme figé** : la ligne du bail est rendue, rien de ce qu'il avait écrit ne reste, et un successeur prend la
  place. À son réveil, il n'écrit rien que la base ne confirme.
- **Base lente mais saine** : aucune coupure, même quand une instruction dure plus que la limite.
- **Les deux limites ensemble** : des verrous communs gardés sans fin ne retiennent la fermeture d'un autre compte que
  10 secondes au plus.

Les autres essais de coupure emploient une limite d'une seconde : seule la durée change.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import DBAPIError

from tests.integration.pg_command_journal_support import (
    AT,
    CALL,
    EXITS,
    Maker,
    age_heartbeat,
    closed,
    journal,
    lease,
    ordered,
    parameters,
    rows,
    written,
)
from tests.integration.pg_connector_support import (
    Program,
    as_connector,
    quota_like_the_service,
    slowed,
    take_common_locks,
)
from tests.mt5_support import FakeTime
from tests.pg_support import PgTestDatabase
from traderia.core.contracts.enums import CommandStatus, RequestCategory
from traderia.core.ports import BrokerDisconnectedError
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.budget import ConnectorLease, PgSharedBudget, sync_ceilings
from traderia.storage.db.command_journal import CommandJournalError
from traderia.storage.db.connector_limits import EXEC_ROLE, IDLE_LIMIT, ConnectorLimitError, check_idle_limit
from traderia.storage.db.simulation import cap_idle_transactions

pytestmark = pytest.mark.integration

S = CommandStatus
SHORT = "-c idle_in_transaction_session_timeout=1s -c lock_timeout=5s -c statement_timeout=10s"
SLOWER = 1.5
"""Secondes d'une instruction lente : plus que la limite d'inactivité, moins que celle du journal."""


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def account() -> str:
    return f"sim-{uuid.uuid4().hex[:12]}"


@pytest.fixture
def connector(db: PgTestDatabase) -> Iterator[Engine]:
    """Connexions de ``tia_exec`` que la base coupe après une seconde d'inactivité."""
    engine = as_connector(db, SHORT)
    yield engine
    engine.dispose()


def held_on(engine: Engine, account: str) -> ConnectorLease:
    mine = ConnectorLease(engine, f"term-{account}", account, uuid.uuid4())
    mine.acquire()
    return mine


# --- la limite --------------------------------------------------------------------------------------------------------


def test_the_base_gives_no_limit_by_itself(db: PgTestDatabase) -> None:
    """Un programme qui oublie de la demander n'en a aucune : le service refuse alors de démarrer."""
    engine = as_connector(db, "")
    try:
        with pytest.raises(ConnectorLimitError, match="0 s"):
            check_idle_limit(engine)
    finally:
        engine.dispose()


def test_a_connection_that_asked_keeps_its_limit_after_a_rollback(db: PgTestDatabase) -> None:
    engine = cap_idle_transactions(as_connector(db, ""), EXEC_ROLE)
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
            connection.rollback()
            assert connection.execute(text("SHOW idle_in_transaction_session_timeout")).scalar_one() == "5s"
        assert check_idle_limit(engine) == IDLE_LIMIT
    finally:
        engine.dispose()


def test_the_connection_of_the_quota_has_the_limit_too(db: PgTestDatabase) -> None:
    engine = quota_like_the_service(db)
    try:
        assert check_idle_limit(engine) == IDLE_LIMIT
    finally:
        engine.dispose()


def test_a_longer_limit_is_refused(db: PgTestDatabase) -> None:
    engine = as_connector(db, "-c idle_in_transaction_session_timeout=6s")
    try:
        with pytest.raises(ConnectorLimitError, match="6 s"):
            check_idle_limit(engine)
    finally:
        engine.dispose()


# --- un programme figé ------------------------------------------------------------------------------------------------


def test_a_frozen_program_gives_the_lease_row_back_and_leaves_nothing(
    db: PgTestDatabase, account: str, connector: Engine
) -> None:
    frozen, order = held_on(connector, account), ordered(db, account)
    with connector.connect() as connection:
        transaction = connection.begin()
        connection.execute(CALL, parameters(frozen, order))  # tient la ligne du bail, puis ne demande plus rien
        begun = time.monotonic()
        with db.engine.begin() as other:
            other.execute(text("SET LOCAL lock_timeout = '10s'"))
            other.execute(text("SELECT 1 FROM tia.connector_leases WHERE account_ref = :a FOR UPDATE"), {"a": account})
        assert time.monotonic() - begun < 5
        assert rows(db, order) == []
        age_heartbeat(db, account)
        successor = lease(db, account)
        assert successor.token() == frozen.token() + 1
        with pytest.raises(DBAPIError):  # il se réveille : sa transaction n'existe plus
            transaction.commit()
    assert rows(db, order) == []


def test_a_program_that_wakes_up_never_says_more_than_the_base(
    db: PgTestDatabase, account: str, connector: Engine
) -> None:
    """Figé juste avant de valider « j'envoie ». Un essai suivant peut l'écrire ; sans confirmation, rien n'est écrit et
    rien ne part. Le nom que PostgreSQL donne à cette coupure reste à lire en CI."""
    mine, the_exit = held_on(connector, account), closed(db, account)
    the_journal = journal(db, account, held=mine)
    assert the_journal.status(the_exit.command_id) is S.PENDING
    naps: list[float] = []

    def freeze(_connection: Any) -> None:
        if not naps:
            naps.append(3.0)
            time.sleep(3.0)

    event.listen(connector, "commit", freeze)
    try:
        the_journal.move(the_exit.command_id, S.PENDING, S.SENDING, "appel")
        confirmed = True
    except CommandJournalError:
        confirmed = False
    finally:
        event.remove(connector, "commit", freeze)
    assert naps == [3.0]
    assert written(db, the_exit) == ([(1, "SENDING")] if confirmed else [])
    assert not mine.excluded()
    mine.heartbeat()  # la connexion coupée est remplacée, sans redémarrage


def test_common_locks_held_by_a_frozen_program_delay_another_exit_ten_seconds_at_most(db: PgTestDatabase) -> None:
    """Les deux limites ensemble, à leurs vraies durées : 5 secondes pour couper le programme figé, 2 secondes
    d'attente au plus pour chaque passage de l'autre compte."""
    program = Program(db, FakeTime()).with_a_position()
    limit = f"-c idle_in_transaction_session_timeout={IDLE_LIMIT.total_seconds():g}s"
    engine = as_connector(db, limit)
    refused = 0
    try:
        with engine.connect() as frozen:
            frozen.begin()
            take_common_locks(frozen, program, RequestCategory.TRADE)
            begun = time.monotonic()  # plus aucune demande de ce programme
            while not program.sent():
                assert time.monotonic() - begun < 10
                try:
                    program.close()
                except BrokerDisconnectedError:
                    refused += 1
                    assert program.unharmed()
            assert refused >= 1 and 4 <= time.monotonic() - begun < 10
            with pytest.raises(DBAPIError):  # c'est bien la base qui l'a coupé
                frozen.execute(text("SELECT 1"))
    finally:
        engine.dispose()
        program.quota.dispose()


# --- une base lente mais saine ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("make", EXITS)
def test_a_slow_base_is_never_cut(db: PgTestDatabase, account: str, connector: Engine, make: Maker) -> None:
    mine, the_exit = held_on(connector, account), make(db, account)
    the_journal = journal(db, account, held=mine)
    with slowed(db, "tia.command_transitions", SLOWER):
        begun = time.monotonic()
        assert the_journal.status(the_exit.command_id) is S.PENDING
        the_journal.move(the_exit.command_id, S.PENDING, S.SENDING, "appel")
        the_journal.move(the_exit.command_id, S.SENDING, S.FILLED, "exécutée")
        assert time.monotonic() - begun >= 2 * SLOWER
    assert written(db, the_exit) == [(1, "SENDING"), (2, "FILLED")]
    assert mine.proven_at() is not None


def test_two_slow_answers_in_one_transaction_are_not_an_idle_transaction(connector: Engine) -> None:
    with connector.begin() as connection:
        for _ in range(2):
            connection.execute(text("SELECT pg_sleep(:s)"), {"s": SLOWER})
        assert connection.execute(text("SELECT 1")).scalar_one() == 1


def test_the_ordinary_life_of_a_connector_never_meets_the_limit(
    db: PgTestDatabase, account: str, connector: Engine
) -> None:
    """Prise, battement, départ d'une entrée et d'une sortie, issue, quota, libération : aucune transaction n'attend
    autre chose que la base."""
    mine = held_on(connector, account)
    the_journal = journal(db, account, held=mine)
    key = f"terminal:term-{account}:HISTORY"
    sync_ceilings(db.as_role("tia_ops"), {key: (100, 60)}, config_sha256="a" * 64)
    for the_command in (ordered(db, account), closed(db, account)):
        mine.heartbeat()
        assert PgSharedBudget(mine, "vps-1").reserve({key: 0}, AT) == 0.0
        assert the_journal.status(the_command.command_id) is S.PENDING
        the_journal.move(the_command.command_id, S.PENDING, S.SENDING, "appel")
        the_journal.move(the_command.command_id, S.SENDING, S.FILLED, "exécutée")
        assert written(db, the_command) == [(1, "SENDING"), (2, "FILLED")]
    mine.release()
