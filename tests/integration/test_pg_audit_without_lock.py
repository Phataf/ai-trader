"""L'audit ne garde aucun verrou : un programme figé ne retient l'audit de personne (ADR 0056)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

import pytest
from sqlalchemy import event, text

from tests.factories import NOW
from tests.pg_support import PgTestDatabase
from traderia.core.ports import FixedClock
from traderia.storage.audit import AuditLog, verify_audit
from traderia.storage.chained_log import Record
from traderia.storage.db.streams import SERVICE_RETRIES, ChainBusyError, PgChainedStream, advisory_key

pytestmark = pytest.mark.integration


@pytest.fixture
def name() -> str:
    return "t" + uuid.uuid4().hex[:12]


def chain(db: PgTestDatabase, name: str, table: str = "audit_events") -> PgChainedStream:
    return PgChainedStream(db.as_role("tia_control"), table, name, retries=SERVICE_RETRIES)


def numbered(records: Sequence[Record]) -> dict[str, int]:
    return {"seen": len(records)}


def test_a_program_frozen_while_it_prepares_its_line_holds_nobody(pg_db: PgTestDatabase, name: str) -> None:
    """Figé entre la lecture de la tête et l'écriture : l'autre écrit, puis lui aussi, sans trou ni doublon."""
    frozen, other = chain(pg_db, name), chain(pg_db, name)
    others: list[Record] = []

    def freezes(records: Sequence[Record]) -> dict[str, int]:
        if len(others) < 2:
            others.append(other.append(numbered))
        return numbered(records)

    last = frozen.append(freezes)
    assert [record.seq for record in others] == [0, 1] and last.seq == 2
    assert [record.body["seen"] for record in frozen.read()] == [0, 1, 2]


def test_the_former_lock_no_longer_holds_the_audit(pg_db: PgTestDatabase, name: str) -> None:
    """Un programme d'une version plus ancienne peut encore le tenir."""
    with pg_db.engine.begin() as held:
        held.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": advisory_key("audit_events", name)})
        assert chain(pg_db, name).append(numbered).seq == 0


def test_a_number_always_taken_stops_and_writes_nothing(pg_db: PgTestDatabase, name: str) -> None:
    ours, other = chain(pg_db, name), chain(pg_db, name)

    def overtaken(records: Sequence[Record]) -> dict[str, Any]:
        other.append(numbered)
        return {"ours": True}

    with pytest.raises(ChainBusyError):
        ours.append(overtaken)
    records = ours.read()
    assert 1 <= len(records) <= 6 and all("ours" not in record.body for record in records)


def test_a_builder_that_reads_everything_sees_one_state_only(pg_db: PgTestDatabase, name: str) -> None:
    ours, other = chain(pg_db, name), chain(pg_db, name)
    other.append(numbered)
    seen: list[tuple[int, int]] = []

    def reads(records: Sequence[Record]) -> dict[str, int]:
        if not seen:
            other.append(numbered)  # une ligne de plus, après le compte et avant la lecture entière
        seen.append((len(records), len(list(records))))
        return numbered(records)

    ours.append(reads)
    assert seen == [(1, 1), (2, 2)]


def test_a_lost_answer_leaves_one_line_and_is_never_tried_again(pg_db: PgTestDatabase, name: str) -> None:
    engine = pg_db.as_role("tia_control")
    cuts: list[int] = []

    def cut(connection: Any, cursor: Any, statement: str, *rest: Any) -> None:
        if "INSERT INTO tia.audit_events" in statement and not cuts:
            cuts.append(1)
            raise ConnectionError("réponse perdue après l'écriture")

    event.listen(engine, "after_cursor_execute", cut)
    try:
        with pytest.raises(ConnectionError):
            PgChainedStream(engine, "audit_events", name, retries=SERVICE_RETRIES).append(numbered)
    finally:
        event.remove(engine, "after_cursor_execute", cut)
    assert [record.seq for record in chain(pg_db, name).read()] == [0]


def test_the_event_given_back_is_the_line_of_that_number(pg_db: PgTestDatabase, name: str) -> None:
    log = AuditLog(chain(pg_db, name), FixedClock(NOW), actor="control")
    first, second = log.record("ORDER", "order.first"), log.record("ORDER", "order.second")
    assert log.events() == [first, second] and (first.seq, second.seq) == (0, 1)
    assert verify_audit(chain(pg_db, name)).events == 2
