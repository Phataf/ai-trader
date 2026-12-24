"""Une sortie et la preuve du bail : ce qui la retient aujourd'hui, et ce que donnerait un battement joint à l'envoi.

Le connecteur n'envoie rien si la preuve du bail a 20 s ou plus. La règle évite qu'un programme réveillé trop tard
agisse après son successeur ; elle retient aussi des sorties. Trois versions passent les mêmes essais :

- ``BEFORE`` : sans la règle, comme avant elle ;
- ``RULE`` : la règle, telle que le connecteur la porte ;
- ``JOINT`` : la règle, et le départ renouvelé de ``PgCommandJournal``. Le passage à ``SENDING`` est déjà le dernier
  appel à la base avant l'envoi ; la même instruction bat aussi le bail. Aucun appel de plus, et le contrôle final
  reste.

Le bail, le quota et le journal sont ceux du service (``ConnectorLease``, ``PgSharedBudget``, ``PgCommandJournal``) ; la
base est un modèle en mémoire des fonctions des migrations 0007 et 0018. Le nombre d'appels d'une fermeture est une
hypothèse : le service XM n'existe pas. Ni PostgreSQL, ni XM : ``SIMULATED``.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from enum import StrEnum
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError

from tests.command_journal_support import SETTINGS, lost, refused
from tests.factories import NOW
from tests.fake_broker_support import FX, LOGIN, MAGIC, PASSWORD, SERVER, START, close, make_broker, quote
from tests.mt5_simulator import SimulatedMt5
from tests.mt5_support import FakeTime, demo_config, policy
from traderia.control.exits import CommandReading, ExitDuty, ExitStep, IssuedExit, PositionsReading, next_step
from traderia.core.contracts.enums import ClockCheck, CommandStatus, ManagementReason, Side
from traderia.core.ports import (
    BrokerDisconnectedError,
    BrokerOrderType,
    BrokerPosition,
    BrokerRequest,
    FixedClock,
    TradeAction,
)
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.lease_window import LEASE_SEND_WINDOW_SECONDS
from traderia.mt5.rate_limit import BudgetScope, RateLimiter
from traderia.storage.db.budget import ConnectorLease, LeaseError, PgSharedBudget, SharedBudgetUnavailableError
from traderia.storage.db.command_journal import CommandJournalError, MoveRefusal, PgCommandJournal

pytestmark = pytest.mark.unit

STALE = float(
    importlib.import_module("traderia.storage.db.migrations.versions.0007_broker_budgets").LEASE_STALE_SECONDS
)
STATEMENT_LIMIT = 10.0  # durée maximale d'une requête, celle du service simulé ; le journal pose la sienne, 5 s
COMMAND_LIFE = 30.0  # échéance d'une fermeture signée, relue juste avant l'envoi
VOLUME = Decimal("0.05")
REFUSED = (BrokerDisconnectedError, SharedBudgetUnavailableError)  # rien n'a été transmis, c'est certain


# ------------------------------------------------------------------------------------------------ base en mémoire


class SqlError(Exception):
    def __init__(self, sqlstate: str | None, told_by: str | None = None) -> None:
        super().__init__("refus")
        self.sqlstate = sqlstate
        self.diag = SimpleNamespace(source_function=told_by)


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
        self.limit = STATEMENT_LIMIT  # celle de la transaction en cours
        self.heartbeats = 0
        self.written: set[UUID] = set()  # passages à SENDING écrits ; le même identifiant ne s'écrit qu'une fois
        self.calls = 0
        self.move_refused = False  # la base refuse le passage
        self.row_held = False  # une autre transaction tient la ligne du bail en partage
        self.answer_lost = False  # la transaction est validée, sa réponse se perd

    @property
    def moves(self) -> int:
        return len(self.written)

    @contextmanager
    def begin(self) -> Iterator[Database]:
        self.limit = STATEMENT_LIMIT
        yield self

    def execute(self, statement: Any, params: Mapping[str, Any] | None = None) -> Any:
        sql = str(statement)
        if sql.startswith("SET LOCAL"):
            if "statement_timeout" in sql:
                self.limit = int(sql.rpartition("=")[2]) / 1000
            return Answer(0)
        if "tia.command_states" in sql:  # déjà comptée parmi les lectures de ``Bench``
            return SimpleNamespace(all=lambda: [_waiting_close(cast(Mapping[str, Any], params)["command_ids"][0])])
        if not self.reachable:
            raise DBAPIError(sql, params, SqlError(None))
        self.calls += 1
        self.time.sleep(min(self.latency, self.limit))
        if self.latency >= self.limit:
            raise DBAPIError(sql, params, SqlError("57014"))  # query_canceled
        given = {} if params is None else params
        if "acquire_connector_lease" in sql:
            return self._acquire(given)
        process = given["process_id" if "move_command" in sql else "process"]
        mine = (process, given["generation"]) == (self.holder, self.generation)
        if "move_command" in sql:
            return self._move(given, mine=mine, renews="heartbeat_connector_lease" in sql)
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

    def _move(self, given: Mapping[str, Any], *, mine: bool, renews: bool) -> Any:
        """Le passage à SENDING, puis le battement joint s'il est demandé : une instruction, tout ou rien. Le passage
        vient d'abord : la base refuse un bail muet depuis 30 s, comme avant."""
        if not mine:
            raise refused(MoveRefusal.LEASE_NOT_HELD)
        if self.time.monotonic() - self.beaten_at >= STALE:
            raise refused(MoveRefusal.LEASE_STALE)
        if self.move_refused:
            raise refused(MoveRefusal.STATE_CHANGED)
        if renews and self.row_held:
            raise DBAPIError("move", given, SqlError("55P03", "ProcessInterrupts"))  # attente de verrou coupée
        self.written.add(given["transition_id"])
        if renews:
            self.beaten_at = self.time.monotonic()
        if self.answer_lost:
            raise lost()
        row = SimpleNamespace(moved_seq=1, moved_recorded_at=NOW)
        return SimpleNamespace(one=lambda: row)

    def _acquire(self, given: Mapping[str, Any]) -> Answer:
        now = self.time.monotonic()
        if self.holder is not None and self.holder != given["process"] and now - self.beaten_at < STALE:
            raise _lock_not_available("acquire", given)
        if self.holder != given["process"]:
            self.holder, self.generation = given["process"], self.generation + 1
        self.beaten_at = now
        return Answer(self.generation)


def _waiting_close(command_id: UUID) -> SimpleNamespace:
    """L'état d'une fermeture signée, jamais remise."""
    return SimpleNamespace(
        command_id=command_id,
        kind="management",
        account_ref="xm-demo-a",
        created_at=NOW,
        expires_at=NOW + timedelta(seconds=COMMAND_LIFE),
        seq=0,
        status=CommandStatus.PENDING.value,
        reason=None,
        noted_at=None,
        clock_stepped_back=False,
        intact=True,
    )


def _lock_not_available(sql: str, params: Mapping[str, Any]) -> DBAPIError:
    return DBAPIError(sql, params, SqlError("55P03", "exec_stmt_raise"))  # refus d'une fonction du bail


def new_lease(database: Database) -> ConnectorLease:
    """Un programme : son identifiant lui est propre."""
    return ConnectorLease(
        engine=cast(Engine, database),
        terminal_ref="terminal-a",
        account_ref="xm-demo-a",
        process_id=uuid4(),
        monotonic=database.time.monotonic,
    )


# ------------------------------------------------------------------------------------------------ banc


class Version(StrEnum):
    BEFORE = "before"
    RULE = "rule"
    JOINT = "joint"


class _NoRule:
    """Avant la règle : la preuve ne vieillit pas. La base garde ses propres refus, à 30 s."""

    def __init__(self, time: FakeTime) -> None:
        self._time = time

    def proven_at(self) -> float:
        return self._time.monotonic()


@dataclass
class Tally:
    """Un passage : départs, et refus par cause. Aucun refus ne transmet quoi que ce soit."""

    sent: int = 0
    held: int = 0  # le bail ou le quota, avant tout envoi
    late: int = 0  # commande échue avant l'envoi
    order: list[int] = field(default_factory=list)


class Bench:
    """Un connecteur en trading sur le faux courtier, son bail et son quota."""

    def __init__(
        self, *, positions: int = 1, version: Version = Version.RULE, reads_before: int = 1, reads_after: int = 1
    ) -> None:
        self.time = FakeTime()
        self.database = Database(self.time)
        self.lease = new_lease(self.database)
        self.lease.acquire()
        self.journal = PgCommandJournal(
            self.lease, clock=FixedClock(NOW), settings=SETTINGS, clock_check=ClockCheck.UNQUALIFIED
        )
        self.version = version
        self.reads_before = reads_before
        self.reads_after = reads_after
        self.broker: FakeBroker = make_broker(connect=False)
        limiter = RateLimiter(
            policy(),
            monotonic=self.time.monotonic,
            sleep=self.time.sleep,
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
            lease=_NoRule(self.time) if version is Version.BEFORE else self.lease,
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

    def _read(self, times: int) -> None:
        self.time.sleep(times * self.database.latency)

    def write_sending(self) -> None:
        """``SENDING``, dernier appel à la base avant l'envoi. Le journal renouvelle le bail si l'état de la sortie a
        été lu, ce que le répartiteur fait toujours ; les deux autres versions s'en passent."""
        command_id = uuid4()
        if self.version is Version.JOINT:
            self.journal.status(command_id)
        try:
            self.journal.move(command_id, CommandStatus.PENDING, CommandStatus.SENDING, "appel")
        except CommandJournalError as error:
            raise BrokerDisconnectedError("SENDING refusé : rien n'a été transmis") from error

    def close(self, ticket: int, *, frozen: float = 0.0, tally: Tally | None = None) -> bool:
        """Une fermeture entière ; ``False`` : refus certain, rien n'est parti. ``frozen`` : pause après SENDING."""
        seen = Tally() if tally is None else tally
        signed = self.time.monotonic()
        try:
            self._read(self.reads_before)
            call = self.adapter.prepare_send(whole(ticket), closing=self.held(ticket))
            self._read(self.reads_after)
            if self.time.monotonic() - signed < COMMAND_LIFE:
                self.write_sending()
                self.time.sleep(frozen)
            if self.time.monotonic() - signed >= COMMAND_LIFE:
                seen.late += 1
                return False
            call()
        except REFUSED:
            seen.held += 1
            return False
        seen.sent += 1
        self.left_at[ticket] = round(self.time.monotonic() - self.started)
        return True

    def departures(self) -> list[float]:
        return [self.left_at[ticket] for ticket in self.tickets if ticket in self.left_at]

    def one_pass(self) -> Tally:
        """Un passage de la boucle : toutes les sorties dues, puis un seul battement, à la fin."""
        tally = Tally()
        for ticket in [t for t in self.tickets if any(p.ticket == t for p in self.broker.positions())]:
            self.close(ticket, tally=tally)
        with suppress(LeaseError):
            self.lease.heartbeat()
        return tally

    def passes(self, limit: int = 20) -> Tally:
        """Des passages jusqu'à ce que tout soit fermé ; rend le premier."""
        first = self.one_pass()
        for _ in range(limit):
            if not self.broker.positions():
                break
            self.one_pass()
        return first


def whole(ticket: int) -> BrokerRequest:
    return close(ticket, BrokerOrderType.SELL, str(VOLUME))


# ------------------------------------------------------------------------------------------------ 1. la règle


@pytest.mark.parametrize(("age", "sent"), [(19.999, True), (LEASE_SEND_WINDOW_SECONDS, False), (29.0, False)])
def test_an_exit_is_held_once_the_proof_is_twenty_seconds_old(age: float, sent: bool) -> None:
    bench = Bench()
    [ticket] = bench.tickets
    call = bench.adapter.prepare_send(whole(ticket), closing=bench.held(ticket))
    bench.lease.heartbeat()
    bench.time.sleep(age)
    if sent:
        call()
        assert bench.broker.positions() == ()
        return
    with pytest.raises(BrokerDisconnectedError, match="rien n'a été transmis"):
        call()
    assert bench.broker.send_count == 0 and bench.held(ticket).stop_loss == Decimal("1.09000")  # le stop reste posé


def test_the_held_exit_leaves_again_after_a_heartbeat_and_one_second() -> None:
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


def test_when_each_of_twelve_exits_leaves() -> None:
    """Le quota admet neuf demandes par minute, à 3 s d'écart. Sous la règle seule, la septième fermeture part à 63 s
    au lieu de 21 s : les six refusées ont pris leur place dans le quota sans rien envoyer."""
    left = {}
    for version in Version:
        bench = Bench(positions=12, version=version)
        bench.passes()
        left[version] = bench.departures()
    assert left[Version.BEFORE] == [3, 6, 9, 12, 15, 18, 21, 24, 27, 63, 66, 69]
    assert left[Version.RULE] == [3, 6, 9, 12, 15, 18, 63, 66, 69, 72, 75, 78]
    assert left[Version.JOINT] == left[Version.BEFORE]


# ------------------------------------------------------------------------------------------------ 3. base lente

SLOW = [
    # par appel, puis pour chaque version : départs du premier passage, instant du dernier départ (None : rien ne part)
    (0.0, (9, 69), (6, 78), (9, 69)),
    (1.0, (5, 87), (3, 146), (12, 77)),
    (2.0, (2, 281), (1, 533), (12, 121)),
    (3.0, (1, 708), (1, 708), (12, 180)),
    (4.0, (1, 856), (0, None), (12, 240)),
    (4.5, (1, 914), (0, None), (12, 270)),
    (5.0, (0, None), (0, None), (0, None)),
    (6.0, (0, None), (0, None), (0, None)),
    (7.0, (0, None), (0, None), (0, None)),
]


@pytest.mark.parametrize(("latency", "before", "rule", "joint"), SLOW)
def test_twelve_exits_with_a_slow_database(
    latency: float, before: tuple[int, int | None], rule: tuple[int, int | None], joint: tuple[int, int | None]
) -> None:
    """Chaque appel à la base prend ``latency``. Cinq par fermeture : une lecture, deux réservations de quota
    (la demande et le contrôle de la liaison), une relecture, puis SENDING. À 5 s, la limite que le journal pose à ses
    requêtes refuse SENDING, dans les trois versions."""
    seen = []
    for version in (Version.BEFORE, Version.RULE, Version.JOINT):
        bench = Bench(positions=12, version=version)
        bench.database.latency = latency
        first = bench.passes()
        left = bench.departures()
        assert len(left) == bench.broker.send_count and len(left) in (0, 12)
        seen.append((first.sent, max(left) if left else None))
    assert seen == [before, rule, joint]


@pytest.mark.parametrize(("reads_before", "reads_after"), [(1, 1), (2, 1), (1, 2), (6, 3)])
@pytest.mark.parametrize("latency", [0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 4.5, 5.0, 6.0, 9.0])
@pytest.mark.parametrize("positions", [1, 12])
def test_joint_no_exit_leaves_later_than_before_the_rule(
    positions: int, latency: float, reads_before: int, reads_after: int
) -> None:
    """La comparaison qui compte, sortie par sortie : jamais plus tard qu'avant la règle, et rien de perdu."""
    left = {}
    for version in (Version.BEFORE, Version.JOINT):
        bench = Bench(positions=positions, version=version, reads_before=reads_before, reads_after=reads_after)
        bench.database.latency = latency
        bench.passes()
        left[version] = bench.departures()
    assert len(left[Version.JOINT]) == len(left[Version.BEFORE])
    assert all(joint <= before for joint, before in zip(left[Version.JOINT], left[Version.BEFORE], strict=True))


def test_joint_adds_no_call_to_the_database() -> None:
    calls = {}
    for version in Version:
        bench = Bench(version=version)
        [ticket] = bench.tickets
        already = bench.database.calls
        assert bench.close(ticket)
        calls[version] = (bench.database.calls - already, bench.database.moves, bench.database.heartbeats)
    assert set(calls.values()) == {(3, 1, 1)}  # deux réservations, SENDING ; le seul battement est celui du démarrage


# ---------------------------------------------------------------------------------------------- 4. ce qui ne change pas


@pytest.mark.parametrize("version", Version)
def test_with_the_database_down_no_exit_leaves_even_under_a_fresh_proof(version: Version) -> None:
    """Le quota partagé et SENDING vivent en base : ce refus existait avant la règle des 20 s."""
    bench = Bench(version=version)
    [ticket] = bench.tickets
    bench.database.reachable = False
    with pytest.raises(SharedBudgetUnavailableError):
        bench.adapter.prepare_send(whole(ticket), closing=bench.held(ticket))
    assert bench.broker.send_count == 0
    bench.database.reachable = True
    bench.lease.heartbeat()
    assert bench.close(ticket)


@pytest.mark.parametrize(("version", "sent"), [(Version.BEFORE, True), (Version.RULE, False), (Version.JOINT, True)])
def test_an_exit_whose_lease_was_silent_for_twenty_five_seconds(version: Version, sent: bool) -> None:
    bench = Bench(version=version)
    [ticket] = bench.tickets
    bench.time.sleep(25.0)
    assert bench.close(ticket) is sent


@pytest.mark.parametrize("version", Version)
@pytest.mark.parametrize("pause", [31.0, 600.0])
def test_after_a_long_pause_nobody_used_the_exit_leaves_at_the_next_pass(pause: float, version: Version) -> None:
    """La base refuse le quota d'un bail muet depuis 30 s, règle ou non ; le battement de fin de passage le rend."""
    bench = Bench(version=version)
    bench.time.sleep(pause)
    assert (bench.one_pass().sent, bench.one_pass().sent) == (0, 1)


@pytest.mark.parametrize(("version", "sent"), [(Version.BEFORE, True), (Version.RULE, False), (Version.JOINT, False)])
def test_joint_a_program_frozen_after_sending_still_sends_nothing(version: Version, sent: bool) -> None:
    """Le contrôle final reste : figé 20 s après SENDING, le programme ne sait plus si le bail est à lui."""
    bench = Bench(version=version)
    [ticket] = bench.tickets
    assert bench.close(ticket, frozen=20.0) is sent
    assert bench.broker.send_count == int(sent)


@pytest.mark.parametrize("version", [Version.RULE, Version.JOINT])
def test_a_program_awake_after_its_successor_never_sends(version: Version) -> None:
    bench = Bench(version=version)
    [ticket] = bench.tickets
    call = bench.adapter.prepare_send(whole(ticket), closing=bench.held(ticket))
    bench.time.sleep(31)
    new_lease(bench.database).acquire()  # le successeur a pris le bail
    with pytest.raises(BrokerDisconnectedError):
        bench.write_sending()
    with pytest.raises(BrokerDisconnectedError):
        call()
    assert not bench.close(ticket)
    with suppress(LeaseError):
        bench.lease.heartbeat()
    assert bench.lease.excluded() and not bench.close(ticket)
    assert bench.broker.send_count == 0


@pytest.mark.parametrize("broken", ["base trop lente", "bail repris", "passage refusé", "réponse perdue"])
def test_joint_renewal_and_sending_succeed_together_or_nothing_is_sent(broken: str) -> None:
    """Une seule transaction. Sans réponse, le programme ignore si elle est validée : il n'a ni preuve, ni envoi."""
    bench = Bench(version=Version.JOINT)
    [ticket] = bench.tickets
    call = bench.adapter.prepare_send(whole(ticket), closing=bench.held(ticket))
    proven, beaten = bench.lease.proven_at(), bench.database.beaten_at
    bench.time.sleep(20.0 if broken != "bail repris" else 31.0)
    if broken == "base trop lente":
        bench.database.latency = STATEMENT_LIMIT + 1
    elif broken == "bail repris":
        new_lease(bench.database).acquire()
        beaten = bench.database.beaten_at
    elif broken == "passage refusé":
        bench.database.move_refused = True
    else:
        bench.database.answer_lost = True
    with pytest.raises(BrokerDisconnectedError):
        bench.write_sending()
    assert bench.lease.proven_at() == proven
    written = broken == "réponse perdue"
    assert (bench.database.moves, bench.database.beaten_at != beaten) == (int(written), written)
    with pytest.raises(BrokerDisconnectedError):  # même en passant outre le refus, le contrôle final retient
        call()
    assert bench.broker.send_count == 0


@pytest.mark.parametrize(("age", "sent"), [(0.0, True), (19.0, True), (20.0, False), (29.0, False)])
def test_joint_a_lease_row_held_elsewhere_leaves_the_exit_to_the_former_proof(age: float, sent: bool) -> None:
    """Une entrée restée ouverte en base tient la ligne du bail. La sortie s'écrit quand même, sans
    renouvellement : elle part sous une preuve de moins de 20 s, comme sous la règle seule, et jamais au-delà."""
    for version in (Version.RULE, Version.JOINT):
        bench = Bench(version=version)
        [ticket] = bench.tickets
        bench.database.row_held = True
        bench.time.sleep(age)
        assert bench.close(ticket) is sent
        assert (bench.database.moves, bench.broker.send_count) == (1, int(sent))


def test_joint_the_proof_is_dated_before_the_call() -> None:
    """Un appel de 4 s prouve le bail à l'instant où il part, pas à celui de la réponse : il reste 16 s, pas 20."""
    bench = Bench(version=Version.JOINT)
    [ticket] = bench.tickets
    call = bench.adapter.prepare_send(whole(ticket), closing=bench.held(ticket))
    bench.database.latency = 4.0
    started = bench.time.monotonic()
    bench.write_sending()
    assert bench.lease.proven_at() == started
    bench.time.sleep(16.0)
    with pytest.raises(BrokerDisconnectedError):
        call()


def test_joint_the_quota_wait_comes_before_the_proof() -> None:
    """Après une attente de quota de 25 s, l'envoi part : la preuve vient de SENDING, écrit ensuite."""
    sent = {}
    for version in (Version.RULE, Version.JOINT):
        bench = Bench(version=version)
        [ticket] = bench.tickets
        call = bench.adapter.prepare_send(whole(ticket), closing=bench.held(ticket))
        bench.time.sleep(25.0)
        bench.write_sending()
        with suppress(BrokerDisconnectedError):
            call()
        sent[version] = bench.broker.send_count
    assert sent == {Version.RULE: 0, Version.JOINT: 1}


def test_joint_nobody_takes_the_lease_just_renewed_by_sending() -> None:
    bench = Bench(version=Version.JOINT)
    bench.time.sleep(29)
    bench.write_sending()
    bench.time.sleep(29)
    with pytest.raises(LeaseError):
        new_lease(bench.database).acquire()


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
