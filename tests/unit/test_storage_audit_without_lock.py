"""Ajout à l'audit sans verrou gardé (``storage.db.streams``) : reprises, bornes, réponse perdue. Double en mémoire ;
les vraies instructions se prouvent dans ``tests/integration/test_pg_audit_without_lock.py``, en CI."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from types import SimpleNamespace, TracebackType
from typing import Any, cast

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from tests.factories import NOW
from traderia.core.ports import FixedClock
from traderia.storage.audit import AuditLog, verify_audit
from traderia.storage.chained_log import Record
from traderia.storage.db.streams import SERVICE_RETRIES, ChainBusyError, PgChainedStream, Retries

pytestmark = pytest.mark.unit


def nothing() -> None:
    return None


class Base:
    """Un seul flux. ``before_insert`` : ce qu'un autre programme fait juste avant l'écriture."""

    def __init__(self) -> None:
        self.rows: list[SimpleNamespace] = []
        self.statements: list[str] = []
        self.options: list[Mapping[str, Any]] = []
        self.before_insert: Callable[[], None] = nothing
        self.answer_lost = False

    @property
    def engine(self) -> Engine:
        return cast(Engine, self)

    def connect(self) -> Base:
        return self

    def execution_options(self, **options: Any) -> Base:
        self.options.append(options)
        return self

    def __enter__(self) -> Base:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None
    ) -> None:
        return None

    @contextmanager
    def begin(self) -> Iterator[Base]:
        yield self

    def execute(self, statement: object, parameters: Mapping[str, Any]) -> Any:
        sql = str(statement)
        self.statements.append(sql)
        if "count(*)" in sql:
            count = len(self.rows)
            return SimpleNamespace(one=lambda: (count, count - 1))
        if "INSERT" in sql:
            return self._insert(parameters)
        if "seq = :q" in sql:
            row = self.rows[parameters["q"]]
            return SimpleNamespace(one=lambda: row)
        return self.rows[: parameters["n"]] if "seq < :n" in sql else None

    def _insert(self, wanted: Mapping[str, Any]) -> SimpleNamespace:
        self.before_insert()
        if wanted["seq"] < len(self.rows):
            return SimpleNamespace(rowcount=0)
        row = {"seq": wanted["seq"], "prev_hash": wanted["prev"], "hash": wanted["hash"], "body_json": wanted["body"]}
        self.rows.append(SimpleNamespace(**row))
        if self.answer_lost:
            raise OperationalError("INSERT", {}, OSError("connexion perdue"))
        return SimpleNamespace(rowcount=1)

    @property
    def inserts(self) -> int:
        return sum("INSERT" in sql for sql in self.statements)


class Time:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def base() -> Base:
    return Base()


@pytest.fixture
def clock() -> Time:
    return Time()


def audit(base: Base, clock: Time, retries: Retries = SERVICE_RETRIES) -> PgChainedStream:
    return PgChainedStream(base.engine, "audit_events", "services.audit", retries=retries, monotonic=clock)


def ours(records: Sequence[Record]) -> dict[str, Any]:
    return {"who": "ours", "seen": len(records)}


def another_writes(base: Base, clock: Time, *, times: int | None = None, seconds: float = 0.0) -> None:
    """Un autre programme prend le numéro juste avant chacune de nos écritures, ``times`` fois au plus."""
    stream, left = audit(base, clock), [times]

    def takes() -> None:
        if left[0] == 0:
            return
        left[0] = None if left[0] is None else left[0] - 1
        clock.now += seconds
        base.before_insert = nothing
        stream.append(lambda records: {"who": "another", "seen": len(records)})
        base.before_insert = takes

    base.before_insert = takes


def written(base: Base) -> list[dict[str, Any]]:
    return [json.loads(row.body_json) for row in base.rows]


def test_the_audit_keeps_no_lock_and_each_statement_commits_alone(base: Base, clock: Time) -> None:
    audit(base, clock).append(ours)
    assert not [sql for sql in base.statements if "lock" in sql.lower()]
    assert base.options == [{"isolation_level": "AUTOCOMMIT"}]


@pytest.mark.parametrize("table", ["document_registry", "loss_budget_journal", "checkpoint_log"])
def test_every_other_chain_keeps_its_lock(base: Base, table: str) -> None:
    PgChainedStream(base.engine, table, "flux").append(ours)
    assert "pg_advisory_xact_lock" in base.statements[0]
    assert base.options == [] and "ON CONFLICT" not in base.statements[-1]


def test_a_number_already_taken_starts_again_from_the_new_head(base: Base, clock: Time) -> None:
    another_writes(base, clock, times=1)
    record = audit(base, clock).append(ours)
    assert written(base) == [{"who": "another", "seen": 0}, {"who": "ours", "seen": 1}]
    assert (record.seq, record.prev) == (1, base.rows[0].hash)
    assert audit(base, clock).read()[-1] == record


def test_five_more_tries_at_most_for_a_service(base: Base, clock: Time) -> None:
    another_writes(base, clock)
    with pytest.raises(ChainBusyError):
        audit(base, clock).append(ours)
    assert [line["who"] for line in written(base)] == ["another"] * 6


def test_no_new_try_after_two_seconds(base: Base, clock: Time) -> None:
    another_writes(base, clock, seconds=0.75)
    with pytest.raises(ChainBusyError):
        audit(base, clock, Retries()).append(ours)
    assert clock.now == 2.25 and "ours" not in {line["who"] for line in written(base)}


def test_a_lost_answer_is_never_tried_again(base: Base, clock: Time) -> None:
    base.answer_lost = True
    with pytest.raises(OperationalError):
        audit(base, clock).append(ours)
    assert base.inserts == 1 and written(base) == [{"who": "ours", "seen": 0}]


def test_a_builder_that_refuses_writes_nothing(base: Base, clock: Time) -> None:
    def refuses(records: Sequence[Record]) -> dict[str, Any]:
        raise ValueError("refus")

    with pytest.raises(ValueError, match="refus"):
        audit(base, clock).append(refuses)
    assert base.inserts == 0


def test_the_event_given_back_is_the_one_that_is_written(base: Base, clock: Time) -> None:
    """La preuve d'une entrée désigne l'événement par son numéro : celui d'un essai perdu n'existe pas."""
    log = AuditLog(audit(base, clock), FixedClock(NOW), actor="control")

    def another() -> None:
        base.before_insert = nothing
        log.record("ORDER", "order.another")

    base.before_insert = another
    event = log.record("ORDER", "order.ours")
    found = log.events()
    assert (event.seq, found[event.seq]) == (1, event)
    assert verify_audit(audit(base, clock)).events == 2
