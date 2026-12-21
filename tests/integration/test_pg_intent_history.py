"""Intentions passées d'un compte sur PostgreSQL (PR-A1, ADR 0044) : ``ContractStore.intent_history``.

Une seule requête rend les intentions du compte créées depuis ``since`` **ou** encore valables à ``now``, et celles
qu'une commande signée a consommées (``order_commands.intent_id``). Les deux viennent du même instantané : une
commande inscrite pour une intention apparaît comme consommée dans la même lecture. Une ligne altérée lève
``RecordIntegrityError``, jamais une intention fausse. Prouvé en CI seulement, sur une base jetable.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.factories import NOW, command, intent
from tests.integration.test_pg_records import decisions
from tests.pg_support import PgTestDatabase
from traderia.core.contracts import TradeIntent
from traderia.core.ids import order_comment, uuid7
from traderia.storage.db.records import ContractStore, IntentRecords, RecordIntegrityError

pytestmark = pytest.mark.integration

WINDOW = timedelta(seconds=30)
SINCE = NOW - WINDOW


def account() -> str:
    return f"xm-demo-h{uuid4().hex[:10]}"


def put(store: ContractStore, account_ref: str, **over: Any) -> TradeIntent:
    the_intent = intent(account_ref=account_ref, **over)
    store.put(the_intent)
    return the_intent


def commanded(pg_db: PgTestDatabase, the_intent: TradeIntent) -> None:
    control_engine = pg_db.as_role("tia_control")
    control = ContractStore(control_engine)
    risk, compliance = decisions(the_intent.intent_id)
    cid = uuid7()
    order = command(
        command_id=cid,
        comment=order_comment(cid),
        intent_id=the_intent.intent_id,
        risk_decision_id=risk.decision_id,
        compliance_decision_id=compliance.decision_id,
        account_ref=the_intent.account_ref,
    )
    with control_engine.begin() as connection:
        for item in (risk, compliance, order):
            control.put(item, connection=connection)


def read(pg_db: PgTestDatabase, account_ref: str) -> IntentRecords:
    return ContractStore(pg_db.as_role("tia_control")).intent_history(account_ref, since=SINCE, now=NOW)


def test_the_window_boundary_and_older_live_intents(pg_db: PgTestDatabase) -> None:
    strategy = ContractStore(pg_db.as_role("tia_strategy"))
    ref = account()
    at_since = put(strategy, ref, created_at=SINCE, expires_at=SINCE + timedelta(seconds=1))
    inside = put(strategy, ref, created_at=NOW - WINDOW / 2, expires_at=NOW - timedelta(seconds=1))
    older_live = put(strategy, ref, created_at=SINCE - timedelta(seconds=10), expires_at=NOW + timedelta(seconds=30))
    put(strategy, ref, created_at=SINCE - timedelta(seconds=10), expires_at=NOW)  # échue à now, avant la fenêtre
    put(strategy, ref, created_at=SINCE - timedelta(microseconds=1), expires_at=SINCE)  # juste avant, échue
    found = read(pg_db, ref)
    assert {i.intent_id for i in found.intents} == {at_since.intent_id, inside.intent_id, older_live.intent_id}
    assert [i.created_at for i in found.intents] == sorted(i.created_at for i in found.intents)
    assert found.commanded == frozenset()


def test_a_command_makes_its_intent_commanded_in_the_same_read(pg_db: PgTestDatabase) -> None:
    strategy = ContractStore(pg_db.as_role("tia_strategy"))
    ref = account()
    used = put(strategy, ref)
    free = put(strategy, ref)
    assert read(pg_db, ref).commanded == frozenset()
    commanded(pg_db, used)
    found = read(pg_db, ref)
    assert {i.intent_id for i in found.intents} == {used.intent_id, free.intent_id}
    assert found.commanded == frozenset({used.intent_id})


def test_an_intent_appears_once_even_if_a_second_command_is_attempted(pg_db: PgTestDatabase) -> None:
    """``order_commands.intent_id`` est unique : une seconde commande pour la même intention est refusée par la base.
    La lecture ne peut donc pas dédoubler l'intention ; elle ne dépend pas d'une jointure qui le ferait."""
    strategy = ContractStore(pg_db.as_role("tia_strategy"))
    ref = account()
    used = put(strategy, ref)
    commanded(pg_db, used)
    with pytest.raises(DBAPIError, match="order_commands_intent_id_key"):
        commanded(pg_db, used)
    found = read(pg_db, ref)
    assert [i.intent_id for i in found.intents] == [used.intent_id]
    assert found.commanded == frozenset({used.intent_id})


def test_another_account_is_never_read(pg_db: PgTestDatabase) -> None:
    strategy = ContractStore(pg_db.as_role("tia_strategy"))
    mine, theirs = account(), account()
    kept = put(strategy, mine)
    other = put(strategy, theirs)
    commanded(pg_db, other)
    found = read(pg_db, mine)
    assert [i.intent_id for i in found.intents] == [kept.intent_id]
    assert found.commanded == frozenset()


def test_the_payload_is_returned_exactly(pg_db: PgTestDatabase) -> None:
    strategy = ContractStore(pg_db.as_role("tia_strategy"))
    ref = account()
    the_intent = put(strategy, ref)
    assert read(pg_db, ref).intents == (the_intent,)


def test_a_tampered_intent_raises_and_is_never_returned(pg_db: PgTestDatabase) -> None:
    strategy = ContractStore(pg_db.as_role("tia_strategy"))
    ref = account()
    the_intent = put(strategy, ref)
    select = text("SELECT payload FROM tia.trade_intents WHERE intent_id = :i")
    update = text("UPDATE tia.trade_intents SET payload = :p WHERE intent_id = :i")
    with pg_db.engine.begin() as connection:
        original = connection.execute(select, {"i": the_intent.intent_id}).scalar_one()
        forged = json.loads(original)
        forged["rationale"] = "justification altérée"
        connection.execute(text("ALTER TABLE tia.trade_intents DISABLE TRIGGER USER"))
        connection.execute(update, {"p": json.dumps(forged), "i": the_intent.intent_id})
        connection.execute(text("ALTER TABLE tia.trade_intents ENABLE TRIGGER USER"))
    try:
        with pytest.raises(RecordIntegrityError):
            read(pg_db, ref)
    finally:  # base partagée par la session : la ligne retrouve son contenu d'origine
        with pg_db.engine.begin() as connection:
            connection.execute(text("ALTER TABLE tia.trade_intents DISABLE TRIGGER USER"))
            connection.execute(update, {"p": original, "i": the_intent.intent_id})
            connection.execute(text("ALTER TABLE tia.trade_intents ENABLE TRIGGER USER"))


def test_a_row_filed_under_another_account_raises(pg_db: PgTestDatabase) -> None:
    """La colonne ``account_ref`` dit un compte, le contenu signé un autre : la lecture de ce compte lève
    ``RecordIntegrityError`` et ne rend jamais l'intention d'un autre compte."""
    strategy = ContractStore(pg_db.as_role("tia_strategy"))
    ref, other = account(), account()
    the_intent = put(strategy, ref)
    move = text("UPDATE tia.trade_intents SET account_ref = :a WHERE intent_id = :i")
    with pg_db.engine.begin() as connection:
        connection.execute(text("ALTER TABLE tia.trade_intents DISABLE TRIGGER USER"))
        connection.execute(move, {"a": other, "i": the_intent.intent_id})
        connection.execute(text("ALTER TABLE tia.trade_intents ENABLE TRIGGER USER"))
    try:
        with pytest.raises(RecordIntegrityError):
            read(pg_db, other)
    finally:  # base partagée par la session : la ligne retrouve son compte d'origine
        with pg_db.engine.begin() as connection:
            connection.execute(text("ALTER TABLE tia.trade_intents DISABLE TRIGGER USER"))
            connection.execute(move, {"a": ref, "i": the_intent.intent_id})
            connection.execute(text("ALTER TABLE tia.trade_intents ENABLE TRIGGER USER"))
    assert read(pg_db, ref).intents == (the_intent,)
