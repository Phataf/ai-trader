"""Magasin des contrats PostgreSQL : chaîne d'ordre atomique, idempotence, intégrité référentielle, registre comptable
chaîné, moindre privilège (jalon 1.2)."""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.contract.test_ledger import closure
from tests.factories import NOW, command, intent, management, symbol_spec
from tests.pg_support import PgTestDatabase
from traderia.core.contracts import (
    CheckResult,
    ComplianceDecision,
    ComplianceStatus,
    DataOrigin,
    ExecutionReport,
    LedgerEntry,
    LedgerEntryKind,
    RiskDecision,
    RiskDecisionStatus,
    TradingMode,
)
from traderia.core.contracts.enums import CommandStatus
from traderia.core.contracts.market import CalendarEvent
from traderia.core.ids import order_comment, uuid7
from traderia.core.ports import FixedClock
from traderia.core.signing import chain_hash
from traderia.storage.db import roles as r
from traderia.storage.db.queues import PgQueue
from traderia.storage.db.records import (
    GENESIS,
    SPECS,
    ContractStore,
    RecordConflictError,
    RecordIntegrityError,
)

pytestmark = pytest.mark.integration

OK = CheckResult(rule_id="all-good", passed=True)


def decisions(intent_id: Any) -> tuple[RiskDecision, ComplianceDecision]:
    risk = RiskDecision(
        decision_id=uuid7(),
        intent_id=intent_id,
        decided_at=NOW,
        status=RiskDecisionStatus.APPROVED,
        mandate_id="m1-demo",
        mandate_version=1,
        volume_lots=Decimal("0.01"),
        risk_amount=Decimal("2"),
        risk_fraction=Decimal("0.02"),
        margin_required=Decimal("10"),
        ledger_equity_before=Decimal("100"),
        checks=(OK,),
    )
    compliance = ComplianceDecision(
        decision_id=uuid7(), intent_id=intent_id, decided_at=NOW, status=ComplianceStatus.ALLOWED, checks=(OK,)
    )
    return risk, compliance


def test_every_contract_table_is_an_append_only_table() -> None:
    assert {spec.table for spec in SPECS.values()} <= set(r.APPEND_ONLY)


def test_the_order_chain_is_written_atomically_with_its_queue_message(pg_db: PgTestDatabase) -> None:
    strategy = ContractStore(pg_db.as_role("tia_strategy"))
    control_engine = pg_db.as_role("tia_control")
    control = ContractStore(control_engine)
    the_intent = intent()
    assert not strategy.put(the_intent).duplicate
    risk, compliance = decisions(the_intent.intent_id)
    cid = uuid7()
    order = command(
        command_id=cid,
        comment=order_comment(cid),
        intent_id=the_intent.intent_id,
        risk_decision_id=risk.decision_id,
        compliance_decision_id=compliance.decision_id,
    )
    outbox = PgQueue(control_engine, "exec.commands", FixedClock(NOW))
    with control_engine.begin() as connection:  # décisions, commande et message : tout ou rien
        for item in (risk, compliance, order):
            control.put(item, connection=connection)
        outbox.publish(str(order.command_id), {"command_id": str(order.command_id)}, connection=connection)
    assert control.get(type(order), command_id=order.command_id) == order
    assert control.get(type(the_intent), intent_id=the_intent.intent_id) == the_intent
    executor = PgQueue(pg_db.as_role("tia_exec"), "exec.commands", FixedClock(NOW))
    assert [m.dedup_key for m in executor.claim("gateway")] == [str(order.command_id)]


def test_rolled_back_chain_leaves_nothing(pg_db: PgTestDatabase) -> None:
    strategy = ContractStore(pg_db.as_role("tia_strategy"))
    the_intent = intent()
    with pytest.raises(RuntimeError), pg_db.as_role("tia_strategy").begin() as connection:
        strategy.put(the_intent, connection=connection)
        raise RuntimeError("arrêt brutal avant validation")
    assert strategy.get(type(the_intent), intent_id=the_intent.intent_id) is None


def test_rewriting_is_idempotent_and_a_different_content_is_refused(pg_db: PgTestDatabase) -> None:
    strategy = ContractStore(pg_db.as_role("tia_strategy"))
    the_intent = intent()
    first = strategy.put(the_intent)
    again = strategy.put(the_intent)
    assert again.duplicate and again.payload_sha256 == first.payload_sha256
    with pytest.raises(RecordConflictError):
        strategy.put(intent(intent_id=the_intent.intent_id, rationale="autre justification"))


def test_order_command_needs_its_intent_and_decisions(pg_db: PgTestDatabase) -> None:
    control = ContractStore(pg_db.as_role("tia_control"))
    with pytest.raises(DBAPIError, match="foreign key"):
        control.put(command())  # intention et décisions inconnues


def test_a_command_id_identifies_a_single_command(pg_db: PgTestDatabase) -> None:
    strategy = ContractStore(pg_db.as_role("tia_strategy"))
    control = ContractStore(pg_db.as_role("tia_control"))
    a = intent()
    strategy.put(a)
    ra, ca = decisions(a.intent_id)
    for item in (ra, ca):
        control.put(item)
    cid = uuid7()
    control.put(
        command(
            command_id=cid,
            comment=order_comment(cid),
            intent_id=a.intent_id,
            risk_decision_id=ra.decision_id,
            compliance_decision_id=ca.decision_id,
        )
    )
    with pytest.raises(RecordConflictError, match="autre objet"):
        control.put(management(command_id=cid, comment=order_comment(cid)))  # même identifiant, autre commande


def test_roles_can_only_write_their_own_contracts(pg_db: PgTestDatabase) -> None:
    strategy = ContractStore(pg_db.as_role("tia_strategy"))
    risk, _ = decisions(uuid4())
    with pytest.raises(DBAPIError, match="permission denied"):
        strategy.put(risk)  # une stratégie ne décide jamais du risque
    report = ExecutionReport(
        report_id=uuid4(),
        command_id=uuid4(),
        reported_at=NOW,
        account_ref="xm-demo-a",
        mode=TradingMode.DEMO,
        status=CommandStatus.REJECTED,
        data_origin=DataOrigin.SIMULATED,
    )
    with pytest.raises(DBAPIError, match="permission denied"):
        ContractStore(pg_db.as_role("tia_control")).put(report)  # seule l'exécution rapporte


# --- registre comptable chaîné ----------------------------------------------------------------------------------


def ledger_entry(seq: int, prev: str, mandate_id: str, **over: Any) -> LedgerEntry:
    base: dict[str, Any] = dict(
        entry_id=uuid4(),
        seq=seq,
        recorded_at=NOW + timedelta(minutes=seq),
        effective_at=NOW + timedelta(minutes=seq),
        account_ref="xm-demo-a",
        mandate_id=mandate_id,
        mandate_version=1,
        cycle_id="2026-12",
        kind=LedgerEntryKind.OPENING_CAPITAL if seq == 0 else LedgerEntryKind.REALIZED_PNL,
        amount=Decimal("100") if seq == 0 else Decimal("1.5"),
        currency="USD",
        deal_ticket=None if seq == 0 else 1000 + seq,
        data_origin=DataOrigin.SIMULATED,
        prev_hash=prev,
    )
    base.update(over)
    draft = LedgerEntry.model_validate({**base, "hash": "0" * 64})
    return LedgerEntry.model_validate({**base, "hash": chain_hash(draft)})


def chain(n: int, mandate_id: str) -> list[LedgerEntry]:
    entries: list[LedgerEntry] = []
    prev = GENESIS
    for seq in range(n):
        entries.append(ledger_entry(seq, prev, mandate_id))
        prev = str(entries[-1].hash)
    return entries


def test_ledger_chain_is_enforced_on_write_and_verified_on_read(pg_db: PgTestDatabase) -> None:
    store = ContractStore(pg_db.as_role("tia_control"))
    mandate_id = "m-" + uuid4().hex[:8]
    entries = chain(4, mandate_id)
    for item in entries[:3]:
        store.put(item)
    assert store.put(entries[1]).duplicate  # rejeu d'une entrée déjà écrite
    with pytest.raises(RecordIntegrityError, match="attendu seq 3"):
        store.put(ledger_entry(4, str(entries[2].hash), mandate_id))  # trou
    with pytest.raises(RecordIntegrityError, match="attendu seq 3"):
        store.put(ledger_entry(3, "a" * 64, mandate_id))  # mauvais chaînage
    with pytest.raises(RecordIntegrityError, match="empreinte"):
        store.put(LedgerEntry.model_validate({**entries[3].model_dump(), "amount": Decimal("99")}))
    store.put(entries[3])
    assert store.ledger("xm-demo-a", mandate_id) == entries


def test_ledger_tampering_by_the_administrator_is_detected(pg_db: PgTestDatabase) -> None:
    store = ContractStore(pg_db.as_role("tia_control"))
    mandate_id = "m-" + uuid4().hex[:8]
    for item in chain(3, mandate_id):
        store.put(item)
    with pg_db.engine.begin() as connection:
        connection.execute(text("ALTER TABLE tia.ledger_entries DISABLE TRIGGER USER"))
        row = connection.execute(
            text("SELECT payload FROM tia.ledger_entries WHERE mandate_id = :m AND seq = 1"), {"m": mandate_id}
        ).scalar_one()
        forged = json.loads(row)
        forged["amount"] = "250"
        connection.execute(
            text("UPDATE tia.ledger_entries SET payload = :p WHERE mandate_id = :m AND seq = 1"),
            {"p": json.dumps(forged), "m": mandate_id},
        )
        connection.execute(text("ALTER TABLE tia.ledger_entries ENABLE TRIGGER USER"))
    with pytest.raises(RecordIntegrityError):
        store.ledger("xm-demo-a", mandate_id)


def test_a_cycle_closes_once(pg_db: PgTestDatabase) -> None:
    store = ContractStore(pg_db.as_role("tia_control"))
    cycle = "c-" + uuid4().hex[:8]
    first = closure(cycle_id=cycle)
    store.put(first)
    assert store.put(first).duplicate
    with pytest.raises(RecordConflictError):
        store.put(closure(cycle_id=cycle))  # autre clôture du même cycle
    with pg_db.engine.connect() as connection:
        assert (
            connection.execute(text("SELECT count(*) FROM tia.cycles WHERE cycle_id = :c"), {"c": cycle}).scalar_one()
            == 1
        )


# --- métadonnées de marché à une date (anticipation) ---------------------------------------------------------


def test_symbol_specs_and_calendar_are_read_as_of_a_date(pg_db: PgTestDatabase) -> None:
    exec_ = ContractStore(pg_db.as_role("tia_exec"))
    symbol = "S" + uuid4().hex[:8].upper()
    old = symbol_spec(symbol=symbol, captured_at=NOW - timedelta(days=2), stops_level_points=10)
    new = symbol_spec(symbol=symbol, captured_at=NOW, stops_level_points=40)
    for item in (old, new):
        exec_.put(item)
    assert exec_.symbol_spec_as_of("xm-demo-a", symbol, NOW - timedelta(days=1)) == old
    assert exec_.symbol_spec_as_of("xm-demo-a", symbol, NOW) == new
    assert exec_.symbol_spec_as_of("xm-demo-a", symbol, NOW - timedelta(days=3)) is None

    value_id = int(uuid4().int % 1_000_000_000) + 1
    release = NOW + timedelta(hours=2)
    base: dict[str, Any] = dict(
        value_id=value_id,
        event_id=840_010_001,
        country_code="US",
        currency="USD",
        name="Indicateur fictif",
        importance="HIGH",
        time_utc=release,
        forecast=Decimal("1.5"),
    )
    before = CalendarEvent.model_validate({**base, "captured_at": NOW})
    after = CalendarEvent.model_validate(
        {**base, "captured_at": release + timedelta(minutes=1), "actual": Decimal("2.1")}
    )
    for event in (before, after):
        exec_.put(event)
    window = (NOW, NOW + timedelta(days=1))
    [seen_before] = [e for e in exec_.calendar_as_of(release, *window) if e.value_id == value_id]
    assert seen_before.actual is None  # le chiffre publié n'existe pas encore à cette date
    [seen_after] = [e for e in exec_.calendar_as_of(release + timedelta(minutes=5), *window) if e.value_id == value_id]
    assert seen_after.actual == Decimal("2.1")
