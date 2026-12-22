"""Le service simulé entier sur PostgreSQL, sous ses vrais rôles : ``tia_control``, ``tia_exec`` et ``tia_strategy``.

Même composition et mêmes ports qu'en service (``pg_stores``). Deux faits de la garde de DEV-SIM sont remplacés, et eux
seuls : le nom de la base jetable, et le rôle de session, car le banc se connecte en administrateur puis fait
``SET ROLE``. Le type, la révision et le rôle courant sont lus dans la base. Horloge et marché sont tenus à la main.
Prouvé en CI seulement.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from decimal import Decimal
from itertools import pairwise
from pathlib import Path

import pytest
from sqlalchemy import Engine, text

from tests.pg_support import PgTestDatabase
from tests.simulated_service_support import ROOT, Desk
from tests.simulation_support import SESSION
from traderia.config.accounts import SimulatedAccountConfig
from traderia.config.strategy_sim import load_strategy_sim_config
from traderia.control.registry import mandate_registry
from traderia.control.risk import rules
from traderia.control.simulation import SimulationScope, SimulationScopeError
from traderia.control_service.simulated_run import Phase
from traderia.control_service.simulated_session import EndKind
from traderia.control_service.simulated_start import SessionBusyError, SessionNotNamedError, StartRefusedError
from traderia.core.contracts import RiskLimits, TradeIntent
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ids import uuid7
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.fake_broker import Timeout
from traderia.runtime.simulated_scope import open_simulation
from traderia.runtime.simulated_service import RunningSession
from traderia.runtime.simulated_stores import CONTROL_ROLE, EXECUTION_ROLE, SimulatedStores, pg_stores
from traderia.storage.audit import AuditLog
from traderia.storage.db.backup import verify_database
from traderia.storage.db.budget import ConnectorLease, LeaseError
from traderia.storage.db.command_journal import PgCommandStates
from traderia.storage.db.intents import PgIntentPublisher
from traderia.storage.db.simulation import DEV_SIM, DatabaseFacts, read_database_facts
from traderia.storage.db.streams import PgChainedStream

pytestmark = pytest.mark.integration

SECOND = "sim-s02"
BOUNDS = {"lock_timeout": "10s", "statement_timeout": "60s", "idle_in_transaction_session_timeout": "60s"}
DATABASE = load_strategy_sim_config(ROOT / "config/ops/strategy-sim.yaml").database


class PgDesk(Desk):
    def __init__(self, folder: Path, db: PgTestDatabase) -> None:
        super().__init__(folder)
        self.db = db
        control = db.as_role(CONTROL_ROLE)
        self.audit = AuditLog(PgChainedStream(control, "audit_events", "services.audit"), self.clock, actor="control")
        self.registry = mandate_registry(
            PgChainedStream(control, "document_registry", "control.mandates"), environment=EnvironmentKind.SIMULATION
        )

    def stores(self) -> SimulatedStores:
        control, execution = self.db.as_role(CONTROL_ROLE), self.db.as_role(EXECUTION_ROLE)

        def read(engine: Engine) -> DatabaseFacts:
            facts = read_database_facts(engine)
            assert facts.database == self.db.name
            return replace(facts, database=DEV_SIM.database, session_role=CONTROL_ROLE)

        def scope(broker: object, account: SimulatedAccountConfig) -> SimulationScope:
            return open_simulation(control, DATABASE, CONTROL_ROLE, broker=broker, account=account, read=read)

        return replace(pg_stores(control, execution, DATABASE, self.clock), open_scope=scope)

    def store_intent(self, intent: TradeIntent) -> None:
        PgIntentPublisher(self.db.as_role("tia_strategy"), self.clock).publish(intent)

    def statuses(self, account_ref: str) -> list[tuple[str, CommandStatus]]:
        states = PgCommandStates(self.db.as_role(CONTROL_ROLE)).commands(account_ref)
        return [(state.kind, state.status) for state in sorted(states, key=lambda state: state.created_at)]

    def count(self, table: str) -> int:
        with self.db.engine.connect() as connection:
            return int(connection.execute(text(f"SELECT count(*) FROM tia.{table}")).scalar_one())  # noqa: S608


@pytest.fixture
def desk(pg_db: PgTestDatabase, tmp_path: Path) -> Iterator[PgDesk]:
    with pg_db.child(EnvironmentKind.SIMULATION) as db:
        with db.engine.begin() as connection:  # droit posé sur DEV-SIM par son administrateur, jamais par une migration
            connection.execute(text("GRANT SELECT ON public.alembic_version TO tia_control"))
            for name, limit in BOUNDS.items():  # une attente sans fin devient un échec, qui nomme la requête
                connection.execute(text(f"ALTER DATABASE \"{db.name}\" SET {name} = '{limit}'"))
        yield PgDesk(tmp_path, db)


def opened(desk: PgDesk) -> RunningSession:
    desk.sign(SESSION)
    running = desk.service().start(SESSION)
    desk.run(running, 2)
    desk.publish(SESSION)
    desk.run(running, 2)
    assert desk.statuses(SESSION) == [("order", CommandStatus.FILLED)]
    return running


def test_a_session_runs_to_its_end_and_the_next_one_starts(desk: PgDesk) -> None:
    desk.sign(SECOND)  # d'avance
    running = opened(desk)
    with pytest.raises(SessionBusyError):
        desk.service().start(SECOND)
    with pytest.raises(SessionNotNamedError, match="ce n'est pas la session en cours"):
        desk.service().request_stop(SECOND)

    desk.service().request_stop(SESSION)
    states = desk.run(running, 6)
    end = states[-1].end
    assert end is not None and end.kind is EndKind.ORDINARY
    assert desk.statuses(SESSION) == [("order", CommandStatus.FILLED), ("management", CommandStatus.FILLED)]
    running.close()
    assert [item.end for item in desk.sessions()] == [end]
    assert desk.count("deals") == 2
    assert verify_database(desk.db.engine).problems == ()
    records, account = desk.stores().records, desk.settings.account(SESSION)
    assert records.accounts_with_commands() == {SESSION}
    assert records.names_of_number(account.login, account.server) == {SESSION}
    assert records.names_of_number(desk.settings.account(SECOND).login, account.server) == frozenset()

    desk.clock.advance(60)
    following = desk.service().start(SECOND)
    desk.run(following, 2)
    assert [item.account_ref for item in desk.sessions()] == [SESSION, SECOND]
    following.close()


def test_a_closed_market_ends_not_constated_and_the_next_start_is_refused(desk: PgDesk) -> None:
    desk.sign(SECOND)
    running = opened(desk)
    desk.market.is_closed = True
    desk.service().request_stop(SESSION)
    states = desk.run(running, desk.wait_passes + 2)
    end = states[-1].end
    assert end is not None and end.kind is EndKind.NOT_CONSTATED
    assert (end.open_positions, end.unsettled_commands) == (1, 0)
    running.close()
    desk.market.is_closed = False
    with pytest.raises(StartRefusedError, match="nouvelle décision nécessaire"):
        desk.service().start(SECOND)


def test_an_unknown_outcome_is_reconciled_under_the_execution_role(desk: PgDesk) -> None:
    desk.sign(SESSION)
    running = desk.service().start(SESSION)
    desk.run(running, 2)
    running.account.broker.script_send(Timeout(executed=True))
    desk.publish(SESSION)
    desk.run(running, 1)
    assert desk.statuses(SESSION) == [("order", CommandStatus.UNKNOWN)]
    desk.run(running, 4)
    assert desk.statuses(SESSION) == [("order", CommandStatus.FILLED)]
    assert running.account.broker.send_count == 1
    running.close()


def test_a_lease_held_elsewhere_refuses_the_start_and_gives_the_lock_back(desk: PgDesk) -> None:
    desk.sign(SESSION)
    other = ConnectorLease(
        desk.db.as_role(EXECUTION_ROLE), terminal_ref=SESSION, account_ref=SESSION, process_id=uuid7()
    )
    other.acquire()
    with pytest.raises(LeaseError):
        desk.service().start(SESSION)
    assert desk.sessions() == ()
    other.release()
    running = desk.service().start(SESSION)  # le verrou était rendu, et le mandat n'a pas servi
    assert desk.run(running, 1)[0].phase is Phase.RUNNING
    running.close()


def test_a_missing_right_refuses_the_start(desk: PgDesk) -> None:
    """La révision ne se lit plus : la portée ne s'ouvre pas, et rien n'est gardé."""
    with desk.db.engine.begin() as connection:
        connection.execute(text("REVOKE SELECT ON public.alembic_version FROM tia_control"))
    desk.sign(SESSION)
    with pytest.raises(SimulationScopeError, match="cible autre que DEV-SIM"):
        desk.service().start(SESSION)
    assert desk.sessions() == ()
    with desk.db.engine.begin() as connection:
        connection.execute(text("GRANT SELECT ON public.alembic_version TO tia_control"))
    desk.service().start(SESSION).close()  # le verrou et le bail étaient rendus : seul le droit manquait


def test_a_limit_lifted_before_the_end_is_read_back_from_the_base(desk: PgDesk) -> None:
    """États du registre et transactions relus sous ``tia_control``, dans l'ordre et sans perte."""
    limits = RiskLimits(risk_per_trade=Decimal("0.02"), pause_after_consecutive_losses=1, pause_minutes=1)
    desk.sign(SESSION, limits=limits)
    running = desk.service().start(SESSION)
    desk.run(running, 2)
    desk.publish(SESSION)
    desk.run(running, 2)
    before = desk.market.bid
    desk.market.bid = before - Decimal("0.00150")
    desk.run(running, 1)
    desk.market.bid = before
    desk.run(running, 1)
    assert running.account.broker.positions() == ()
    desk.clock.advance(58)
    desk.run(running, 1)

    records = desk.stores().records
    states = records.register_states(SESSION, SESSION)
    assert len(states) == desk.count("ledger_states") > 2
    assert all(first.as_of < second.as_of for first, second in pairwise(states))
    assert states[-1] == records.last_state(SESSION)
    entered, left = records.transactions(SESSION)
    assert entered.position_ticket == left.position_ticket and entered.executed_at < left.executed_at
    assert records.register_states(SESSION, SECOND) == records.register_states(SECOND, SECOND) == ()
    assert records.transactions(SECOND) == ()

    desk.service().request_stop(SESSION)
    end = desk.run(running, 6)[-1].end
    assert end is not None
    assert (end.kind, end.limits, end.limits_touched) == (EndKind.ORDINARY, (), (rules.RULE_LOSS_PAUSE,))
    running.close()
    assert [item.end for item in desk.sessions()] == [end]


def test_the_touched_limits_of_a_cut_session_are_unknown(desk: PgDesk) -> None:
    desk.sign(SESSION, limits=RiskLimits(risk_per_trade=Decimal("0.02"), max_trades_per_day=1))
    running = desk.service().start(SESSION)
    desk.run(running, 2)
    desk.publish(SESSION)
    desk.run(running, 2)
    running.close()  # aucune fin écrite
    assert desk.service().constate(SESSION) == (SESSION,)
    (cut,) = desk.sessions()
    assert cut.end is not None
    assert (cut.end.kind, cut.end.limits_touched) == (EndKind.NOT_CONSTATED, None)
