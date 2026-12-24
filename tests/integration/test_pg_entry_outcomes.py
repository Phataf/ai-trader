"""Preuve d'audit des intentions d'entrée sur PostgreSQL : la base elle-même retient une ouverture sans sa preuve.

- une ouverture ne passe à ``SENDING`` qu'avec sa propre issue ``ISSUED``, après un redémarrage aussi ;
- une intention échue sans issue ni commande retient les ouvertures du compte, jamais celles d'un autre, ni une sortie ;
- une issue ne s'écrit qu'avec le bon événement d'audit, et ne change jamais ;
- droits, et accord entre les règles d'avant et celles d'après.

Exécuté en CI seulement.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.factories import NOW
from tests.integration.pg_command_journal_support import (
    AT,
    EXITS,
    Command,
    age_heartbeat,
    journal,
    lease,
    refused_send,
    written,
)
from tests.integration.pg_entry_outcomes_support import (
    event_of,
    opening,
    outcomes,
    proven,
    proven_opening,
    refused_outcome,
    settle,
    wanted_by,
)
from tests.integration.test_pg_records import decisions
from tests.pg_support import PgTestDatabase, service_roles
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ids import uuid7
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db import roles as r
from traderia.storage.db.command_journal import MoveRefusal
from traderia.storage.db.entry_outcomes import EntryOutcome, OutcomeRefusal
from traderia.storage.db.records import ContractStore

pytestmark = pytest.mark.integration

S = CommandStatus
Kind = EntryOutcome
WITHOUT_COMMAND = (Kind.REFUSED, Kind.NOT_JUDGED, Kind.LOST)
OVERDUE = NOW + timedelta(seconds=61)  # l'intention d'essai dure 60 secondes
LONG = NOW + timedelta(seconds=120)


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def account() -> str:
    return f"sim-{uuid.uuid4().hex[:12]}"


# --- une ouverture part avec sa propre preuve -------------------------------------------------------------------------


def test_an_opening_without_its_outcome_never_leaves_even_after_a_restart(db: PgTestDatabase, account: str) -> None:
    order = opening(db, account)
    assert refused_send(journal(db, account), order) is MoveRefusal.OPENING_NOT_AUDITED
    age_heartbeat(db, account)
    restarted = journal(db, account)  # autre processus, autre bail
    assert refused_send(restarted, order) is MoveRefusal.OPENING_NOT_AUDITED
    assert written(db, order) == []
    proven(db, order)
    restarted.through(order, S.SENDING)


def test_the_proof_of_another_opening_is_not_enough(db: PgTestDatabase, account: str) -> None:
    proven_opening(db, account)
    order = opening(db, account)
    assert refused_send(journal(db, account), order) is MoveRefusal.OPENING_NOT_AUDITED


@pytest.mark.parametrize("outcome", WITHOUT_COMMAND)
def test_an_intent_settled_without_an_opening_never_gives_one(
    db: PgTestDatabase, account: str, outcome: EntryOutcome
) -> None:
    """Refusée, non jugée ou perdue, puis rejugée favorablement : la commande s'écrit peut-être, elle ne part pas."""
    the_intent = wanted_by(db, account)
    settle(db, the_intent, outcome)
    order = opening(db, account, the_intent=the_intent)
    issued = event_of(db, Kind.ISSUED, the_intent.intent_id, account, command_id=str(order.command_id))
    refusal = refused_outcome(db, the_intent.intent_id, Kind.ISSUED, issued, command_id=order.command_id)
    assert refusal is OutcomeRefusal.OUTCOME_FIXED
    assert refused_send(journal(db, account), order) is MoveRefusal.OPENING_NOT_AUDITED


# --- une intention échue sans issue retient le compte -----------------------------------------------------------------


@pytest.mark.parametrize("outcome", WITHOUT_COMMAND)
def test_an_expired_intent_without_an_outcome_holds_the_openings(
    db: PgTestDatabase, account: str, outcome: EntryOutcome
) -> None:
    silent, order = wanted_by(db, account), proven_opening(db, account, expires_at=LONG)
    assert refused_send(journal(db, account, now=OVERDUE), order) is MoveRefusal.INTENT_WITHOUT_OUTCOME
    age_heartbeat(db, account)
    restarted = journal(db, account, now=OVERDUE)
    assert refused_send(restarted, order) is MoveRefusal.INTENT_WITHOUT_OUTCOME
    settle(db, silent, outcome)
    restarted.through(order, S.SENDING)


def test_a_live_intent_without_an_outcome_holds_nothing(db: PgTestDatabase, account: str) -> None:
    wanted_by(db, account)
    journal(db, account, now=AT).through(proven_opening(db, account), S.SENDING)


def test_the_expired_intent_of_another_account_holds_nothing(db: PgTestDatabase, account: str) -> None:
    wanted_by(db, f"{account}-b")
    journal(db, account, now=OVERDUE).through(proven_opening(db, account, expires_at=LONG), S.SENDING)


def test_a_commanded_intent_is_left_to_the_journal_of_the_commands(db: PgTestDatabase, account: str) -> None:
    overdue = opening(db, account)
    order = proven_opening(db, account, expires_at=LONG)
    the_journal = journal(db, account, now=OVERDUE)
    assert refused_send(the_journal, order) is MoveRefusal.JOURNAL_UNCERTAIN
    assert the_journal.expire_overdue(account, OVERDUE) == (overdue.command_id,)
    the_journal.through(order, S.SENDING)


@pytest.mark.parametrize("make", EXITS)
def test_an_exit_never_waits_for_a_proof(db: PgTestDatabase, account: str, make: Callable[..., Command]) -> None:
    opening(db, account)
    wanted_by(db, account)
    journal(db, account, now=AT).through(make(db, account), S.SENDING, S.FILLED)
    later = make(db, account, expires_at=LONG)
    age_heartbeat(db, account)
    journal(db, account, now=OVERDUE).through(later, S.SENDING, S.FILLED)


# --- une issue ne s'écrit qu'avec sa preuve ---------------------------------------------------------------------------


@pytest.mark.parametrize("outcome", WITHOUT_COMMAND)
def test_a_signed_opening_is_never_recorded_as_something_else(
    db: PgTestDatabase, account: str, outcome: EntryOutcome
) -> None:
    order = opening(db, account)
    event = event_of(db, outcome, order.intent_id, account)
    assert refused_outcome(db, order.intent_id, outcome, event) is OutcomeRefusal.COMMAND_EXISTS


def test_an_opening_names_the_command_of_its_intent(db: PgTestDatabase, account: str) -> None:
    order, other = opening(db, account), opening(db, account)
    event = event_of(db, Kind.ISSUED, order.intent_id, account, command_id=str(other.command_id))
    for command_id in (None, other.command_id):
        refusal = refused_outcome(db, order.intent_id, Kind.ISSUED, event, command_id=command_id)
        assert refusal is OutcomeRefusal.COMMAND_MISMATCH
    refusal = refused_outcome(db, order.intent_id, Kind.ISSUED, event, command_id=order.command_id)
    assert refusal is OutcomeRefusal.EVIDENCE_REFUSED  # l'événement nomme l'autre commande


def test_an_event_that_does_not_prove_this_outcome_is_refused(db: PgTestDatabase, account: str) -> None:
    the_intent, other = wanted_by(db, account), wanted_by(db, account)
    key = the_intent.intent_id
    right = event_of(db, Kind.REFUSED, key, account)
    assert right.seq is not None
    wrong = {
        "autre intention": event_of(db, Kind.REFUSED, other.intent_id, account),
        "autre compte": event_of(db, Kind.REFUSED, key, f"{account}-b"),
        "autre action": event_of(db, Kind.NOT_JUDGED, key, account),
        "autre rang": right.model_copy(update={"seq": right.seq - 1}),
        "rang absent": right.model_copy(update={"seq": 10**9}),
        "autre empreinte": right.model_copy(update={"hash": "0" * 64}),
    }
    refusals = {name: refused_outcome(db, key, Kind.REFUSED, event) for name, event in wrong.items()}
    assert refusals == dict.fromkeys(wrong, OutcomeRefusal.EVIDENCE_REFUSED)
    outcomes(db).record(key, Kind.REFUSED, right)


def test_an_event_of_another_stream_is_refused(db: PgTestDatabase, account: str) -> None:
    the_intent = wanted_by(db, account)
    event = event_of(db, Kind.REFUSED, the_intent.intent_id, account)
    with db.as_role("tia_control").begin() as connection, pytest.raises(DBAPIError) as refused:
        connection.execute(
            text("SELECT tia.record_entry_outcome(:i, 'REFUSED', NULL, 'services.autre', :s, :h)"),
            {"i": the_intent.intent_id, "s": event.seq, "h": event.hash},
        )
    assert getattr(refused.value.orig, "sqlstate", None) == r.ENTRY_OUTCOME_REFUSALS["EVIDENCE_REFUSED"]


def test_an_unknown_intent_has_no_outcome(db: PgTestDatabase, account: str) -> None:
    unknown = uuid7()
    event = event_of(db, Kind.REFUSED, unknown, account)
    assert refused_outcome(db, unknown, Kind.REFUSED, event) is OutcomeRefusal.UNKNOWN_INTENT


def test_a_live_intent_is_never_lost(db: PgTestDatabase, account: str) -> None:
    """L'échéance se lit aussi à l'horloge de la base : une horloge du service en avance ne suffit pas."""
    start = datetime.now(UTC)
    the_intent = wanted_by(db, account, created_at=start, expires_at=start + timedelta(minutes=10))
    event = event_of(db, Kind.LOST, the_intent.intent_id, account)
    assert refused_outcome(db, the_intent.intent_id, Kind.LOST, event) is OutcomeRefusal.NOT_YET_EXPIRED


def test_an_assembly_refusal_needs_both_decisions(db: PgTestDatabase, account: str) -> None:
    the_intent = wanted_by(db, account)
    risk, compliance = decisions(the_intent.intent_id)
    named = {"risk_decision_id": str(risk.decision_id), "compliance_decision_id": str(compliance.decision_id)}
    event = event_of(db, Kind.REFUSED, the_intent.intent_id, account, reason="assembly", **named)
    control = ContractStore(db.as_role("tia_control"))
    for item in (risk, compliance):
        refusal = refused_outcome(db, the_intent.intent_id, Kind.REFUSED, event)
        assert refusal is OutcomeRefusal.DECISIONS_MISSING
        control.put(item)
    outcomes(db).record(the_intent.intent_id, Kind.REFUSED, event)


# --- une seule issue, qui ne change pas -------------------------------------------------------------------------------


def test_the_same_outcome_written_by_two_processes_gives_one_row(db: PgTestDatabase, account: str) -> None:
    the_intent = wanted_by(db, account)
    events = [event_of(db, Kind.REFUSED, the_intent.intent_id, account) for _ in range(2)]
    gate, errors = threading.Barrier(2), list[str]()

    def write(place: int) -> None:
        gate.wait(30)
        try:
            outcomes(db).record(the_intent.intent_id, Kind.REFUSED, events[place])
        except Exception as error:  # rendu à l'essai, qui l'affirme absent
            errors.append(type(error).__name__)

    threads = [threading.Thread(target=write, args=(place,)) for place in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert errors == []
    with db.engine.connect() as connection:
        count = connection.execute(
            text("SELECT count(*) FROM tia.entry_outcomes WHERE intent_id = :i"), {"i": the_intent.intent_id}
        ).scalar_one()
    assert count == 1


def test_an_outcome_never_changes(db: PgTestDatabase, account: str) -> None:
    the_intent = wanted_by(db, account)
    settle(db, the_intent, Kind.REFUSED)
    event = event_of(db, Kind.LOST, the_intent.intent_id, account)
    assert refused_outcome(db, the_intent.intent_id, Kind.LOST, event) is OutcomeRefusal.OUTCOME_FIXED
    for sql in (
        "UPDATE tia.entry_outcomes SET outcome = 'LOST' WHERE intent_id = :i",
        "DELETE FROM tia.entry_outcomes WHERE intent_id = :i",
        "TRUNCATE tia.entry_outcomes",
    ):
        with pytest.raises(DBAPIError), db.engine.begin() as admin:
            admin.execute(text(sql), {"i": the_intent.intent_id} if ":i" in sql else {})


def test_an_opening_being_written_makes_the_refusal_wait(db: PgTestDatabase, account: str) -> None:
    """Un émetteur et un refus au même instant : le refus attend, puis voit la commande."""
    order = opening(db, account, write=False)
    event = event_of(db, Kind.REFUSED, order.intent_id, account)
    seen: list[OutcomeRefusal] = []
    late = threading.Thread(target=lambda: seen.append(refused_outcome(db, order.intent_id, Kind.REFUSED, event)))
    with db.as_role("tia_control").begin() as issuing:
        ContractStore(db.as_role("tia_control")).put(order, connection=issuing)
        late.start()
        late.join(1)
        assert late.is_alive()  # il attend la fin de l'émission
    late.join(60)
    assert seen == [OutcomeRefusal.COMMAND_EXISTS]


# --- lectures du service ----------------------------------------------------------------------------------------------


def test_the_reads_name_what_has_no_outcome(db: PgTestDatabase, account: str) -> None:
    silent, refused = wanted_by(db, account), wanted_by(db, account)
    settle(db, refused, Kind.REFUSED)
    order = opening(db, account)
    store = outcomes(db)
    assert [store.settled(key) for key in (silent.intent_id, refused.intent_id, order.intent_id)] == [
        False,
        True,
        True,
    ]
    assert [found.intent_id for found in store.unresolved(account)] == [silent.intent_id]
    assert store.unresolved(account, expired_at=AT) == ()
    assert [found.intent_id for found in store.unresolved(account, expired_at=OVERDUE)] == [silent.intent_id]
    assert store.unresolved(account, created_before=NOW) == ()
    assert store.unresolved(f"{account}-b") == ()


# --- règles d'avant, droits -------------------------------------------------------------------------------------------


def test_every_rule_of_the_journal_is_still_in_force(db: PgTestDatabase, account: str) -> None:
    """La fonction est réécrite entière par chaque migration qui l'étend : aucune règle ne se perd en route."""
    with db.engine.connect() as connection:
        body = connection.execute(
            text("SELECT prosrc FROM pg_proc WHERE proname = 'move_command' AND pronamespace = 'tia'::regnamespace")
        ).scalar_one()
    missing = [name for name, state in r.COMMAND_JOURNAL_REFUSALS.items() if f"'{state}'" not in body]
    assert missing == []
    assert "pg_advisory_xact_lock" in body
    assert "FOR SHARE" in body
    held = lease(db, account)
    assert held.token() > 0


def test_only_the_control_writes_and_only_by_the_function(db: PgTestDatabase) -> None:
    with db.engine.connect() as connection:
        for role in service_roles():
            rights = connection.execute(
                text(
                    "SELECT has_function_privilege(:r, :f, 'EXECUTE'), "
                    "has_table_privilege(:r, 'tia.entry_outcomes', 'SELECT'), "
                    "has_table_privilege(:r, 'tia.entry_outcomes', 'INSERT, UPDATE, DELETE, TRUNCATE')"
                ),
                {"r": role, "f": f"tia.{r.ENTRY_OUTCOME_FUNCTION}"},
            ).one()
            assert tuple(rights) == (role == "tia_control", role in r.ENTRY_OUTCOME_READERS, False), role
