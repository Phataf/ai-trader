"""Branchements neufs de la racine : entrées sans issue, sorties dues, symboles toujours lus, battement."""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from tests.factories import NOW
from tests.fake_broker_support import FX, GOLD
from tests.unit.test_runtime_broker import NOTHING, REF, Recorder, world
from tests.unit.test_runtime_control_facts import SETTINGS, Sources
from traderia.control.risk.assemble import ExitsDue, UnsettledEntries
from traderia.core.contracts import TradingMode
from traderia.core.ids import uuid7
from traderia.mt5.timestamps import TimestampConvention, TimestampNormalizer
from traderia.runtime.broker import BrokerFactsReader
from traderia.runtime.control_facts import ControlFactsReader
from traderia.storage.db.service_states import BeatStatus, ServiceHeartbeat

pytestmark = pytest.mark.unit


class Known:
    """Rend un fait et note ce qu'on lui demande."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, datetime]] = []
        self.entries = UnsettledEntries(command_ids=(uuid7(),), as_of=NOW, read_at=NOW)
        self.due = ExitsDue(position_tickets=(7,), as_of=NOW, read_at=NOW)

    def unsettled_entries(self, account_ref: str, *, as_of: datetime) -> UnsettledEntries | None:
        self.asked.append((account_ref, as_of))
        return self.entries

    def exits_due(self, account_ref: str, *, as_of: datetime) -> ExitsDue | None:
        self.asked.append((account_ref, as_of))
        return self.due


def facts_reader(**sources: Any) -> ControlFactsReader:
    base = Sources()
    return ControlFactsReader(
        mandates=base,
        owners=base,
        kill_switch=base,
        history=base,
        settings=SETTINGS,
        clock=base.clock,
        **sources,
    )


def test_unsettled_entries_and_due_exits_come_from_their_source_unchanged() -> None:
    known = Known()
    reader = facts_reader(unsettled=known, exits=known)
    assert reader.unsettled_entries(REF, as_of=NOW) is known.entries
    assert reader.exits_due(REF, as_of=NOW) is known.due
    assert known.asked == [(REF, NOW), (REF, NOW)]


def test_without_a_source_nothing_is_known() -> None:
    reader = facts_reader()
    assert reader.unsettled_entries(REF, as_of=NOW) is None
    assert reader.exits_due(REF, as_of=NOW) is None


@pytest.mark.parametrize("always", [frozenset(), frozenset({FX})], ids=["none", "one"])
def test_a_symbol_always_read_gives_an_idle_account_its_photograph(always: frozenset[str]) -> None:
    broker, clock = world()
    port = Recorder(broker, clock)
    reader = BrokerFactsReader(
        account_ref=REF,
        broker=cast(Any, port),
        clock=clock,
        mode=TradingMode.DEMO,
        normalizer=TimestampNormalizer(REF, TimestampConvention.UTC),
        resolve_command=NOTHING.get,
        guardian_magic=None,
        server_clock=None,
        other_accounts=None,
        always_read=always,
    )
    found = reader.broker_facts(REF, None, frozenset())
    assert (found.account is not None) is bool(always)
    assert GOLD not in {symbol for symbol, _ in port.margin_prices}


class Base:
    def __init__(self, failure: Exception | None = None) -> None:
        self.failure = failure
        self.written: list[dict[str, str]] = []

    def begin(self) -> Base:
        if self.failure is not None:
            raise self.failure
        return self

    def __enter__(self) -> Base:
        return self

    def __exit__(self, *_: object) -> None: ...

    def execute(self, statement: object, values: dict[str, str]) -> None:
        assert "current_user" in str(statement)  # la base nomme le service, jamais le service lui-même
        self.written.append(values)


def test_a_heartbeat_is_written_or_said_missing() -> None:
    base = Base()
    assert ServiceHeartbeat(cast(Engine, base)).beat(BeatStatus.DEGRADED)
    assert base.written == [{"status": "degraded"}]
    lost = Base(OperationalError("INSERT", {}, Exception("base perdue")))
    assert not ServiceHeartbeat(cast(Engine, lost)).beat(BeatStatus.RUNNING)
