"""Un connecteur sur une base jetable : ses connexions de ``tia_exec``, sa part du quota commun, une fermeture signée.

Le courtier est le faux courtier. Un compte neuf par programme : la base est commune au module.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

from sqlalchemy import Engine, create_engine, event, text

from tests.fake_broker_support import FX, LOGIN, MAGIC, PASSWORD, SERVER, make_broker, quote
from tests.fake_broker_support import close as closing_request
from tests.integration.pg_command_journal_support import AT, closed, journal, written
from tests.mt5_simulator import SimulatedMt5
from tests.mt5_support import FakeTime, demo_config, policy
from tests.pg_support import PgTestDatabase
from traderia.core.contracts.enums import CommandStatus, RequestCategory, Side
from traderia.core.ports import BrokerOrderType
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.rate_limit import BudgetScope, RateLimiter
from traderia.storage.db.budget import ConnectorLease, PgSharedBudget, ceiling_rows, sync_ceilings
from traderia.storage.db.connector_limits import EXEC_ROLE, QUOTA_LIMITS, QUOTA_POOL, committing_itself
from traderia.storage.db.simulation import cap_idle_transactions

S = CommandStatus
VPS = "vps-1"


def as_connector(db: PgTestDatabase, options: str, **pool: Any) -> Engine:
    """Comme ``db.as_role("tia_exec")`` : connecté en administrateur, puis ``SET ROLE``. ``options`` part à la
    connexion, comme en service."""
    engine = create_engine(
        db.url().update_query_dict({"options": options}), hide_parameters=True, pool_pre_ping=True, **pool
    )

    @event.listens_for(engine, "connect")
    def _set_role(dbapi_connection: Any, _record: Any) -> None:
        with dbapi_connection.cursor() as cursor:
            cursor.execute("SET ROLE tia_exec")
        dbapi_connection.commit()

    return engine


def quota_like_the_service(db: PgTestDatabase) -> Engine:
    """Les limites, l'unique connexion et la validation automatique de ``quota_engine``."""
    return committing_itself(cap_idle_transactions(as_connector(db, QUOTA_LIMITS, **QUOTA_POOL), EXEC_ROLE))


class Program:
    """Un connecteur : son bail, sa part du quota commun, et une fermeture signée."""

    def __init__(self, db: PgTestDatabase, clock: FakeTime) -> None:
        self.db = db
        self.account = f"sim-{uuid.uuid4().hex[:12]}"
        self.lease = ConnectorLease(
            db.as_role("tia_exec"), f"term-{self.account}", self.account, uuid.uuid4(), monotonic=clock.monotonic
        )
        self.lease.acquire()
        ceilings = ceiling_rows(
            policy(), vps_refs=[VPS], terminal_refs=[self.lease.terminal_ref], account_refs=[self.account]
        )
        sync_ceilings(db.as_role("tia_ops"), ceilings, config_sha256="a" * 64)
        self.clock = clock
        self.quota = quota_like_the_service(db)
        self.budget = PgSharedBudget(self.lease, VPS, engine=self.quota)

    def common(self, category: RequestCategory) -> dict[str, int]:
        """Les clés partagées par tous les comptes du poste."""
        return {f"system:{category}": 0, f"vps:{VPS}:{category}": 0}

    def with_a_position(self) -> Program:
        self.broker = make_broker(connect=False)
        limiter = RateLimiter(
            policy(),
            monotonic=self.clock.monotonic,
            sleep=self.clock.sleep,
            shared=self.budget,
            scope=BudgetScope(VPS, self.lease.terminal_ref, self.account),
            wall_clock=lambda: AT,
        )
        self.adapter = Mt5Broker(
            SimulatedMt5(self.broker),
            demo_config(),
            limiter,
            trading_enabled=True,
            monotonic=self.clock.monotonic,
            lease=self.lease,
        )
        self.adapter.connect(LOGIN, SERVER, PASSWORD)
        quote(self.broker, "1.10000", "1.10010")
        self.ticket = self.broker.inject_position(
            FX, Side.BUY, Decimal("0.05"), stop_loss=Decimal("1.09000"), magic=MAGIC
        )
        self.exit = closed(self.db, self.account)
        return self

    def close(self) -> None:
        """Un passage : bail prouvé, quota, « j'envoie » en base, puis l'envoi."""
        self.lease.heartbeat()
        position = next(p for p in self.broker.positions() if p.ticket == self.ticket)
        call = self.adapter.prepare_send(closing_request(self.ticket, BrokerOrderType.SELL, "0.05"), closing=position)
        the_journal = journal(self.db, self.account, held=self.lease)
        assert the_journal.status(self.exit.command_id) is S.PENDING
        the_journal.move(self.exit.command_id, S.PENDING, S.SENDING, "appel")
        call()

    def sent(self) -> bool:
        gone = self.broker.positions() == ()
        assert self.broker.send_count == int(gone)
        assert written(self.db, self.exit) == ([(1, "SENDING")] if gone else [])
        return gone

    def unharmed(self) -> bool:
        """Rien n'est parti, et le bail n'est pas perdu : sa preuve se refait au passage suivant."""
        return not self.sent() and not self.lease.excluded() and self.lease.proven_at() is None

    def spent(self, category: RequestCategory) -> int:
        """Unités du compte prises en base."""
        with self.db.engine.connect() as connection:
            return int(
                connection.execute(
                    text("SELECT count(*) FROM tia.broker_budget_reservations WHERE budget_key = :k"),
                    {"k": f"account:{self.account}:{category}"},
                ).scalar_one()
            )


def take_common_locks(connection: Any, program: Program, category: RequestCategory) -> None:
    """Les verrous que prend une réservation, dans la transaction ouverte sur ``connection``."""
    for key in sorted(program.common(category)):
        connection.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"broker:{key}"})


@contextmanager
def slowed(db: PgTestDatabase, table: str, seconds: float) -> Iterator[None]:
    """Chaque ligne ajoutée à ``table`` prend ``seconds`` secondes de plus, dans la base."""
    with db.engine.begin() as connection:
        connection.execute(
            text(
                "CREATE FUNCTION public.slowly() RETURNS trigger LANGUAGE plpgsql AS "
                f"$$ BEGIN PERFORM pg_sleep({seconds}); RETURN NEW; END $$"
            )
        )
        connection.execute(
            text(f"CREATE TRIGGER a_slowly BEFORE INSERT ON {table} FOR EACH ROW EXECUTE FUNCTION public.slowly()")
        )
    try:
        yield
    finally:
        with db.engine.begin() as connection:
            connection.execute(text(f"DROP TRIGGER a_slowly ON {table}"))
            connection.execute(text("DROP FUNCTION public.slowly()"))
