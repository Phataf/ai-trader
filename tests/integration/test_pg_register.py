"""Registre virtuel et propriétaires des commandes sur PostgreSQL (tâche 4.17b, D14).

Aucune migration : tables de la 0001 (``ledger_entries``, ``ledger_states``, ``order_commands``, ``risk_decisions``),
écrites par ``tia_control`` seulement pour les états. Écriture tout ou rien sous le verrou consultatif du registre
(``ledger``, compte, mandat), attente bornée par ``REGISTER_LOCK_TIMEOUT_SECONDS``.

Chaque test a sa propre base migrée (``db``) : ``pg_db`` est commune à la session, et les écritures d'un autre test
(même compte, même mandat) fausseraient le dernier état, les comptes de lignes et les propriétaires.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.contract.test_ledger import state
from tests.factories import NOW, command, intent, management
from tests.integration.test_pg_records import chain, decisions, ledger_entry
from tests.pg_support import PgTestDatabase
from traderia.control_service.ports import RegisterConflictError, RegisterReading
from traderia.core.contracts import ManagementAction, ManagementReason
from traderia.core.ids import order_comment, uuid7
from traderia.runtime.register import Register
from traderia.storage.db.records import ContractStore, RecordIntegrityError
from traderia.storage.db.register import REGISTER_LOCK_TIMEOUT_SECONDS, PgRegisterStore
from traderia.storage.db.streams import advisory_key

pytestmark = pytest.mark.integration

A, M = "xm-demo-a", "m1-demo"


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child() as database:
        yield database


def register(db: PgTestDatabase, role: str = "tia_control") -> Register:
    return Register(PgRegisterStore(db.as_role(role)))


def counts(db: PgTestDatabase) -> tuple[int, int]:
    with db.engine.connect() as connection:
        entries = connection.execute(text("SELECT count(*) FROM tia.ledger_entries")).scalar_one()
        states = connection.execute(text("SELECT count(*) FROM tia.ledger_states")).scalar_one()
    return int(entries), int(states)


def test_an_empty_register_reads_nothing(db: PgTestDatabase) -> None:
    assert register(db).register(A, M) == RegisterReading(entries=(), last_state=None)


def test_entries_and_state_are_written_together_and_read_back(db: PgTestDatabase) -> None:
    entries = chain(3, M)
    first = state(as_of=NOW, ledger_head_seq=2)
    register(db).record(entries, first, after=None)
    later = state(as_of=NOW + timedelta(minutes=5), ledger_head_seq=2, trades_today=1)
    register(db).record([], later, after=NOW)
    assert register(db).register(A, M) == RegisterReading(entries=tuple(entries), last_state=later)


def test_an_identical_rewrite_changes_nothing(db: PgTestDatabase) -> None:
    entries, the_state = chain(2, M), state(ledger_head_seq=1)
    register(db).record(entries, the_state, after=None)
    before = counts(db)
    register(db).record(entries, the_state, after=None)  # réponse perdue, puis nouvel essai : même contenu
    assert counts(db) == before


def test_a_stale_last_read_is_a_conflict_and_writes_nothing(db: PgTestDatabase) -> None:
    entries = chain(3, M)
    register(db).record(entries[:2], state(as_of=NOW, ledger_head_seq=1), after=None)
    before = counts(db)
    with pytest.raises(RegisterConflictError):
        register(db).record(entries[2:], state(as_of=NOW + timedelta(minutes=1), ledger_head_seq=2), after=None)
    assert counts(db) == before


def test_another_state_at_the_same_instant_is_a_conflict_and_writes_no_entry(db: PgTestDatabase) -> None:
    entries = chain(3, M)
    register(db).record(entries[:2], state(as_of=NOW, ledger_head_seq=1), after=None)
    register(db).record([], state(as_of=NOW + timedelta(minutes=1), ledger_head_seq=1), after=NOW)
    before = counts(db)
    with pytest.raises(RegisterConflictError):  # même instant que le dernier état, autre contenu
        register(db).record(
            entries[2:], state(as_of=NOW + timedelta(minutes=1), ledger_head_seq=2), after=NOW + timedelta(minutes=1)
        )
    assert counts(db) == before


def test_an_advanced_head_is_a_conflict(db: PgTestDatabase) -> None:
    entries = chain(3, M)
    register(db).record(entries[:2], state(as_of=NOW, ledger_head_seq=1), after=None)
    stray = ledger_entry(2, "a" * 64, M)  # calculée sur une tête qui n'est plus la bonne
    before = counts(db)
    with pytest.raises(RegisterConflictError):
        register(db).record([stray], state(as_of=NOW + timedelta(minutes=1), ledger_head_seq=2), after=NOW)
    assert counts(db) == before


def test_a_held_register_lock_fails_within_the_bound_and_writes_nothing(db: PgTestDatabase) -> None:
    holder = db.as_role("tia_control").connect()
    try:
        with holder.begin():
            holder.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": advisory_key("ledger", A, M)})
            start = time.monotonic()
            with pytest.raises(DBAPIError) as raised:
                register(db).record(chain(1, M), state(ledger_head_seq=0), after=None)
            waited = time.monotonic() - start
    finally:
        holder.close()
    assert getattr(raised.value.orig, "sqlstate", None) == "55P03"  # lock_not_available
    assert REGISTER_LOCK_TIMEOUT_SECONDS - 0.5 <= waited < 5
    assert counts(db) == (0, 0)


@pytest.mark.parametrize("role", ["tia_exec", "tia_ui"])
def test_a_role_without_insert_on_the_register_cannot_write_it(db: PgTestDatabase, role: str) -> None:
    """``tia_exec`` peut ajouter des écritures comptables, pas un état : tout ou rien, aucune écriture ne reste."""
    with pytest.raises(DBAPIError, match="permission denied"):
        register(db, role).record(chain(1, M), state(ledger_head_seq=0), after=None)
    assert counts(db) == (0, 0)


def test_a_tampered_last_state_is_refused_on_reading(db: PgTestDatabase) -> None:
    register(db).record(chain(1, M), state(ledger_head_seq=0), after=None)
    with db.engine.begin() as connection:
        connection.execute(text("ALTER TABLE tia.ledger_states DISABLE TRIGGER USER"))
        connection.execute(
            text("UPDATE tia.ledger_states SET payload = payload || ' ' WHERE account_ref = :a"), {"a": A}
        )
        connection.execute(text("ALTER TABLE tia.ledger_states ENABLE TRIGGER USER"))
    with pytest.raises(RecordIntegrityError):
        register(db).register(A, M)


# ------------------------------------------------------------------------------------------- propriétaires


def opening(db: PgTestDatabase, account_ref: str, mandate_id: str) -> UUID:
    strategy = ContractStore(db.as_role("tia_strategy"))
    control = ContractStore(db.as_role("tia_control"))
    the_intent = intent(account_ref=account_ref)
    strategy.put(the_intent)
    risk, compliance = decisions(the_intent.intent_id)
    risk = risk.model_copy(update={"mandate_id": mandate_id})
    for item in (risk, compliance):
        control.put(item)
    cid = uuid7()
    control.put(
        command(
            command_id=cid,
            comment=order_comment(cid),
            account_ref=account_ref,
            intent_id=the_intent.intent_id,
            risk_decision_id=risk.decision_id,
            compliance_decision_id=compliance.decision_id,
        )
    )
    return cid


def test_command_owners_map_each_opening_command_of_the_account_to_its_mandate(db: PgTestDatabase) -> None:
    mine = opening(db, A, M)
    other_mandate = opening(db, A, "m2-demo")
    opening(db, "xm-demo-b", M)  # autre compte : jamais rendu
    cid = uuid7()
    ContractStore(db.as_role("tia_control")).put(
        management(
            command_id=cid,
            comment=order_comment(cid),
            reason=ManagementReason.MISSING_STOP,
            action=ManagementAction.CLOSE,
            management_intent_id=None,
            risk_decision_id=None,
            compliance_decision_id=None,
            new_stop_loss=None,
        )
    )
    owners = PgRegisterStore(db.as_role("tia_control")).command_owners(A)
    assert owners == {mine: M, other_mandate: "m2-demo"}
    assert cid not in owners  # une commande de gestion du compte n'ouvre rien


def test_amounts_survive_the_round_trip_exactly(db: PgTestDatabase) -> None:
    the_state = state(ledger_head_seq=0, reserve=Decimal("50.123456789"))
    register(db).record(chain(1, M), the_state, after=None)
    assert register(db).register(A, M).last_state == the_state
