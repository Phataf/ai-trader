"""Limites d'attente du service simulé, sur un vrai serveur : un verrou au plus cinq secondes, une instruction au plus
dix. Une autre session tient un verrou ; le service cesse d'attendre, ne croit rien de ce qu'il n'a pas pu écrire, et
reprend dès que le verrou est rendu.

Le banc est celui de ``test_pg_simulated_service.py``. Ses deux moteurs de service reçoivent ici les options de
connexion du point d'entrée ; l'administrateur, qui tient les verrous, ne les a pas. Prouvé en CI seulement.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, Engine, create_engine, event, text

from tests.integration.test_pg_simulated_service import PgDesk
from tests.pg_support import PgTestDatabase
from tests.simulation_support import SESSION
from traderia.control_service.simulated_run import Phase
from traderia.core.contracts import HoldingRules
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import BrokerRequest, BrokerTradeResult
from traderia.core.provenance import EnvironmentKind
from traderia.runtime.simulated_service import RunningSession
from traderia.runtime.simulated_stores import CONTROL_ROLE, EXECUTION_ROLE
from traderia.storage.db.command_journal import PgCommandStates
from traderia.storage.db.simulation import SERVICE_LIMITS
from traderia.storage.db.streams import advisory_key

pytestmark = pytest.mark.integration

SHOWN = text("SELECT current_setting('lock_timeout'), current_setting('statement_timeout')")
PENDING, SENDING, FILLED, EXPIRED = (
    CommandStatus.PENDING,
    CommandStatus.SENDING,
    CommandStatus.FILLED,
    CommandStatus.EXPIRED,
)
EXPIRY = 30
"""Passages au bout desquels une commande jamais partie est expirée, et son expiration écrite."""


def limited(db: PgTestDatabase, role: str) -> Engine:
    """Comme ``PgTestDatabase.as_role``, avec les options de connexion du service."""
    url = db.url().update_query_dict({"options": SERVICE_LIMITS})
    engine = create_engine(url, hide_parameters=True, pool_pre_ping=True)

    @event.listens_for(engine, "connect")
    def _set_role(dbapi_connection: Any, _record: Any) -> None:
        with dbapi_connection.cursor() as cursor:
            cursor.execute(f"SET ROLE {role}")
        dbapi_connection.commit()

    return engine


@pytest.fixture
def desk(pg_db: PgTestDatabase, tmp_path: Path) -> Iterator[PgDesk]:
    with pg_db.child(EnvironmentKind.SIMULATION) as db:
        with db.engine.begin() as connection:  # droit posé sur DEV-SIM par son administrateur, jamais par une migration
            connection.execute(text("GRANT SELECT ON public.alembic_version TO tia_control"))
            connection.execute(text(f"ALTER DATABASE \"{db.name}\" SET idle_in_transaction_session_timeout = '60s'"))
        for role in (CONTROL_ROLE, EXECUTION_ROLE):
            db._roles[role] = limited(db, role)
        yield PgDesk(tmp_path, db)


@contextmanager
def held(desk: PgDesk, lock: str, **parameters: object) -> Iterator[None]:
    """Une autre session tient ce verrou."""
    with desk.db.engine.begin() as other:
        other.execute(text(lock), parameters)
        yield


def started(desk: PgDesk, **over: Any) -> RunningSession:
    desk.sign(SESSION, **over)
    running = desk.service().start(SESSION)
    desk.run(running, 2)
    return running


def statuses(desk: PgDesk) -> list[CommandStatus]:
    return [status for _, status in desk.statuses(SESSION)]


def beats(desk: PgDesk) -> set[str]:
    with desk.db.engine.connect() as connection:
        return set(connection.execute(text("SELECT status FROM tia.service_states")).scalars())


@pytest.mark.parametrize("role", [CONTROL_ROLE, EXECUTION_ROLE])
def test_the_server_applies_both_limits_and_a_shorter_one_wins_only_for_its_transaction(
    desk: PgDesk, role: str
) -> None:
    engine = desk.db.as_role(role)
    seen: list[tuple[str, str] | None] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _look(connection: Connection, _cursor: Any, statement: str, *_: Any) -> None:
        if "SET LOCAL" not in statement and "current_setting" not in statement:
            with closing(connection.connection.cursor()) as look:
                look.execute(SHOWN.text)
                seen.append(look.fetchone())

    with engine.begin() as connection:
        assert tuple(connection.execute(SHOWN).one()) == ("5s", "10s")
    PgCommandStates(engine).commands(SESSION)
    assert seen == [("2s", "5s")]
    with engine.begin() as connection:
        assert tuple(connection.execute(SHOWN).one()) == ("5s", "10s")


def test_a_held_audit_lock_stops_an_opening_and_never_an_exit(desk: PgDesk) -> None:
    audit = "SELECT pg_advisory_xact_lock(:key)"
    key = advisory_key("audit_events", "services.audit")
    running = started(desk, holding=HoldingRules(max_holding_days=0))  # toute position est à fermer au passage suivant
    broker = running.account.broker
    desk.publish(SESSION)
    with held(desk, audit, key=key):
        desk.run(running, 1)
    assert statuses(desk) == [PENDING] and broker.send_count == 0  # signée, non auditée : elle ne part pas
    desk.run(running, EXPIRY)
    assert statuses(desk) == [EXPIRED] and broker.send_count == 0  # ni plus tard

    desk.publish(SESSION)
    desk.run(running, 1)
    assert statuses(desk) == [EXPIRED, FILLED] and len(broker.positions()) == 1
    with held(desk, audit, key=key):
        desk.run(running, 1)
    assert statuses(desk) == [EXPIRED, FILLED, FILLED] and broker.positions() == ()
    assert desk.run(running, 2)[-1].phase is Phase.RUNNING
    running.close()


def test_a_limit_reached_while_issuing_leaves_no_command_then_one_and_only_one_goes(desk: PgDesk) -> None:
    running = started(desk)
    desk.publish(SESSION)
    with held(desk, "LOCK TABLE tia.order_commands IN SHARE MODE"):
        desk.run(running, 1)
        assert statuses(desk) == [] and running.account.broker.send_count == 0
        assert beats(desk) == {"degraded"}
    desk.run(running, 10)
    assert statuses(desk) == [FILLED] and running.account.broker.send_count == 1
    assert beats(desk) == {"running"}
    running.close()


def test_a_limit_reached_while_signing_a_close_keeps_it_due_then_one_and_only_one_goes(desk: PgDesk) -> None:
    running = started(desk, holding=HoldingRules(max_holding_days=0))
    broker = running.account.broker
    desk.publish(SESSION)
    desk.run(running, 1)
    assert statuses(desk) == [FILLED] and broker.send_count == 1
    with held(desk, "LOCK TABLE tia.management_commands IN SHARE MODE"):
        (state,) = desk.run(running, 1)
        assert state.phase is Phase.RUNNING and beats(desk) == {"degraded"}
        assert statuses(desk) == [FILLED] and broker.send_count == 1 and len(broker.positions()) == 1
    desk.run(running, 12)
    assert statuses(desk) == [FILLED, FILLED] and broker.send_count == 2 and broker.positions() == ()
    assert beats(desk) == {"running"}
    running.close()


def test_after_a_late_beat_and_an_unwritten_move_the_gateway_opens_at_the_next_pass(desk: PgDesk) -> None:
    running = started(desk)
    desk.publish(SESSION)
    with held(desk, "LOCK TABLE tia.connector_leases IN ACCESS EXCLUSIVE MODE"):
        desk.run(running, 1)
        assert not running.account.steps.entries_open()
        assert statuses(desk) == [PENDING] and running.account.broker.send_count == 0
    desk.run(running, 1)
    assert running.account.steps.entries_open()
    desk.run(running, EXPIRY)
    assert statuses(desk) == [EXPIRED] and running.account.broker.send_count == 0  # jamais renvoyée
    desk.publish(SESSION)
    desk.run(running, 1)
    assert statuses(desk) == [EXPIRED, FILLED] and running.account.broker.send_count == 1
    running.close()


def test_an_outcome_that_cannot_be_written_is_never_a_known_one(desk: PgDesk, monkeypatch: pytest.MonkeyPatch) -> None:
    running = started(desk)
    broker = running.account.broker
    send = broker.send
    desk.publish(SESSION)
    with ExitStack() as locks, monkeypatch.context() as patched:

        def then_locked(request: BrokerRequest) -> BrokerTradeResult:
            result = send(request)
            locks.enter_context(held(desk, "LOCK TABLE tia.command_transitions IN SHARE MODE"))
            return result

        patched.setattr(broker, "send", then_locked)
        desk.run(running, 1)
        assert statuses(desk) == [SENDING] and broker.send_count == 1
        assert not running.account.steps.entries_open()
    desk.run(running, 4)
    assert statuses(desk) == [FILLED] and broker.send_count == 1  # relue chez le courtier, jamais renvoyée
    assert running.account.steps.entries_open()
    running.close()
