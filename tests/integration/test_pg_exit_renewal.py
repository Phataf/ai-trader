"""Le départ d'une sortie bat le bail, dans la même instruction, sur un vrai serveur. CI seulement.

- **Ligne libre** : ``SENDING`` et le battement tiennent ensemble, ou pas du tout. Une entrée ne bat rien.
- **Ligne occupée** (``55P03``) : l'instruction commune n'écrit rien ; le passage s'écrit seul, et la sortie part si la
  preuve d'avant a moins de 20 s, sinon rien ne part.
- **Un refus du battement** porte le même code ; la fonction du serveur qui le rend les distingue. Rien ne part.
- **Toute autre erreur, ou une réponse perdue** : rien ne part, et le passage seul ne s'essaie pas.
- **Un successeur, une réservation ou un battement au même moment** : ni double détenteur, ni interblocage.

Un compte neuf par test : la base est commune au module. Le courtier est le faux courtier.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Engine, Row, event, text
from sqlalchemy.exc import DBAPIError
from structlog.testing import capture_logs

from tests.command_journal_support import SETTINGS
from tests.fake_broker_support import FX, LOGIN, MAGIC, PASSWORD, SERVER, make_broker, quote
from tests.fake_broker_support import close as closing_request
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
    refused_send,
    rows,
    written,
)
from tests.mt5_simulator import SimulatedMt5
from tests.mt5_support import FakeTime, demo_config, policy
from tests.pg_support import PgTestDatabase
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import ClockCheck, CommandStatus, Side
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerDisconnectedError, BrokerOrderType, FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.rate_limit import RateLimiter
from traderia.storage.db import command_journal as module
from traderia.storage.db import roles as r
from traderia.storage.db.budget import ConnectorLease, LeaseError, PgSharedBudget, sync_ceilings
from traderia.storage.db.command_journal import (
    CommandJournalError,
    CommandMoveRefusedError,
    MoveRefusal,
    PgCommandJournal,
)

pytestmark = pytest.mark.integration

S = CommandStatus
JOINT = module._RENEWING_MOVE
MOVE, BEAT = "tia.move_command(", "tia.heartbeat_connector_lease("


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def account() -> str:
    return f"sim-{uuid.uuid4().hex[:12]}"


@pytest.fixture
def clock() -> FakeTime:
    return FakeTime()


def held_since(db: PgTestDatabase, account: str, clock: FakeTime) -> ConnectorLease:
    """Le bail du compte, sur une horloge que l'essai avance."""
    mine = ConnectorLease(db.as_role("tia_exec"), f"term-{account}", account, uuid.uuid4(), monotonic=clock.monotonic)
    mine.acquire()
    return mine


def lease_row(db: PgTestDatabase, account: str) -> Row[Any]:
    with db.engine.connect() as connection:
        return connection.execute(
            text(
                "SELECT process_id, generation, heartbeat_at, clock_timestamp() - heartbeat_at AS silence "
                "FROM tia.connector_leases WHERE account_ref = :a"
            ),
            {"a": account},
        ).one()


def beaten_at(db: PgTestDatabase, account: str) -> datetime:
    beat: datetime = lease_row(db, account).heartbeat_at
    return beat


def joint(mine: ConnectorLease, the_command: ManagementCommand, **over: Any) -> dict[str, Any]:
    return {**parameters(mine, the_command), "terminal_ref": mine.terminal_ref, **over}


def leave(the_journal: PgCommandJournal, the_command: Any) -> None:
    """Comme le répartiteur : l'état est lu, puis le départ est écrit."""
    assert the_journal.status(the_command.command_id) is S.PENDING
    the_journal.move(the_command.command_id, S.PENDING, S.SENDING, "appel")


def sqlstate(error: pytest.ExceptionInfo[DBAPIError]) -> object:
    return getattr(error.value.orig, "sqlstate", None)


def told_by(error: BaseException | None) -> tuple[object, object]:
    """Code et fonction du serveur : ce qui distingue une ligne occupée d'un refus du battement."""
    assert isinstance(error, DBAPIError)
    return getattr(error.orig, "sqlstate", None), getattr(getattr(error.orig, "diag", None), "source_function", None)


@contextmanager
def statements(engine: Engine) -> Iterator[list[str]]:
    seen: list[str] = []

    def note(_c: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if MOVE in statement or BEAT in statement:
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", note)


@contextmanager
def entry_left_open(db: PgTestDatabase, account: str, mine: ConnectorLease) -> Iterator[None]:
    """Une entrée dont la transaction reste ouverte en base, comme après une liaison morte en plein enregistrement :
    elle tient la ligne du bail en partage."""
    order = ordered(db, account)
    with db.as_role("tia_exec").connect() as connection:
        transaction = connection.begin()
        connection.execute(CALL, parameters(mine, order))
        try:
            yield
        finally:
            transaction.rollback()


# --- ligne libre : les deux écritures, en une instruction -------------------------------------------------------------


@pytest.mark.parametrize("make", EXITS)
def test_an_exit_leaves_and_beats_the_lease_in_one_statement(
    db: PgTestDatabase, account: str, clock: FakeTime, make: Maker
) -> None:
    mine, the_exit = held_since(db, account, clock), make(db, account)
    age_heartbeat(db, account, 25)
    clock.sleep(25)
    with statements(mine.engine) as seen:
        leave(journal(db, account, held=mine), the_exit)
    (only,) = seen
    assert MOVE in only and BEAT in only
    assert written(db, the_exit) == [(1, "SENDING")]
    assert lease_row(db, account).silence < timedelta(seconds=10)
    assert mine.proven_at() == clock.monotonic()


def test_an_entry_beats_nothing(db: PgTestDatabase, account: str, clock: FakeTime) -> None:
    mine, order = held_since(db, account, clock), ordered(db, account)
    age_heartbeat(db, account, 12)
    before, proven = beaten_at(db, account), mine.proven_at()
    clock.sleep(12)
    with statements(mine.engine) as seen:
        leave(journal(db, account, held=mine), order)
    assert len(seen) == 1 and BEAT not in seen[0]
    assert written(db, order) == [(1, "SENDING")]
    assert (beaten_at(db, account), mine.proven_at()) == (before, proven)


def test_the_outcome_of_an_exit_beats_nothing(db: PgTestDatabase, account: str) -> None:
    the_journal, the_exit = journal(db, account), closed(db, account)
    leave(the_journal, the_exit)
    before = beaten_at(db, account)
    the_journal.move(the_exit.command_id, S.SENDING, S.FILLED, "exécutée")
    assert beaten_at(db, account) == before


def test_a_refused_beat_cancels_the_move(db: PgTestDatabase, account: str) -> None:
    mine, the_exit = lease(db, account), closed(db, account)
    with pytest.raises(DBAPIError) as refused, mine.engine.begin() as connection:
        connection.execute(JOINT, joint(mine, the_exit, terminal_ref=f"autre-{account}"))
    assert told_by(refused.value) == ("55P03", "exec_stmt_raise")
    assert rows(db, the_exit) == []


@pytest.mark.parametrize("row_held", [False, True], ids=["ligne-libre", "ligne-occupee"])
def test_a_beat_that_refuses_never_opens_the_move_alone(db: PgTestDatabase, account: str, row_held: bool) -> None:
    """Le bail en base est celui d'un autre terminal : le passage seul réussirait, le battement refuse. Rien ne part.
    ``ligne-occupee`` : la ligne du **vrai** bail est tenue ; ce battement-là ne l'attend pas, il ne la trouve pas."""
    mine, the_exit = lease(db, account), closed(db, account)
    other = ConnectorLease(mine.engine, f"autre-{account}", account, mine.process_id, generation=mine.token())
    the_journal = journal(db, account, held=other)
    held = entry_left_open(db, account, mine) if row_held else nullcontext()
    with held, statements(mine.engine) as seen, pytest.raises(CommandJournalError) as raised:
        leave(the_journal, the_exit)
    assert not isinstance(raised.value, CommandMoveRefusedError)
    assert told_by(raised.value.__cause__) == ("55P03", "exec_stmt_raise")
    (only,) = seen
    assert BEAT in only
    assert (rows(db, the_exit), other.proven_at()) == ([], None)


def test_a_refused_move_cancels_the_beat(db: PgTestDatabase, account: str) -> None:
    mine, the_exit = lease(db, account), closed(db, account)
    age_heartbeat(db, account, 12)
    before = beaten_at(db, account)
    with pytest.raises(DBAPIError) as refused, mine.engine.begin() as connection:
        connection.execute(JOINT, joint(mine, the_exit, before="SENT", after="FILLED"))
    assert sqlstate(refused) == r.COMMAND_JOURNAL_REFUSALS[MoveRefusal.STATE_CHANGED.value]
    assert (rows(db, the_exit), beaten_at(db, account)) == ([], before)


def test_a_rolled_back_departure_leaves_neither(db: PgTestDatabase, account: str) -> None:
    mine, the_exit = lease(db, account), closed(db, account)
    age_heartbeat(db, account, 12)
    before = beaten_at(db, account)
    with mine.engine.connect() as connection:
        transaction = connection.begin()
        assert connection.execute(JOINT, joint(mine, the_exit)).one().moved_seq == 1
        transaction.rollback()
    assert (rows(db, the_exit), beaten_at(db, account)) == ([], before)


@pytest.mark.parametrize("make", EXITS)
def test_a_silent_lease_is_refused_and_never_made_young_again(db: PgTestDatabase, account: str, make: Maker) -> None:
    the_journal, the_exit = journal(db, account), make(db, account)
    age_heartbeat(db, account)
    before = beaten_at(db, account)
    assert the_journal.status(the_exit.command_id) is S.PENDING
    assert refused_send(the_journal, the_exit) is MoveRefusal.LEASE_STALE
    assert (rows(db, the_exit), beaten_at(db, account)) == ([], before)


def test_a_replaced_process_writes_nothing_and_beats_nothing(db: PgTestDatabase, account: str, clock: FakeTime) -> None:
    former, the_exit = held_since(db, account, clock), closed(db, account)
    proven = former.proven_at()
    age_heartbeat(db, account)
    lease(db, account)  # un autre processus reprend le compte
    before = lease_row(db, account)
    clock.sleep(31)
    old = journal(db, account, held=former)
    assert old.status(the_exit.command_id) is S.PENDING
    assert refused_send(old, the_exit) is MoveRefusal.LEASE_NOT_HELD
    after = lease_row(db, account)
    assert (after.process_id, after.generation, after.heartbeat_at) == (
        before.process_id,
        before.generation,
        before.heartbeat_at,
    )
    assert (rows(db, the_exit), former.proven_at()) == ([], proven)


# --- ligne occupée : le passage seul, et la preuve d'avant ------------------------------------------------------------


def test_the_joint_statement_writes_nothing_while_the_row_is_held(db: PgTestDatabase, account: str) -> None:
    """Rouge si une version de PostgreSQL change le nom de cette fonction : sans lui, l'exception ne s'ouvre plus et une
    sortie attend de nouveau derrière une ligne occupée (``_LOCK_WAIT_CUT_BY``)."""
    mine, the_exit = lease(db, account), closed(db, account)
    with entry_left_open(db, account, mine):
        with pytest.raises(DBAPIError) as refused, mine.engine.begin() as connection:
            connection.execute(text("SET LOCAL lock_timeout = 250"))
            connection.execute(JOINT, joint(mine, the_exit))
        assert told_by(refused.value) == ("55P03", "ProcessInterrupts")
        assert rows(db, the_exit) == []


@pytest.mark.parametrize("make", EXITS)
def test_an_exit_never_waits_behind_an_entry_left_open(
    db: PgTestDatabase, account: str, clock: FakeTime, make: Maker
) -> None:
    mine, the_exit = held_since(db, account, clock), make(db, account)
    before, proven = beaten_at(db, account), mine.proven_at()
    clock.sleep(5)
    with entry_left_open(db, account, mine), capture_logs() as logs:
        leave(journal(db, account, held=mine), the_exit)
        assert written(db, the_exit) == [(1, "SENDING")]  # l'entrée est encore ouverte
    assert (beaten_at(db, account), mine.proven_at(), mine.excluded()) == (before, proven, False)
    assert len([log for log in logs if log["event"] == "command_journal.exit_not_renewed"]) == 1


def test_an_entry_a_waiting_beat_and_an_exit_never_block_one_another(
    db: PgTestDatabase, account: str, clock: FakeTime
) -> None:
    """Le cas à trois : une entrée ouverte, un battement qui l'attend depuis un autre fil, puis la sortie. Celle-ci
    attendrait le battement, qui l'attendrait : 250 ms, et le passage s'écrit seul."""
    mine, the_exit = held_since(db, account, clock), closed(db, account)
    failures: list[BaseException] = []

    def beat() -> None:
        try:
            mine.heartbeat()
        except LeaseError as error:
            failures.append(error)

    thread = threading.Thread(target=beat)
    with entry_left_open(db, account, mine), capture_logs() as logs:
        thread.start()
        thread.join(0.5)
        assert thread.is_alive()  # il attend la fin de l'entrée
        leave(journal(db, account, held=mine), the_exit)
        assert written(db, the_exit) == [(1, "SENDING")]
        assert thread.is_alive()
    thread.join(30)
    assert not thread.is_alive() and failures == [] and not mine.excluded()
    assert len([log for log in logs if log["event"] == "command_journal.exit_not_renewed"]) == 1


def broker_with(mine: ConnectorLease, clock: FakeTime) -> tuple[Any, Mt5Broker, int]:
    broker = make_broker(connect=False)
    limiter = RateLimiter(policy(), monotonic=clock.monotonic, sleep=clock.sleep)
    adapter = Mt5Broker(
        SimulatedMt5(broker), demo_config(), limiter, trading_enabled=True, monotonic=clock.monotonic, lease=mine
    )
    adapter.connect(LOGIN, SERVER, PASSWORD)
    quote(broker, "1.10000", "1.10010")
    ticket = broker.inject_position(FX, Side.BUY, Decimal("0.05"), stop_loss=Decimal("1.09000"), magic=MAGIC)
    return broker, adapter, ticket


@pytest.mark.parametrize(
    ("row_held", "case"),
    [(False, (5.0, True)), (False, (25.0, True)), (True, (5.0, True)), (True, (25.0, False))],
    ids=["libre-recente", "libre-ancienne", "occupee-recente", "occupee-ancienne"],
)
def test_what_reaches_the_broker(
    db: PgTestDatabase, account: str, clock: FakeTime, row_held: bool, case: tuple[float, bool]
) -> None:
    """Le contrôle final juge la preuve : neuve si le départ l'a renouvelée, sinon celle d'avant."""
    age, sent = case
    mine, the_exit = held_since(db, account, clock), closed(db, account)
    broker, adapter, ticket = broker_with(mine, clock)
    position = next(p for p in broker.positions() if p.ticket == ticket)
    call = adapter.prepare_send(closing_request(ticket, BrokerOrderType.SELL, "0.05"), closing=position)
    mine.heartbeat()
    clock.sleep(age)
    the_journal = journal(db, account, held=mine)
    if row_held:
        with entry_left_open(db, account, mine):
            leave(the_journal, the_exit)
    else:
        leave(the_journal, the_exit)
    if sent:
        call()
    else:
        with pytest.raises(BrokerDisconnectedError, match="rien n'a été transmis"):
            call()
    assert (broker.send_count, broker.positions() == ()) == (int(sent), sent)


def test_the_short_limit_is_for_the_joint_statement_only(db: PgTestDatabase, account: str) -> None:
    """La ligne est prise en exclusivité : l'instruction commune attend 250 ms, le passage seul ses 2 s habituelles. La
    connexion garde ensuite son réglage."""
    mine, the_exit = lease(db, account), closed(db, account)
    shown = text("SELECT current_setting('lock_timeout')")
    with mine.engine.connect() as connection:
        usual = connection.execute(shown).scalar_one()
    the_journal = journal(db, account, held=mine)
    assert the_journal.status(the_exit.command_id) is S.PENDING
    with db.engine.begin() as other:
        other.execute(text("SELECT 1 FROM tia.connector_leases WHERE account_ref = :a FOR UPDATE"), {"a": account})
        begun = time.monotonic()
        with pytest.raises(CommandJournalError) as raised:
            the_journal.move(the_exit.command_id, S.PENDING, S.SENDING, "appel")
        waited = time.monotonic() - begun
    assert not isinstance(raised.value, CommandMoveRefusedError)
    assert waited >= 2.2
    assert (rows(db, the_exit), mine.excluded()) == ([], False)
    with mine.engine.connect() as connection:
        assert connection.execute(shown).scalar_one() == usual


# --- toute autre erreur : rien ne part --------------------------------------------------------------------------------


def test_a_statement_limit_opens_no_fallback(db: PgTestDatabase, account: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """La même ligne occupée, mais la durée de l'instruction tombe avant l'attente du verrou : ``57014``, pas
    ``55P03``. Le passage seul réussirait ; il ne s'essaie pas."""
    monkeypatch.setattr(module, "RENEWAL_LOCK_TIMEOUT", timedelta(seconds=20))
    mine, the_exit = lease(db, account), closed(db, account)
    proven = mine.proven_at()
    the_journal = PgCommandJournal(
        mine,
        clock=FixedClock(AT),
        settings=SETTINGS,
        clock_check=ClockCheck.UNQUALIFIED,
        lock_timeout=timedelta(seconds=20),
        statement_timeout=timedelta(seconds=1),
    )
    with (
        entry_left_open(db, account, mine),
        statements(mine.engine) as seen,
        pytest.raises(CommandJournalError) as raised,
    ):
        leave(the_journal, the_exit)
    cause = raised.value.__cause__
    assert isinstance(cause, DBAPIError) and getattr(cause.orig, "sqlstate", None) == "57014"
    assert len(seen) == 1 and BEAT in seen[0]
    assert (rows(db, the_exit), mine.proven_at(), mine.excluded()) == ([], proven, False)


def cutting(db: PgTestDatabase, times: int, *, after_commit: bool) -> Callable[[Any], None]:
    """Coupe la liaison pendant les ``times`` premières validations, avant ou après que l'écriture a tenu."""
    cuts: list[int] = []

    def cut(connection: Any) -> None:
        if len(cuts) >= times:
            return
        driver = connection.connection.dbapi_connection
        cuts.append(driver.info.backend_pid)
        if after_commit:
            driver.commit()
        with db.engine.begin() as admin:
            admin.execute(text("SELECT pg_terminate_backend(:p)"), {"p": cuts[-1]})
        connection.execute(text("SELECT 1"))  # la réponse se perd

    return cut


@pytest.mark.parametrize("after_commit", [False, True], ids=["jamais-ecrit", "ecrit-sans-reponse"])
def test_an_answer_lost_each_time_gives_no_proof(
    db: PgTestDatabase, account: str, clock: FakeTime, after_commit: bool
) -> None:
    mine, the_exit = held_since(db, account, clock), closed(db, account)
    the_journal, proven = journal(db, account, held=mine), mine.proven_at()
    clock.sleep(5)
    assert the_journal.status(the_exit.command_id) is S.PENDING
    cut = cutting(db, SETTINGS.move_attempts, after_commit=after_commit)
    event.listen(mine.engine, "commit", cut)
    try:
        with statements(mine.engine) as seen, pytest.raises(CommandJournalError):
            the_journal.move(the_exit.command_id, S.PENDING, S.SENDING, "appel")
    finally:
        event.remove(mine.engine, "commit", cut)
    assert len(seen) == SETTINGS.move_attempts and all(BEAT in statement for statement in seen)
    assert (mine.proven_at(), mine.excluded()) == (proven, False)
    assert written(db, the_exit) == ([(1, "SENDING")] if after_commit else [])


def test_a_lost_answer_confirmed_by_the_next_call_writes_once_and_proves(
    db: PgTestDatabase, account: str, clock: FakeTime
) -> None:
    mine, the_exit = held_since(db, account, clock), closed(db, account)
    the_journal = journal(db, account, held=mine)
    assert the_journal.status(the_exit.command_id) is S.PENDING
    clock.sleep(5)
    cut = cutting(db, 1, after_commit=True)
    event.listen(mine.engine, "commit", cut)
    try:
        the_journal.move(the_exit.command_id, S.PENDING, S.SENDING, "appel")
    finally:
        event.remove(mine.engine, "commit", cut)
    assert written(db, the_exit) == [(1, "SENDING")]
    assert mine.proven_at() == clock.monotonic()


@pytest.mark.parametrize("held_first", [False, True], ids=["occupee-apres", "occupee-avant"])
def test_a_lost_answer_and_a_held_row_let_nothing_leave(
    db: PgTestDatabase, account: str, clock: FakeTime, held_first: bool
) -> None:
    """« occupee-apres » : la réponse du départ renouvelé se perd, puis la ligne est prise. « occupee-avant » : la ligne
    est prise, et c'est la réponse du passage seul qui se perd. Le passage a tenu ; rien ne part, et l'alerte le dit."""
    mine, the_exit = held_since(db, account, clock), closed(db, account)
    the_journal, proven = journal(db, account, held=mine), mine.proven_at()
    clock.sleep(5)
    assert the_journal.status(the_exit.command_id) is S.PENDING
    cut = cutting(db, 1, after_commit=True)
    shared = text("SELECT 1 FROM tia.connector_leases WHERE account_ref = :a FOR SHARE")  # comme une entrée ouverte
    with db.engine.connect() as holder:
        transaction = holder.begin()

        def lose(during: Any) -> None:
            try:
                cut(during)
            finally:
                holder.execute(shared, {"a": account})  # sans effet si elle la tient déjà

        if held_first:
            holder.execute(shared, {"a": account})
        event.listen(mine.engine, "commit", lose)
        try:
            with statements(mine.engine) as seen, capture_logs() as logs, pytest.raises(CommandJournalError) as raised:
                the_journal.move(the_exit.command_id, S.PENDING, S.SENDING, "appel")
        finally:
            event.remove(mine.engine, "commit", lose)
            transaction.rollback()
    assert [BEAT in sql for sql in seen] == ([True, False, True] if held_first else [True, True])
    assert told_by(raised.value.__cause__) == ("55P03", "ProcessInterrupts")
    assert written(db, the_exit) == [(1, "SENDING")]
    assert (mine.proven_at(), mine.excluded()) == (proven, False)
    assert [log["event"] for log in logs if log["log_level"] == "critical"] == ["command_journal.write_unconfirmed"]


# --- au même moment : un successeur, une réservation, un battement ----------------------------------------------------


@pytest.mark.parametrize("renewed", [True, False], ids=["renouvele", "passage-seul"])
def test_a_successor_waiting_during_the_departure(db: PgTestDatabase, account: str, renewed: bool) -> None:
    """Le bail se tait depuis plus de 30 s quand le successeur arrive, mais le départ est encore en cours d'écriture. Il
    attend, puis lit le battement renouvelé : refusé. Sans renouvellement, il prend le bail."""
    mine, the_exit = lease(db, account), closed(db, account)
    successor = ConnectorLease(db.as_role("tia_exec"), f"term-{account}", account, uuid.uuid4())
    outcome: list[object] = []

    def take() -> None:
        try:
            outcome.append(successor.acquire())
        except LeaseError:
            outcome.append("refusé")

    age_heartbeat(db, account, 27)
    thread = threading.Thread(target=take)
    with mine.engine.connect() as connection:
        transaction = connection.begin()
        if renewed:
            connection.execute(JOINT, joint(mine, the_exit))
        else:
            connection.execute(CALL, parameters(mine, the_exit))
        time.sleep(3.5)
        thread.start()
        thread.join(0.5)
        assert outcome == []  # il attend la fin du départ
        transaction.commit()
        thread.join(30)
    first = mine.token()
    assert outcome == (["refusé"] if renewed else [first + 1])
    assert lease_row(db, account).generation == (first if renewed else first + 1)
    assert not successor.excluded()


def reserved(db: PgTestDatabase, account: str, mine: ConnectorLease) -> tuple[PgSharedBudget, dict[str, int]]:
    key = f"terminal:term-{account}:HISTORY"
    sync_ceilings(db.as_role("tia_ops"), {key: (100, 60)}, config_sha256="a" * 64)
    return PgSharedBudget(mine, "vps-1"), {key: 0}


def test_a_reservation_waits_for_the_departure_then_passes(db: PgTestDatabase, account: str) -> None:
    mine, the_exit = lease(db, account), closed(db, account)
    budget, keys = reserved(db, account, mine)
    waits: list[float] = []
    thread = threading.Thread(target=lambda: waits.append(budget.reserve(keys, AT)))
    with mine.engine.connect() as connection:
        transaction = connection.begin()
        connection.execute(JOINT, joint(mine, the_exit))
        thread.start()
        thread.join(0.5)
        assert waits == []
        transaction.commit()
        thread.join(30)
    assert waits == [0.0]
    assert written(db, the_exit) == [(1, "SENDING")]


def test_a_departure_never_waits_for_a_reservation_left_open(db: PgTestDatabase, account: str) -> None:
    mine, the_exit = lease(db, account), closed(db, account)
    _, keys = reserved(db, account, mine)
    with mine.engine.connect() as connection:
        transaction = connection.begin()
        connection.execute(
            text("SELECT tia.reserve_broker_budget(:k, 'vps-1', :t, :a, :p, :g, :at)"),
            {
                "k": list(keys),
                "t": mine.terminal_ref,
                "a": account,
                "p": mine.process_id,
                "g": mine.token(),
                "at": AT,
            },
        )
        leave(journal(db, account, held=mine), the_exit)
        assert written(db, the_exit) == [(1, "SENDING")]
        transaction.commit()


def test_departures_and_beats_at_once_never_block_each_other(db: PgTestDatabase, account: str) -> None:
    """Le signe de vie peut venir d'un autre fil. Une instruction qui prend d'abord la ligne en partage, puis l'écrit,
    pourrait s'interbloquer avec lui : ici, jamais."""
    mine = lease(db, account)
    exits = [closed(db, account) for _ in range(20)]
    stop, failures = threading.Event(), list[BaseException]()

    def beat() -> None:
        while not stop.is_set():
            try:
                mine.heartbeat()
            except LeaseError as error:
                failures.append(error)
                return

    threads = [threading.Thread(target=beat) for _ in range(2)]
    for thread in threads:
        thread.start()
    try:
        for the_exit in exits:
            leave(journal(db, account, held=mine), the_exit)
    finally:
        stop.set()
        for thread in threads:
            thread.join(30)
    assert failures == [] and not mine.excluded()
    assert all(written(db, the_exit) == [(1, "SENDING")] for the_exit in exits)


def test_the_same_departure_asked_twice_at_once_is_written_once(db: PgTestDatabase, account: str) -> None:
    """La passerelle n'a qu'un fil ; si deux demandaient la même sortie, une seule l'écrirait."""
    mine, the_exit = lease(db, account), closed(db, account)
    gate, outcomes = threading.Barrier(4), list[str]()

    def ask() -> None:
        the_journal = journal(db, account, held=mine)
        assert the_journal.status(the_exit.command_id) is S.PENDING
        gate.wait(30)
        try:
            the_journal.move(the_exit.command_id, S.PENDING, S.SENDING, "appel")
            outcomes.append("écrit")
        except CommandJournalError:
            outcomes.append("rien")

    threads = [threading.Thread(target=ask) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert sorted(outcomes) == ["rien", "rien", "rien", "écrit"]
    assert written(db, the_exit) == [(1, "SENDING")]


def test_the_service_role_may_run_the_joint_statement_and_nothing_more(db: PgTestDatabase, account: str) -> None:
    """Les deux fonctions existent déjà et ``tia_exec`` a déjà le droit de les appeler ; il n'écrit toujours pas la
    ligne du bail lui-même."""
    mine = lease(db, account)
    with pytest.raises(DBAPIError) as refused, mine.engine.begin() as connection:
        connection.execute(
            text("UPDATE tia.connector_leases SET heartbeat_at = clock_timestamp() WHERE account_ref = :a"),
            {"a": account},
        )
    assert sqlstate(refused) == "42501"
    with pytest.raises(DBAPIError) as unknown, mine.engine.begin() as connection:
        connection.execute(JOINT, joint(mine, closed(db, account), command_id=uuid7()))
    assert sqlstate(unknown) == r.COMMAND_JOURNAL_REFUSALS[MoveRefusal.UNKNOWN_COMMAND.value]
