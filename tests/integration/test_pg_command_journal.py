"""Journal durable des commandes sur PostgreSQL (jalon 1.7.3, migration 0018) : ce que la base prouve et qu'un double en
mémoire ne peut pas prouver. Écritures ici ; relectures, intégralité et droits dans
``test_pg_command_journal_reads.py``.

- **Continuité** : un seul écrivain passe par état ; une écriture annulée ne laisse aucun trou.
- **Écriture retentée** : le même identifiant rend le même numéro, même si la liaison tombe pendant la validation.
- **Bail et échéance au point d'envoi** : ancienne génération, battement périmé, échéance atteinte, horloge reculée.
- **Journal incertain** : tant qu'une commande du compte est en cours d'envoi ou d'issue inconnue, aucune entrée ne
  part, y compris après un redémarrage ; une sortie ne lit jamais cette règle.
- **Balayage** : une commande échue devient ``EXPIRED`` et ne part plus, même si l'horloge recule.

Un compte neuf par test : la base est commune au module.
"""

from __future__ import annotations

import re
import threading
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError
from structlog.testing import capture_logs

from tests.factories import NOW
from tests.integration.pg_command_journal_support import (
    AT,
    CALL,
    EXITS,
    EXPIRY,
    KINDS,
    Maker,
    age_heartbeat,
    closed,
    journal,
    lease,
    moved_stop,
    ordered,
    parameters,
    refused_move,
    refused_send,
    rows,
    written,
)
from tests.pg_support import PgTestDatabase
from traderia.core.contracts import OrderCommand
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.dispatch import TRANSITIONS
from traderia.runtime.command_journal import CommandOutcomeReader
from traderia.storage.db import roles as r
from traderia.storage.db.command_journal import (
    CommandJournalError,
    CommandMoveRefusedError,
    MoveRefusal,
    PgCommandStates,
)

pytestmark = pytest.mark.integration

S = CommandStatus
DOUBTS = [(S.SENDING,), (S.SENDING, S.UNKNOWN)]


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def account() -> str:
    return f"sim-{uuid.uuid4().hex[:12]}"


def terminate(db: PgTestDatabase, pid: int) -> None:
    with db.engine.begin() as admin:
        admin.execute(text("SELECT pg_terminate_backend(:p)"), {"p": pid})


# --- états et passages ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("make", KINDS)
def test_a_command_starts_pending_and_an_unknown_one_has_no_state(
    db: PgTestDatabase, account: str, make: Maker
) -> None:
    the_journal = journal(db, account)
    assert the_journal.status(make(db, account).command_id) is S.PENDING
    assert the_journal.status(uuid7()) is None


def test_the_base_admits_exactly_the_transitions_of_the_gateway(db: PgTestDatabase) -> None:
    """La contrainte SQL et ``TRANSITIONS`` disent la même chose : aucune des deux ne dérive seule."""
    with db.engine.connect() as connection:
        definition = connection.execute(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid = 'tia.command_transitions'::regclass AND conname = 'command_transitions_couples'"
            )
        ).scalar_one()
    admitted = set(re.findall(r"([A-Z_]+)>([A-Z_]+)", definition))
    assert admitted == {(before.value, after.value) for before, targets in TRANSITIONS.items() for after in targets}


def test_every_step_is_kept_with_its_author_its_instant_and_its_reason(db: PgTestDatabase, account: str) -> None:
    held = lease(db, account)
    the_journal = journal(db, account, held=held)
    order = ordered(db, account)
    the_journal.move(order.command_id, S.PENDING, S.SENDING, "appel au terminal")
    the_journal.move(order.command_id, S.SENDING, S.UNKNOWN, "réponse perdue")
    first, second = rows(db, order)
    assert (first.seq, first.prev_seq, first.before_status, first.after_status) == (1, None, "PENDING", "SENDING")
    assert (second.seq, second.prev_seq, second.after_status, second.reason) == (2, 1, "UNKNOWN", "réponse perdue")
    assert {(row.process_id, row.generation) for row in (first, second)} == {(held.process_id, held.token())}
    assert {(row.account_ref, row.data_origin, row.noted_at) for row in (first, second)} == {(account, "SIMULATED", AT)}
    assert the_journal.status(order.command_id) is S.UNKNOWN


def test_a_move_from_a_state_that_has_changed_is_refused(db: PgTestDatabase, account: str) -> None:
    the_journal, order = journal(db, account), ordered(db, account)
    the_journal.through(order, S.SENDING, S.FILLED)
    for before, after in ((S.PENDING, S.SENDING), (S.SENDING, S.UNKNOWN), (S.UNKNOWN, S.FILLED)):
        assert refused_move(the_journal, order.command_id, before, after) is MoveRefusal.STATE_CHANGED
    assert the_journal.status(order.command_id) is S.FILLED


def test_a_command_the_base_does_not_know_is_refused(db: PgTestDatabase, account: str) -> None:
    refusal = refused_move(journal(db, account), uuid7(), S.PENDING, S.SENDING)
    assert refusal is MoveRefusal.UNKNOWN_COMMAND


def test_of_simultaneous_writers_only_one_passes(db: PgTestDatabase, account: str) -> None:
    held, close = lease(db, account), closed(db, account)
    outcomes: list[str] = []
    gate = threading.Barrier(6)

    def write() -> None:
        mine = journal(db, account, held=held)
        gate.wait(30)
        try:
            mine.move(close.command_id, S.PENDING, S.SENDING, "appel")
            outcomes.append("écrit")
        except CommandMoveRefusedError as error:
            outcomes.append(error.refusal.value)

    threads = [threading.Thread(target=write) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert sorted(outcomes) == sorted(["écrit", *[MoveRefusal.STATE_CHANGED.value] * 5])
    assert written(db, close) == [(1, "SENDING")]


def test_a_rolled_back_write_leaves_no_hole(db: PgTestDatabase, account: str) -> None:
    held, close = lease(db, account), closed(db, account)
    with db.as_role("tia_exec").connect() as connection:
        transaction = connection.begin()
        assert connection.execute(CALL, parameters(held, close)).one().moved_seq == 1
        transaction.rollback()
    the_journal = journal(db, account, held=held)
    assert the_journal.status(close.command_id) is S.PENDING
    the_journal.through(close, S.SENDING, S.FILLED)
    assert written(db, close) == [(1, "SENDING"), (2, "FILLED")]


@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_the_function_runs_in_read_committed_only(db: PgTestDatabase, account: str, level: str) -> None:
    held, close = lease(db, account), closed(db, account)
    with pytest.raises(DBAPIError), db.as_role("tia_exec").begin() as connection:
        connection.execute(text(f"SET TRANSACTION ISOLATION LEVEL {level}"))
        connection.execute(CALL, parameters(held, close))
    assert rows(db, close) == []


# --- écriture retentée ------------------------------------------------------------------------------------------------


def test_the_same_identifier_gives_the_same_number_and_no_second_row(db: PgTestDatabase, account: str) -> None:
    held, close = lease(db, account), closed(db, account)
    call = parameters(held, close)
    seen = set()
    for _ in range(3):
        with db.as_role("tia_exec").begin() as connection:
            row = connection.execute(CALL, call).one()
            seen.add((row.moved_seq, row.moved_recorded_at))
    assert len(seen) == 1
    assert written(db, close) == [(1, "SENDING")]


@pytest.mark.parametrize("over", [{"reason": "autre"}, {"after": "REJECTED"}, {"noted_at": AT + timedelta(seconds=1)}])
def test_the_same_identifier_with_another_content_is_refused(
    db: PgTestDatabase, account: str, over: dict[str, Any]
) -> None:
    held, close = lease(db, account), closed(db, account)
    call = parameters(held, close)
    with db.as_role("tia_exec").begin() as connection:
        connection.execute(CALL, call)
    with pytest.raises(DBAPIError) as raised, db.as_role("tia_exec").begin() as connection:
        connection.execute(CALL, {**call, **over})
    state = getattr(raised.value.orig, "sqlstate", None)
    assert state == r.COMMAND_JOURNAL_REFUSALS[MoveRefusal.TRANSITION_REUSED.value]
    assert written(db, close) == [(1, "SENDING")]


@pytest.mark.parametrize("make", KINDS)
def test_a_connection_cut_while_committing_writes_once(db: PgTestDatabase, account: str, make: Maker) -> None:
    """La liaison tombe quand le client valide : il ne sait pas si l'écriture a tenu. Le rappel avec le même identifiant
    rend le numéro déjà donné, ou l'écrit s'il manquait ; jamais deux lignes, jamais un second passage."""
    held, the_command = lease(db, account), make(db, account)
    engine = db.as_role("tia_exec")
    cuts: list[int] = []

    def cut(connection: Any) -> None:
        if not cuts:
            cuts.append(connection.connection.dbapi_connection.info.backend_pid)
            terminate(db, cuts[0])

    event.listen(engine, "commit", cut)
    try:
        journal(db, account, held=held).move(the_command.command_id, S.PENDING, S.SENDING, "appel")
    finally:
        event.remove(engine, "commit", cut)
    assert len(cuts) == 1
    assert written(db, the_command) == [(1, "SENDING")]


@pytest.mark.parametrize("make", KINDS)
def test_two_calls_with_the_same_identifier_at_once_give_the_same_number(
    db: PgTestDatabase, account: str, make: Maker
) -> None:
    """La première transaction n'est pas encore validée quand le rappel arrive : il l'attend, puis rend son numéro."""
    held, the_command = lease(db, account), make(db, account)
    call, second = parameters(held, the_command), list[int]()

    def again() -> None:
        with db.as_role("tia_exec").begin() as connection:
            second.append(connection.execute(CALL, call).one().moved_seq)

    with db.as_role("tia_exec").connect() as connection:
        transaction = connection.begin()
        first = connection.execute(CALL, call).one().moved_seq
        thread = threading.Thread(target=again)
        thread.start()
        thread.join(0.5)
        assert second == []  # il attend
        transaction.commit()
        thread.join(30)
    assert second == [first] == [1]
    assert written(db, the_command) == [(1, "SENDING")]


def test_a_lock_held_too_long_refuses_the_write_in_bounded_time(db: PgTestDatabase, account: str) -> None:
    """Le délai borne l'attente de celui qui écrit, jamais la durée de détention de l'autre."""
    held, order, other = lease(db, account), ordered(db, account), ordered(db, account)
    with db.as_role("tia_exec").connect() as connection:
        transaction = connection.begin()
        connection.execute(CALL, parameters(held, other))
        with pytest.raises(CommandJournalError) as raised:
            journal(db, account, held=held).move(order.command_id, S.PENDING, S.SENDING, "appel")
        transaction.rollback()
    assert not isinstance(raised.value, CommandMoveRefusedError)
    assert rows(db, order) == []


# --- bail au point d'envoi --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("make", KINDS)
def test_a_former_generation_writes_nothing(db: PgTestDatabase, account: str, make: Maker) -> None:
    former = lease(db, account)
    old, the_command = journal(db, account, held=former), make(db, account)
    age_heartbeat(db, account)
    taken = lease(db, account)
    assert taken.token() == former.token() + 1
    for after in (S.SENDING, S.CANCELLED):
        assert refused_move(old, the_command.command_id, S.PENDING, after) is MoveRefusal.LEASE_NOT_HELD
    assert rows(db, the_command) == []


@pytest.mark.parametrize("make", KINDS)
def test_a_stale_heartbeat_refuses_to_send(db: PgTestDatabase, account: str, make: Maker) -> None:
    the_journal, the_command = journal(db, account), make(db, account)
    age_heartbeat(db, account)
    assert refused_send(the_journal, the_command) is MoveRefusal.LEASE_STALE
    assert rows(db, the_command) == []


@pytest.mark.parametrize("make", KINDS)
def test_a_stale_heartbeat_still_lets_an_outcome_be_written(db: PgTestDatabase, account: str, make: Maker) -> None:
    """Ce qui est déjà parti se constate toujours."""
    the_journal, the_command = journal(db, account), make(db, account)
    the_journal.through(the_command, S.SENDING)
    age_heartbeat(db, account)
    the_journal.through(the_command, S.UNKNOWN, S.FAILED)
    assert written(db, the_command) == [(1, "SENDING"), (2, "UNKNOWN"), (3, "FAILED")]


def test_the_command_of_another_account_is_refused(db: PgTestDatabase, account: str) -> None:
    other = f"{account}-b"
    mine = journal(db, account)
    lease(db, other)
    theirs = closed(db, other)
    assert refused_send(mine, theirs) is MoveRefusal.LEASE_NOT_HELD


def test_a_sending_written_whose_retry_finds_a_stale_lease_is_told_and_never_doubled(
    db: PgTestDatabase, account: str
) -> None:
    """``SENDING`` validé, réponse perdue, plus de 30 s de coupure : le rappel est refusé, rien n'est parti."""
    held, close = lease(db, account), closed(db, account)
    engine = db.as_role("tia_exec")
    cuts: list[int] = []

    def cut_after_commit(connection: Any) -> None:
        if cuts:
            return
        driver = connection.connection.dbapi_connection
        cuts.append(driver.info.backend_pid)
        driver.commit()  # l'écriture a tenu…
        age_heartbeat(db, account)
        terminate(db, cuts[0])
        connection.execute(text("SELECT 1"))  # … et sa réponse se perd

    event.listen(engine, "commit", cut_after_commit)
    try:
        with capture_logs() as logs, pytest.raises(CommandJournalError):
            journal(db, account, held=held).move(close.command_id, S.PENDING, S.SENDING, "appel")
    finally:
        event.remove(engine, "commit", cut_after_commit)
    critical = [log["event"] for log in logs if log["log_level"] == "critical"]
    assert critical == ["command_journal.sending_written_not_sent"]
    assert written(db, close) == [(1, "SENDING")]


# --- échéance et horloge au point d'envoi -----------------------------------------------------------------------------


@pytest.mark.parametrize("make", KINDS)
def test_nothing_is_sent_at_its_expiry_nor_expired_before(db: PgTestDatabase, account: str, make: Maker) -> None:
    held, the_command = lease(db, account), make(db, account)
    at_expiry = journal(db, account, held=held, now=EXPIRY)
    just_before = journal(db, account, held=held, now=EXPIRY - timedelta(microseconds=1))
    assert refused_send(at_expiry, the_command) is MoveRefusal.EXPIRED
    early = refused_move(just_before, the_command.command_id, S.PENDING, S.EXPIRED)
    assert early is MoveRefusal.NOT_YET_EXPIRED
    just_before.through(the_command, S.SENDING)


def test_a_clock_below_the_creation_refuses_an_entry_and_lets_an_exit_leave(db: PgTestDatabase, account: str) -> None:
    the_journal = journal(db, account, now=NOW - timedelta(seconds=5))
    order = ordered(db, account)
    assert refused_send(the_journal, order) is MoveRefusal.CLOCK_BEFORE_COMMAND
    for the_exit in (closed(db, account), moved_stop(db, account)):
        the_journal.through(the_exit, S.SENDING)
        (row,) = rows(db, the_exit)
        assert (row.noted_at, row.clock_stepped_back) == (NOW, True)


def test_a_clock_that_steps_back_never_loses_an_outcome(db: PgTestDatabase, account: str) -> None:
    held, close = lease(db, account), closed(db, account)
    journal(db, account, held=held, now=AT).through(close, S.SENDING)
    journal(db, account, held=held, now=AT - timedelta(minutes=5)).through(close, S.UNKNOWN)
    last = rows(db, close)[-1]
    assert (last.after_status, last.noted_at, last.clock_stepped_back) == ("UNKNOWN", AT, True)


def test_no_rule_reads_the_clock_of_the_base(db: PgTestDatabase, account: str) -> None:
    """Les commandes de ces tests portent une date fixe, loin de l'horloge de la base : rien n'en dépend."""
    the_journal, order = journal(db, account), ordered(db, account)
    the_journal.through(order, S.SENDING, S.FILLED)
    assert {row.noted_at for row in rows(db, order)} == {AT}
    assert all(abs(row.recorded_at - AT) > timedelta(hours=1) for row in rows(db, order))


# --- journal incertain : aucune entrée ne part ------------------------------------------------------------------------


@pytest.mark.parametrize("make", KINDS)
@pytest.mark.parametrize("doubt", DOUBTS)
def test_no_entry_leaves_while_another_command_of_the_account_is_uncertain(
    db: PgTestDatabase, account: str, make: Maker, doubt: tuple[CommandStatus, ...]
) -> None:
    """La règle vient de la base : un redémarrage ne la lève pas, seule une issue écrite la lève."""
    the_journal = journal(db, account)
    uncertain, order = make(db, account), ordered(db, account)
    the_journal.through(uncertain, *doubt)
    assert refused_send(the_journal, order) is MoveRefusal.JOURNAL_UNCERTAIN
    age_heartbeat(db, account)
    restarted = journal(db, account)
    assert refused_send(restarted, order) is MoveRefusal.JOURNAL_UNCERTAIN
    restarted.through(uncertain, *([] if doubt[-1] is S.UNKNOWN else [S.UNKNOWN]), S.FAILED)
    restarted.through(order, S.SENDING)


@pytest.mark.parametrize("make", EXITS)
@pytest.mark.parametrize("doubt", DOUBTS)
def test_an_exit_never_waits_for_an_uncertain_journal(
    db: PgTestDatabase, account: str, make: Maker, doubt: tuple[CommandStatus, ...]
) -> None:
    the_journal = journal(db, account)
    the_journal.through(ordered(db, account), *doubt)
    the_journal.through(make(db, account), S.SENDING, S.FILLED)


def test_the_doubt_of_another_account_holds_nothing(db: PgTestDatabase, account: str) -> None:
    other = f"{account}-b"
    journal(db, other).through(ordered(db, other), S.SENDING, S.UNKNOWN)
    journal(db, account).through(ordered(db, account), S.SENDING)


def test_entries_checked_at_the_same_time_do_not_all_leave(db: PgTestDatabase, account: str) -> None:
    """Chacune passerait seule. Ensemble, une part et les autres voient son envoi en cours."""
    held = lease(db, account)
    orders = [ordered(db, account) for _ in range(4)]
    gate, outcomes = threading.Barrier(len(orders)), list[str]()

    def send(order: OrderCommand) -> None:
        mine = journal(db, account, held=held)
        gate.wait(30)
        try:
            mine.move(order.command_id, S.PENDING, S.SENDING, "appel")
            outcomes.append("partie")
        except CommandMoveRefusedError as error:
            outcomes.append(error.refusal.value)

    threads = [threading.Thread(target=send, args=(order,)) for order in orders]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert sorted(outcomes) == sorted(["partie", *[MoveRefusal.JOURNAL_UNCERTAIN.value] * 3])


def test_an_overdue_entry_holds_the_others_at_the_send_point_until_its_end_is_written(
    db: PgTestDatabase, account: str
) -> None:
    """Le contrôle refuse de signer dans ce cas ; la base le refuse aussi, pour une entrée déjà signée."""
    held, later = lease(db, account), EXPIRY + timedelta(seconds=10)
    overdue, order = ordered(db, account), ordered(db, account, expires_at=later)
    close = closed(db, account, expires_at=later)
    at_expiry = journal(db, account, held=held, now=EXPIRY)
    assert refused_send(at_expiry, order) is MoveRefusal.JOURNAL_UNCERTAIN
    at_expiry.through(close, S.SENDING, S.REJECTED)  # une sortie n'attend pas
    assert refused_send(at_expiry, order) is MoveRefusal.JOURNAL_UNCERTAIN
    assert at_expiry.expire_overdue(account, EXPIRY) == (overdue.command_id,)
    at_expiry.through(order, S.SENDING)


def test_an_entry_still_waiting_before_its_expiry_holds_nothing(db: PgTestDatabase, account: str) -> None:
    ordered(db, account)
    order = ordered(db, account, expires_at=EXPIRY + timedelta(seconds=10))
    journal(db, account, now=EXPIRY - timedelta(microseconds=1)).through(order, S.SENDING)


def test_an_entry_waiting_for_its_turn_holds_no_exit(db: PgTestDatabase, account: str) -> None:
    """Le verrou des entrées du compte est tenu par une transaction ouverte : une sortie n'y touche pas."""
    held, order, close = lease(db, account), ordered(db, account), closed(db, account)
    with db.as_role("tia_exec").connect() as connection:
        transaction = connection.begin()
        connection.execute(CALL, parameters(held, order))
        journal(db, account, held=held).through(close, S.SENDING)
        transaction.rollback()
    assert written(db, close) == [(1, "SENDING")]


# --- balayage ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("make", KINDS)
def test_an_expired_command_never_leaves_even_when_the_clock_steps_back(
    db: PgTestDatabase, account: str, make: Maker
) -> None:
    held, the_command = lease(db, account), make(db, account)
    assert journal(db, account, held=held).expire_overdue(account, EXPIRY) == (the_command.command_id,)
    earlier = journal(db, account, held=held, now=AT)
    assert refused_send(earlier, the_command) is MoveRefusal.STATE_CHANGED
    assert written(db, the_command) == [(1, "EXPIRED")]


def test_the_sweep_leaves_what_is_not_due(db: PgTestDatabase, account: str) -> None:
    due, waiting = closed(db, account), closed(db, account, expires_at=EXPIRY + timedelta(seconds=1))
    the_journal = journal(db, account)
    assert the_journal.expire_overdue(account, EXPIRY) == (due.command_id,)
    assert the_journal.status(waiting.command_id) is S.PENDING


def test_the_sweep_expires_exits_while_the_entries_of_the_account_are_blocked(db: PgTestDatabase, account: str) -> None:
    the_journal = journal(db, account)
    the_journal.through(ordered(db, account), S.SENDING, S.UNKNOWN)  # entrées bloquées
    close = closed(db, account)
    assert the_journal.expire_overdue(account, EXPIRY) == (close.command_id,)


def test_the_sweep_of_a_restarted_connector_expires_what_the_former_one_left(db: PgTestDatabase, account: str) -> None:
    lease(db, account)
    close, order = closed(db, account), ordered(db, account)
    age_heartbeat(db, account)
    restarted = journal(db, account)  # autre processus, génération suivante
    assert restarted.expire_overdue(account, EXPIRY) == (close.command_id, order.command_id)  # la sortie d'abord
    assert restarted.expire_overdue(account, EXPIRY + timedelta(seconds=10)) == ()  # passage suivant : plus rien


def test_the_control_sees_expired_only_once_it_is_written(db: PgTestDatabase, account: str) -> None:
    """Ce que lit le signataire avant de remplacer une fermeture : ``PENDING`` même échue, puis ``EXPIRED``."""
    close = closed(db, account)
    read = CommandOutcomeReader(
        PgCommandStates(db.as_role("tia_control")), clock=FixedClock(EXPIRY), sweep_period=timedelta(seconds=10)
    )
    before = read(close.command_id)
    assert before is not None
    assert (before.status, before.at) == (S.PENDING, NOW)
    journal(db, account).expire_overdue(account, EXPIRY)
    after = read(close.command_id)
    assert after is not None
    assert (after.status, after.at) == (S.EXPIRED, EXPIRY)


def test_a_sweep_and_a_send_at_once_give_a_single_winner(db: PgTestDatabase, account: str) -> None:
    held, close = lease(db, account), closed(db, account)
    done: list[tuple[uuid.UUID, ...]] = []
    sweeper = journal(db, account, held=held)
    thread = threading.Thread(target=lambda: done.append(sweeper.expire_overdue(account, EXPIRY)))
    with db.as_role("tia_exec").connect() as connection:
        transaction = connection.begin()
        connection.execute(CALL, parameters(held, close, noted_at=EXPIRY - timedelta(microseconds=1)))
        thread.start()
        thread.join(0.5)
        transaction.commit()
        thread.join(30)
    assert done == [()]
    assert written(db, close) == [(1, "SENDING")]
