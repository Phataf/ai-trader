"""La durée des écritures de ``tia_control`` pendant une fermeture, sur un vrai serveur. CI seulement.

La base coupe une transaction de ``tia_control`` restée 60 secondes sans instruction (``LONGEST_IDLE``). Une fermeture
se signe dans une telle transaction, et relit d'abord toutes les fermetures déjà signées pour sa position : il y en a
une de plus à chaque échec. Aucune fermeture ne doit être coupée par cette limite.

- **La mesure** : la durée de chaque transaction de ``tia_control``, son plus long temps sans instruction et sa plus
  longue instruction, écrits au journal de la CI. Ce sont les durées de ce serveur, ni celles du poste, ni une mesure
  XM. Trois nombres grandissent, **chacun à part** : les refus répétés de la position (zéro, soixante, six cents), les
  commandes du compte pour d'autres positions, et les positions ouvertes. Lues en une fois, les fermetures ont dix
  secondes à elles toutes : au-delà, chaque essai serait refusé. Le remède recule ce seuil, il ne le supprime pas.
- **La règle, sans durée** : pendant qu'une fermeture se signe, rien ne se demande à la base sur une autre connexion.
- **La base lente** : même quand chaque lecture du journal traîne, la limite ne coupe pas la signature.
- **L'issue inconnue** : lue avec les autres, elle interdit toute nouvelle fermeture, même après un redémarrage.
"""

from __future__ import annotations

import sys
import time
import uuid
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Connection, Engine, create_engine, event, text

from tests.integration.pg_command_journal_support import AT, closed, journal, lease
from tests.integration.test_pg_issuance import AUDIT_STREAM
from tests.pg_support import PgTestDatabase
from tests.unit.test_control_commands import BINDING, RING, SETTINGS
from tests.unit.test_control_exit_issuance import held, request, spec
from traderia.control.exit_book import ExitBook
from traderia.control.exit_issuance import ExitIssuer, ExitRefusal, ExitRefusedError
from traderia.control.exit_store_pg import PgExitDutyStore
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus, ManagementAction, ManagementReason
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.runtime.command_journal import CommandOutcomeReader
from traderia.storage.audit import AuditLog
from traderia.storage.db.command_journal import CommandState, PgCommandStates
from traderia.storage.db.simulation import LONGEST_IDLE, LONGEST_WAITS
from traderia.storage.db.streams import PgChainedStream

pytestmark = pytest.mark.integration

CONTROL = "tia_control"
LIMIT = LONGEST_IDLE[CONTROL].total_seconds()
STATEMENT = LONGEST_WAITS["statement_timeout"].total_seconds()
LATER = AT + timedelta(hours=2)  # après le plus long délai entre deux essais
REASON = ManagementReason.RISK_ENGINE
OTHER = 7  # une autre position : ``ticket`` rend toujours plus de mille


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def account() -> str:
    return f"sim-{uuid.uuid4().hex[:12]}"


@pytest.fixture
def ticket() -> int:
    return uuid.uuid4().int % (1 << 40) + 1_000


def as_control(db: PgTestDatabase, idle: timedelta) -> Engine:
    """``tia_control``, avec cette limite d'inactivité demandée à la connexion, comme en service."""
    options = f"-c idle_in_transaction_session_timeout={idle // timedelta(milliseconds=1)}"
    engine = create_engine(db.url().update_query_dict({"options": options}), hide_parameters=True, pool_pre_ping=True)

    @event.listens_for(engine, "connect")
    def _set_role(dbapi_connection: Any, _record: Any) -> None:
        with dbapi_connection.cursor() as cursor:
            cursor.execute(f"SET ROLE {CONTROL}")
        dbapi_connection.commit()

    return engine


@dataclass(slots=True)
class Opened:
    """Une transaction : ses instructions, chacune avec son début et sa fin. Le pilote ne l'ouvre qu'à la première."""

    connection: int
    begun: float
    statements: list[tuple[str, float]] = field(default_factory=list)
    ends: list[float] = field(default_factory=list)
    closed: float = 0.0

    @property
    def signs(self) -> bool:
        return any("INSERT INTO tia.management_commands" in sql for sql, _ in self.statements)

    def lasted(self) -> float:
        return self.closed - self.statements[0][1] if self.statements else 0.0

    def idle(self) -> float:
        """Le plus long temps sans instruction, de la fin de l'une au début de la suivante, ou à la validation."""
        starts = [*(at for _, at in self.statements[1:]), self.closed]
        return max((start - end for end, start in zip(self.ends, starts, strict=True)), default=0.0)

    def slowest(self) -> float:
        """Sa plus longue instruction."""
        return max((end - at for end, (_, at) in zip(self.ends, self.statements, strict=True)), default=0.0)


class Watch:
    """Chaque transaction d'un moteur, notée par ses propres événements."""

    def __init__(self, engine: Engine) -> None:
        self.done: list[Opened] = []
        self._open: dict[int, Opened] = {}
        event.listen(engine, "begin", self._begin)
        event.listen(engine, "before_cursor_execute", self._before)
        event.listen(engine, "after_cursor_execute", self._after)
        event.listen(engine, "commit", self._close)
        event.listen(engine, "rollback", self._close)

    def _begin(self, connection: Connection) -> None:
        self._open[id(connection)] = Opened(connection=id(connection), begun=time.monotonic())

    def _before(self, connection: Connection, _cursor: Any, statement: str, *_rest: Any) -> None:
        if id(connection) in self._open:
            self._open[id(connection)].statements.append((statement, time.monotonic()))

    def _after(self, connection: Connection, *_rest: Any) -> None:
        if id(connection) in self._open:
            self._open[id(connection)].ends.append(time.monotonic())

    def _close(self, connection: Connection) -> None:
        found = self._open.pop(id(connection), None)
        if found is not None:
            found.closed = time.monotonic()
            self.done.append(found)

    def signings(self) -> list[Opened]:
        return [one for one in self.done if one.signs]

    def signing(self) -> Opened:
        [found] = self.signings()
        return found

    def meanwhile(self, one: Opened) -> list[str]:
        """Ce qui s'est demandé sur une autre connexion pendant cette transaction."""
        others = (other for other in self.done if other is not one)
        return [sql for other in others for sql, at in other.statements if one.begun <= at <= one.closed]


def refused(db: PgTestDatabase, account: str, count: int, *tickets: int) -> UUID | None:
    """Des fermetures déjà signées, autant pour chacune de ces positions, toutes refusées avant leur départ. Rend la
    dernière."""
    held_lease = lease(db, account)
    written = journal(db, account, held=held_lease)
    last: UUID | None = None
    for ticket in tickets:
        for _ in range(count):
            held_lease.heartbeat()  # muet trente secondes, ce bail ne noterait plus rien
            command = closed(db, account, position_ticket=ticket)
            written.through(command, CommandStatus.REJECTED)
            last = command.command_id
    return last


COPIES = text("""
WITH made AS (SELECT gen_random_uuid() AS id FROM generate_series(1, :count)),
known AS (
    INSERT INTO tia.commands (command_id, kind, comment) SELECT id, 'management', id::text FROM made
),
signed AS (
    INSERT INTO tia.management_commands (command_id, reason, action, account_ref, mode, symbol, comment, created_at,
        expires_at, key_id, payload, payload_sha256)
    SELECT made.id, m.reason, m.action, m.account_ref, m.mode, m.symbol, made.id::text, m.created_at,
        m.expires_at, m.key_id, m.payload, m.payload_sha256
    FROM made CROSS JOIN tia.management_commands AS m WHERE m.command_id = :model
),
moved AS (
    INSERT INTO tia.command_transitions (command_id, seq, transition_id, account_ref, before_status, after_status,
        reason, noted_at, process_id, generation, data_origin)
    SELECT made.id, t.seq, gen_random_uuid(), t.account_ref, t.before_status, t.after_status,
        t.reason, t.noted_at, t.process_id, t.generation, t.data_origin
    FROM made CROSS JOIN tia.command_transitions AS t WHERE t.command_id = :model
)
INSERT INTO tia.command_journal_heads (command_id, account_ref, last_seq)
SELECT made.id, h.account_ref, h.last_seq
FROM made CROSS JOIN tia.command_journal_heads AS h WHERE h.command_id = :model
""")


def filled(db: PgTestDatabase, account: str, count: int) -> None:
    """Le compte a déjà signé ``count`` fermetures pour une autre position. Copiées d'une seule par l'administrateur :
    elles ne servent qu'au volume, la signature ne les relit jamais une à une."""
    model = refused(db, account, 1, OTHER)
    with db.engine.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        connection.execute(COPIES, {"count": count, "model": model})
        connection.execute(text("ANALYZE tia.management_commands, tia.command_transitions, tia.command_journal_heads"))


def close(
    engine: Engine,
    account: str,
    ticket: int,
    states: PgCommandStates | None = None,
    *,
    others: Iterable[int] = (),
    now: datetime = LATER,
) -> ManagementCommand:
    """Une fermeture entière, comme le service : décidée au carnet, signée, notée, puis auditée. ``others`` : les autres
    positions ouvertes, lues avec elle."""
    clock = FixedClock(now)
    book = ExitBook.load(PgExitDutyStore(engine))
    book.decide(account, ticket, REASON, now=now)
    signer = ExitIssuer(
        engine,
        audit=AuditLog(PgChainedStream(engine, "audit_events", AUDIT_STREAM), clock, actor="control"),
        book=book,
        read=CommandOutcomeReader(states or PgCommandStates(engine), clock=clock, sweep_period=timedelta(minutes=1)),
        keyring=RING,
        binding=replace(BINDING, account_ref=account),
        settings=SETTINGS,
    )
    return signer.issue(
        request(REASON, ManagementAction.CLOSE, account_ref=account, position_ticket=ticket),
        positions=tuple(held(ticket=one) for one in (ticket, *others)),
        orders=(),
        spec=spec(),
        positions_as_of=now,
        now=now,
    )


def told(watch: Watch, capsys: pytest.CaptureFixture[str], **varied: int) -> None:
    """Écrit la mesure au journal de la CI, puis exige une marge devant les deux limites de la base."""
    signing = watch.signings()
    longest, idle = max(one.lasted() for one in watch.done), max(one.idle() for one in watch.done)
    slowest = max(one.slowest() for one in watch.done)
    with capsys.disabled():
        sys.stdout.write(
            f"\nFERMETURE | {' | '.join(f'{name}={value}' for name, value in varied.items())}"
            f" | signatures={len(signing)} | transactions={len(watch.done)}"
            f" | signature_s={max(one.lasted() for one in signing):.3f}"
            f" | signature_sans_instruction_s={max(one.idle() for one in signing):.3f}"
            f" | plus_longue_s={longest:.3f} | plus_long_sans_instruction_s={idle:.3f} | limite_s={LIMIT:.0f}"
            f" | plus_longue_instruction_s={slowest:.3f} | limite_instruction_s={STATEMENT:.0f}\n"
        )
    assert idle < LIMIT / 10 and slowest < STATEMENT / 2


@pytest.mark.parametrize("earlier", [0, 60, 600])
def test_how_long_control_writes_during_a_close(
    db: PgTestDatabase, account: str, ticket: int, earlier: int, capsys: pytest.CaptureFixture[str]
) -> None:
    refused(db, account, earlier, ticket)
    engine = as_control(db, LONGEST_IDLE[CONTROL])
    watch = Watch(engine)
    try:
        close(engine, account, ticket)
    finally:
        engine.dispose()
    told(watch, capsys, refus_de_la_position=earlier)


@pytest.mark.parametrize("volume", [1_000, 10_000, 50_000])
def test_how_long_a_close_takes_when_the_account_has_signed_many_commands(
    db: PgTestDatabase, account: str, ticket: int, volume: int, capsys: pytest.CaptureFixture[str]
) -> None:
    """La recherche des fermetures d'une position parcourt les commandes du compte : son temps suit leur nombre."""
    filled(db, account, volume)
    engine = as_control(db, LONGEST_IDLE[CONTROL])
    watch = Watch(engine)
    try:
        close(engine, account, ticket)
    finally:
        engine.dispose()
    told(watch, capsys, commandes_du_compte=volume)


@pytest.mark.parametrize("held_together", [1, 10, 50])
def test_how_long_each_close_takes_when_many_positions_are_open(
    db: PgTestDatabase, account: str, ticket: int, held_together: int, capsys: pytest.CaptureFixture[str]
) -> None:
    """Chaque position a déjà douze refus, et toutes se ferment l'une après l'autre. La plus lente est écrite."""
    tickets = tuple(range(ticket, ticket + held_together))
    refused(db, account, 12, *tickets)
    engine = as_control(db, LONGEST_IDLE[CONTROL])
    watch = Watch(engine)
    try:
        for one in tickets:
            close(engine, account, one, others=(other for other in tickets if other != one))
    finally:
        engine.dispose()
    assert len(watch.signings()) == held_together
    told(watch, capsys, positions_ouvertes=held_together)


@pytest.mark.parametrize("earlier", [0, 1, 12])
def test_nothing_is_asked_elsewhere_while_a_close_is_signed(
    db: PgTestDatabase, account: str, ticket: int, earlier: int
) -> None:
    refused(db, account, earlier, ticket)
    engine = as_control(db, LONGEST_IDLE[CONTROL])
    watch = Watch(engine)
    try:
        close(engine, account, ticket)
    finally:
        engine.dispose()
    assert watch.meanwhile(watch.signing()) == []


class SlowStates(PgCommandStates):
    """Le journal des commandes, dont chaque lecture traîne dans la base."""

    PAUSE = text("SELECT pg_sleep(0.2)")

    def __init__(self, engine: Engine) -> None:
        super().__init__(engine)
        self._slow = engine

    def states_of(
        self, command_ids: Iterable[UUID], *, connection: Connection | None = None
    ) -> Mapping[UUID, CommandState]:
        if connection is None:
            with self._slow.begin() as own:
                own.execute(self.PAUSE)
        else:
            connection.execute(self.PAUSE)
        return super().states_of(command_ids, connection=connection)


def test_a_slow_journal_never_cuts_a_close(db: PgTestDatabase, account: str, ticket: int) -> None:
    """Lues une par une, douze lectures de 0,2 seconde dureraient 2,4 fois la limite d'une seconde demandée ici : la
    signature serait coupée. En service, il en faudrait trois cents pour atteindre, une seule fois, les soixante
    secondes : cet essai est plus sévère, pas à la même échelle."""
    refused(db, account, 12, ticket)
    engine = as_control(db, timedelta(seconds=1))
    try:
        command = close(engine, account, ticket, SlowStates(engine))
    finally:
        engine.dispose()
    assert command.position_ticket == ticket


SIGNED_CLOSES = text("SELECT count(*) FROM tia.management_commands WHERE account_ref = :account")


@pytest.mark.parametrize("place", [0, 5, 11])
def test_an_unknown_outcome_read_with_the_others_still_refuses_after_a_restart(
    db: PgTestDatabase, account: str, ticket: int, place: int
) -> None:
    """Douze fermetures écrites au journal, dont une sans issue. Le programme repart deux fois, sans aucune mémoire :
    moteur, carnet et lecteur neufs. Il ne signe rien, même un jour plus tard."""
    written = journal(db, account)
    for index in range(12):
        states = (CommandStatus.SENDING, CommandStatus.UNKNOWN) if index == place else (CommandStatus.REJECTED,)
        written.through(closed(db, account, position_ticket=ticket), *states)
    for now in (LATER, LATER + timedelta(days=1)):
        engine = as_control(db, LONGEST_IDLE[CONTROL])
        watch = Watch(engine)
        try:
            with pytest.raises(ExitRefusedError) as held_back:
                close(engine, account, ticket, now=now)
        finally:
            engine.dispose()
        assert held_back.value.code is ExitRefusal.PREVIOUS_UNSETTLED
        assert watch.signings() == []
    with db.engine.connect() as connection:
        assert connection.execute(SIGNED_CLOSES, {"account": account}).scalar_one() == 12
