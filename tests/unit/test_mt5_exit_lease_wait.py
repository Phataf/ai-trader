"""Une sortie et la preuve du bail : ce qui la retient aujourd'hui, et ce que donnerait un renouvellement avant l'envoi.

Le connecteur n'envoie rien si la preuve du bail a 20 s ou plus. La règle évite qu'un programme réveillé trop tard
agisse après son successeur ; elle retient aussi des sorties. Ces essais montrent :

1. **la règle** : rien ne part à 20 s, le refus est certain, et la sortie repart après un battement réussi ;
2. **un défaut sans aucune panne** : dans un long passage, le quota espace les fermetures et la preuve vieillit ;
3. **la solution proposée** (``Renewal``, écrite ici seulement : le connecteur ne change pas) : battre dans le même fil,
   avant la préparation, pendant l'attente du quota et à la fin de la préparation. Le contrôle final reste ;
4. **ce qu'elle ne change pas** : base coupée, bail repris par un successeur ;
5. **pourquoi aucune exception** : ce que ferait un envoi tardif, action par action, sur le faux courtier.

Le bail et le quota sont ceux du service (``ConnectorLease``, ``PgSharedBudget``) ; la base est un modèle en mémoire des
fonctions de la migration 0007. Ni PostgreSQL, ni XM : ``SIMULATED``.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError

from tests.factories import NOW
from tests.fake_broker_support import FX, LOGIN, MAGIC, PASSWORD, SERVER, START, close, make_broker, quote
from tests.mt5_simulator import SimulatedMt5
from tests.mt5_support import FakeTime, demo_config, policy
from traderia.control.exits import CommandReading, ExitDuty, ExitStep, IssuedExit, PositionsReading, next_step
from traderia.core.contracts.enums import CommandStatus, ManagementReason, Side
from traderia.core.ports import (
    BrokerDisconnectedError,
    BrokerOrderType,
    BrokerPosition,
    BrokerRequest,
    TradeAction,
)
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.lease_window import LEASE_SEND_WINDOW_SECONDS
from traderia.mt5.rate_limit import BudgetScope, RateLimiter
from traderia.storage.db.budget import ConnectorLease, LeaseError, PgSharedBudget, SharedBudgetUnavailableError

pytestmark = pytest.mark.unit

STALE = float(
    importlib.import_module("traderia.storage.db.migrations.versions.0007_broker_budgets").LEASE_STALE_SECONDS
)
STATEMENT_LIMIT = 10.0  # durée maximale d'une requête, celle du service simulé
RENEW_AFTER = 5.0  # solution proposée : âge de la preuve à partir duquel on bat
SLICE = 5.0  # solution proposée : tranche d'attente du quota entre deux regards sur la preuve
VOLUME = Decimal("0.05")
REFUSED = (BrokerDisconnectedError, SharedBudgetUnavailableError)  # rien n'a été transmis, c'est certain


# ------------------------------------------------------------------------------------------------ base en mémoire


class SqlError(Exception):
    def __init__(self, sqlstate: str | None) -> None:
        super().__init__("refus")
        self.sqlstate = sqlstate


@dataclass(frozen=True)
class Answer:
    value: float

    def scalar_one(self) -> float:
        return self.value


class Database:
    """Le bail tel que la migration 0007 le juge : un détenteur, une génération, 30 s sans battement."""

    def __init__(self, time: FakeTime) -> None:
        self.time = time
        self.holder: UUID | None = None
        self.generation = 0
        self.beaten_at = float("-inf")
        self.reachable = True
        self.latency = 0.0
        self.heartbeats = 0

    @contextmanager
    def begin(self) -> Iterator[Database]:
        yield self

    def execute(self, statement: Any, params: Mapping[str, Any] | None = None) -> Answer:
        sql = str(statement)
        if sql.startswith("SET LOCAL"):
            return Answer(0)
        if not self.reachable:
            raise DBAPIError(sql, params, SqlError(None))
        self.time.sleep(min(self.latency, STATEMENT_LIMIT))
        if self.latency > STATEMENT_LIMIT:
            raise DBAPIError(sql, params, SqlError("57014"))  # query_canceled
        given = {} if params is None else params
        if "acquire_connector_lease" in sql:
            return self._acquire(given)
        mine = (given["process"], given["generation"]) == (self.holder, self.generation)
        if "heartbeat_connector_lease" in sql:
            self.heartbeats += 1
            if not mine:
                raise _lock_not_available(sql, given)
            self.beaten_at = self.time.monotonic()
        elif "reserve_broker_budget" in sql:
            if not mine or self.time.monotonic() - self.beaten_at >= STALE:
                raise _lock_not_available(sql, given)
        else:
            raise NotImplementedError(sql)
        return Answer(0)

    def _acquire(self, given: Mapping[str, Any]) -> Answer:
        now = self.time.monotonic()
        if self.holder is not None and self.holder != given["process"] and now - self.beaten_at < STALE:
            raise _lock_not_available("acquire", given)
        if self.holder != given["process"]:
            self.holder, self.generation = given["process"], self.generation + 1
        self.beaten_at = now
        return Answer(self.generation)


def _lock_not_available(sql: str, params: Mapping[str, Any]) -> DBAPIError:
    return DBAPIError(sql, params, SqlError("55P03"))


def new_lease(database: Database) -> ConnectorLease:
    """Un programme : son identifiant lui est propre."""
    return ConnectorLease(
        engine=cast(Engine, database),
        terminal_ref="terminal-a",
        account_ref="xm-demo-a",
        process_id=uuid4(),
        monotonic=database.time.monotonic,
    )


# ------------------------------------------------------------------------------------------------ solution proposée


class Renewal:
    """Battre dans le fil qui envoie. Un battement réussi prouve que personne n'a pris le bail ; en échec, la preuve est
    effacée et le contrôle final refuse. Figé avec ce fil, il ne bat plus : un successeur peut prendre le bail."""

    def __init__(self, lease: ConnectorLease, time: FakeTime) -> None:
        self._lease = lease
        self._time = time

    def keep(self) -> None:
        proven = self._lease.proven_at()
        if proven is None or self._time.monotonic() - proven >= RENEW_AFTER:
            with suppress(LeaseError):
                self._lease.heartbeat()

    def sleep(self, seconds: float) -> None:
        """Remplace l'attente du limiteur, dont aucune règle ne change."""
        while seconds > 0.0:
            part = min(SLICE, seconds)
            self._time.sleep(part)
            seconds -= part
            self.keep()


class Bench:
    """Un connecteur en trading sur le faux courtier, son bail et son quota."""

    def __init__(self, *, positions: int = 1, renewed: bool = False) -> None:
        self.time = FakeTime()
        self.database = Database(self.time)
        self.lease = new_lease(self.database)
        self.lease.acquire()
        self.renewal = Renewal(self.lease, self.time) if renewed else None
        self.broker: FakeBroker = make_broker(connect=False)
        limiter = RateLimiter(
            policy(),
            monotonic=self.time.monotonic,
            sleep=self.time.sleep if self.renewal is None else self.renewal.sleep,
            shared=PgSharedBudget(lease=self.lease, vps_ref="vps-a"),
            scope=BudgetScope("vps-a", "terminal-a", "xm-demo-a"),
            wall_clock=lambda: START,
        )
        self.adapter = Mt5Broker(
            SimulatedMt5(self.broker),
            demo_config(),
            limiter,
            trading_enabled=True,
            monotonic=self.time.monotonic,
            lease=self.lease,
        )
        self.adapter.connect(LOGIN, SERVER, PASSWORD)
        quote(self.broker, "1.10000", "1.10010")
        self.tickets = [self._position() for _ in range(positions)]
        self.lease.heartbeat()
        self.started = self.time.monotonic()
        self.left_at: dict[int, float] = {}  # instant de départ de chaque fermeture

    def _position(self) -> int:
        return self.broker.inject_position(FX, Side.BUY, VOLUME, stop_loss=Decimal("1.09000"), magic=MAGIC)

    def held(self, ticket: int) -> BrokerPosition:
        return next(p for p in self.broker.positions() if p.ticket == ticket)

    def prepared(self, request: BrokerRequest, ticket: int) -> Callable[[], object]:
        if self.renewal is not None:
            self.renewal.keep()
        call = self.adapter.prepare_send(request, closing=self.held(ticket))
        if self.renewal is not None:
            self.renewal.keep()
        return call

    def close(self, ticket: int, *, writes: int = 0) -> bool:
        """``False`` : refus certain, rien n'est parti. ``writes`` : appels à la base entre préparation et envoi."""
        try:
            call = self.prepared(whole(ticket), ticket)
            self.time.sleep(writes * self.database.latency)
            call()
        except REFUSED:
            return False
        self.left_at[ticket] = round(self.time.monotonic() - self.started)
        return True

    def departures(self) -> list[float]:
        return [self.left_at[ticket] for ticket in self.tickets]

    def one_pass(self, *, writes: int = 0) -> list[bool]:
        """Un passage de la boucle : toutes les sorties dues, puis un seul battement, à la fin."""
        due = [ticket for ticket in self.tickets if any(p.ticket == ticket for p in self.broker.positions())]
        sent = [self.close(ticket, writes=writes) for ticket in due]
        with suppress(LeaseError):
            self.lease.heartbeat()
        return sent


def whole(ticket: int) -> BrokerRequest:
    return close(ticket, BrokerOrderType.SELL, str(VOLUME))


# ------------------------------------------------------------------------------------------------ 1. la règle


@pytest.mark.parametrize(("age", "sent"), [(19.999, True), (LEASE_SEND_WINDOW_SECONDS, False), (29.0, False)])
def test_today_an_exit_is_held_once_the_proof_is_twenty_seconds_old(age: float, sent: bool) -> None:
    bench = Bench()
    [ticket] = bench.tickets
    call = bench.prepared(whole(ticket), ticket)
    bench.lease.heartbeat()
    bench.time.sleep(age)
    if sent:
        call()
        assert bench.broker.positions() == ()
        return
    with pytest.raises(BrokerDisconnectedError, match="rien n'a été transmis"):
        call()
    assert bench.broker.send_count == 0 and bench.held(ticket).stop_loss == Decimal("1.09000")  # le stop reste posé


def test_today_the_held_exit_leaves_again_after_a_heartbeat_and_one_second() -> None:
    bench = Bench()
    [ticket] = bench.tickets
    bench.time.sleep(25)
    assert not bench.close(ticket)
    issued = IssuedExit(command_id=uuid4(), expires_at=NOW + timedelta(seconds=30))
    duty = ExitDuty(
        account_ref="xm-demo-a", position_ticket=ticket, reason=ManagementReason.KILL_SWITCH, commands=(issued,)
    )
    refused = CommandReading(status=CommandStatus.REJECTED, at=NOW, reason="rien n'a été transmis")

    def step(seconds: float) -> ExitStep:
        now = NOW + timedelta(seconds=seconds)
        positions = PositionsReading(at=now, tickets=frozenset({ticket}))
        return next_step(duty, positions=positions, read=lambda _: refused, now=now).step

    assert [step(0.5), step(1)] == [ExitStep.WAIT, ExitStep.ISSUE]
    assert not bench.close(ticket)  # sans battement, la commande suivante est retenue aussi
    bench.lease.heartbeat()
    assert bench.close(ticket) and bench.broker.positions() == ()


# ------------------------------------------------------------------------------------------------ 2. sans panne


def test_today_a_long_pass_holds_exits_without_any_outage() -> None:
    bench = Bench(positions=12)
    assert bench.one_pass() == [True] * 6 + [False] * 6
    assert len(bench.broker.positions()) == 6


# ------------------------------------------------------------------------------------------------ 3. la solution


def test_renewed_every_exit_of_a_long_pass_leaves() -> None:
    bench = Bench(positions=12, renewed=True)
    assert bench.one_pass() == [True] * 12
    assert bench.broker.positions() == ()


def test_when_each_of_twelve_exits_leaves() -> None:
    """Le quota admet neuf demandes par minute, à 3 s d'écart. La septième fermeture part à 63 s au lieu de 21 s :
    les six refusées ont pris leur place dans le quota sans rien envoyer."""
    departures = {}
    for renewed in (False, True):
        bench = Bench(positions=12, renewed=renewed)
        while bench.broker.positions():
            bench.one_pass()
        departures[renewed] = bench.departures()
    assert departures[False] == [3, 6, 9, 12, 15, 18, 63, 66, 69, 72, 75, 78]
    assert departures[True] == [3, 6, 9, 12, 15, 18, 21, 24, 27, 63, 66, 69]


@pytest.mark.parametrize("pause", [25.0, 31.0, 600.0])
def test_renewed_an_exit_leaves_at_once_after_a_long_pause_nobody_used(pause: float) -> None:
    bench = Bench(renewed=True)
    [ticket] = bench.tickets
    bench.time.sleep(pause)  # le programme était figé, aucun autre n'a pris le bail
    assert bench.close(ticket)
    with pytest.raises(LeaseError):
        new_lease(bench.database).acquire()  # le bail est neuf : un autre programme ne peut plus le prendre


@pytest.mark.parametrize(
    ("latency", "today", "proposed", "last"), [(0.0, 6, 12, 69), (1.0, 4, 12, 80), (3.0, 1, 12, 216), (6.5, 0, 12, 465)]
)
def test_renewed_with_a_slow_database_every_exit_leaves_later(
    latency: float, today: int, proposed: int, last: int
) -> None:
    """Chaque appel à la base prend ``latency`` ; deux autres suivent la préparation (vérification, puis SENDING). Un
    battement retarde les sorties suivantes d'un appel, comme la réservation du quota."""
    sent = {}
    for renewed in (False, True):
        bench = Bench(positions=12, renewed=renewed)
        bench.database.latency = latency
        sent[renewed] = sum(bench.one_pass(writes=2))
        assert bench.broker.send_count == sent[renewed]
    assert (sent[False], sent[True]) == (today, proposed)
    assert max(bench.left_at.values()) == last


def test_renewed_a_database_slower_than_seven_seconds_a_call_still_holds_exits() -> None:
    bench = Bench(renewed=True)
    [ticket] = bench.tickets
    bench.database.latency = 7.0
    assert not bench.close(ticket, writes=2) and bench.broker.send_count == 0
    bench.database.latency = 0.0
    assert bench.close(ticket)


# ---------------------------------------------------------------------------------------------- 4. ce qui ne change pas


@pytest.mark.parametrize("renewed", [False, True])
def test_with_the_database_down_no_exit_leaves_even_under_a_fresh_proof(renewed: bool) -> None:
    """Le quota partagé vit en base : ce refus existait avant la règle des 20 s, et le renouvellement n'y peut rien."""
    bench = Bench(renewed=renewed)
    [ticket] = bench.tickets
    bench.database.reachable = False
    with pytest.raises(SharedBudgetUnavailableError):
        bench.prepared(whole(ticket), ticket)
    assert bench.broker.send_count == 0
    bench.database.reachable = True
    bench.lease.heartbeat()
    assert bench.close(ticket)


@pytest.mark.parametrize("renewed", [False, True])
def test_a_program_awake_after_its_successor_never_sends(renewed: bool) -> None:
    bench = Bench(renewed=renewed)
    [ticket] = bench.tickets
    call = bench.prepared(whole(ticket), ticket)
    bench.time.sleep(31)
    new_lease(bench.database).acquire()  # le successeur a pris le bail
    with pytest.raises(BrokerDisconnectedError):
        call()
    assert not bench.close(ticket)
    with suppress(LeaseError):
        bench.lease.heartbeat()
    assert bench.lease.excluded() and not bench.close(ticket)
    assert bench.broker.send_count == 0


# ------------------------------------------------------------------------------------------------ 5. aucune exception


def _stop(ticket: int, price: str) -> BrokerRequest:
    return BrokerRequest(
        action=TradeAction.SLTP,
        symbol=FX,
        position_ticket=ticket,
        stop_loss=Decimal(price),
        take_profit=None,
        magic=MAGIC,
        comment="stop",
    )


def test_a_late_whole_close_is_refused_by_the_fake_broker() -> None:
    """Sur XM, c'est une hypothèse (H-XM-CLOSE-BY-TICKET) : elle ne suffit pas pour lever la règle."""
    bench = Bench(positions=2)
    closed, reduced = bench.tickets
    bench.broker.send(whole(closed))
    bench.broker.send(close(reduced, BrokerOrderType.SELL, "0.02"))
    codes = [bench.broker.send(whole(ticket)).retcode for ticket in (closed, reduced)]
    assert codes == [10036, 10038]
    assert [(p.ticket, p.side, p.volume) for p in bench.broker.positions()] == [(reduced, Side.BUY, Decimal("0.03"))]


def test_a_late_partial_close_reduces_twice() -> None:
    bench = Bench()
    [ticket] = bench.tickets
    for _ in range(2):  # le successeur, puis le programme réveillé
        bench.broker.send(close(ticket, BrokerOrderType.SELL, "0.02"))
    assert bench.held(ticket).volume == Decimal("0.01")  # une seule réduction laissait 0,03


def test_a_late_stop_move_widens_the_stop() -> None:
    bench = Bench()
    [ticket] = bench.tickets
    bench.broker.send(_stop(ticket, "1.09600"))  # le successeur
    bench.broker.send(_stop(ticket, "1.09300"))  # le programme réveillé
    assert bench.held(ticket).stop_loss == Decimal("1.09300")
