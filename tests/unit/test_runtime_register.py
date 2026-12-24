"""Registre virtuel d'un couple (compte, mandat) et propriétaires des commandes (tâche 4.17b, ADR 0044).

``traderia.runtime.register.Register`` implémente ``RegisterPort`` sur le magasin PostgreSQL
(``traderia.storage.db.register``) : il emballe la lecture et traduit le conflit du magasin en
``RegisterConflictError`` ; aucune règle, aucun seuil. Les chemins PostgreSQL sont dans
``tests/integration/test_pg_register.py`` (D14).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import Engine

from tests.contract.test_ledger import state
from tests.factories import NOW
from traderia.control_service.ports import (
    OpeningRegisterPort,
    RegisterConflictError,
    RegisterPort,
    RegisterReading,
)
from traderia.core.contracts import DataOrigin, LedgerEntry, LedgerEntryKind, MandateLedgerState
from traderia.core.signing import chain_hash
from traderia.runtime.register import Register
from traderia.storage.db.records import GENESIS
from traderia.storage.db.register import REGISTER_LOCK_TIMEOUT_SECONDS, PgRegisterStore, RegisterStoreConflictError

pytestmark = pytest.mark.unit


class FakeStore:
    def __init__(self) -> None:
        self.reads: list[tuple[str, str]] = []
        self.writes: list[tuple[tuple[LedgerEntry, ...], MandateLedgerState, datetime | None]] = []
        self.entries: list[LedgerEntry] = []
        self.last: MandateLedgerState | None = None
        self.error: Exception | None = None

    def mandates(self, account_ref: str) -> frozenset[str]:
        return frozenset({f"{account_ref}/m1-demo"})

    def read(self, account_ref: str, mandate_id: str) -> tuple[list[LedgerEntry], MandateLedgerState | None]:
        self.reads.append((account_ref, mandate_id))
        return list(self.entries), self.last

    def write(self, entries: Sequence[LedgerEntry], the_state: MandateLedgerState, *, after: datetime | None) -> None:
        self.writes.append((tuple(entries), the_state, after))
        if self.error is not None:
            raise self.error


def test_the_register_is_a_register_port() -> None:
    port: RegisterPort = Register(FakeStore())
    assert isinstance(port, Register)


def test_the_mandates_of_an_account_are_those_of_the_store() -> None:
    port: OpeningRegisterPort = Register(FakeStore())
    assert port.mandates("xm-demo-a") == {"xm-demo-a/m1-demo"}


def test_reading_wraps_the_stored_entries_and_last_state() -> None:
    store = FakeStore()
    store.last = state()
    reading = Register(store).register("xm-demo-a", "m1-demo")
    assert reading == RegisterReading(entries=(), last_state=store.last)
    assert store.reads == [("xm-demo-a", "m1-demo")]


def test_writing_hands_entries_state_and_the_last_read_instant_to_the_store() -> None:
    store, the_state = FakeStore(), state()
    Register(store).record([], the_state, after=NOW - timedelta(minutes=1))
    assert store.writes == [((), the_state, NOW - timedelta(minutes=1))]


def test_a_store_conflict_becomes_a_register_conflict() -> None:
    store = FakeStore()
    store.error = RegisterStoreConflictError("le dernier état n'est plus celui qui a été lu")
    with pytest.raises(RegisterConflictError, match="dernier état") as raised:
        Register(store).record([], state(), after=None)
    assert isinstance(raised.value.__cause__, RegisterStoreConflictError)


@pytest.mark.parametrize("error", [TimeoutError("verrou"), RuntimeError("base")], ids=["timeout", "other"])
def test_any_other_failure_is_not_a_conflict(error: Exception) -> None:
    """Écrit ou non, on ne le sait pas : le service le note REGISTER_WRITE_FAILED ; jamais « conflit »."""
    store = FakeStore()
    store.error = error
    with pytest.raises(type(error)):
        Register(store).record([], state(), after=None)


# --------------------------------------------------------------------------------------------------- magasin


def test_the_lock_wait_is_bounded_and_short() -> None:
    assert 0 < REGISTER_LOCK_TIMEOUT_SECONDS <= 5


class _Recorder:
    def __init__(self) -> None:
        self.statements: list[str] = []
        self.opened = 0

    @contextmanager
    def connect(self) -> Iterator[_Recorder]:
        self.opened += 1
        yield self

    begin = connect

    def execution_options(self, **_: Any) -> _Recorder:
        return self

    def execute(self, statement: Any, params: Mapping[str, Any] | None = None) -> _Recorder:
        self.statements.append(str(statement))
        return self

    def all(self) -> list[Any]:
        return []

    def first(self) -> None:
        return None


def test_the_mandates_of_an_account_are_only_read() -> None:
    """Une écriture ou un état suffit : un registre abîmé compte aussi."""
    engine = _Recorder()
    assert PgRegisterStore(cast(Engine, engine)).mandates("xm-demo-a") == frozenset()
    [statement] = engine.statements
    assert statement.startswith("SELECT")
    assert "tia.ledger_entries" in statement and "tia.ledger_states" in statement


def test_command_owners_read_the_opening_commands_only() -> None:
    """L'attribution d'une position ne lit que ses entrées (``cycles.deals._owner``) : une commande de gestion
    n'ouvre rien ; la preuve sur PostgreSQL est dans ``test_pg_register.py``."""
    engine = _Recorder()
    assert PgRegisterStore(cast(Engine, engine)).command_owners("xm-demo-a") == {}
    [statement] = engine.statements
    assert "tia.order_commands" in statement and "tia.risk_decisions" in statement
    assert "management_commands" not in statement


def entry(**over: Any) -> LedgerEntry:
    base: dict[str, Any] = dict(
        entry_id=uuid4(),
        seq=0,
        recorded_at=NOW,
        effective_at=NOW,
        account_ref="xm-demo-a",
        mandate_id="m1-demo",
        mandate_version=1,
        cycle_id="continu",
        kind=LedgerEntryKind.OPENING_CAPITAL,
        amount=Decimal("100"),
        currency="USD",
        deal_ticket=None,
        data_origin=DataOrigin.SIMULATED,
        prev_hash=GENESIS,
    )
    base.update(over)
    draft = LedgerEntry.model_validate({**base, "hash": "0" * 64})
    return LedgerEntry.model_validate({**base, "hash": chain_hash(draft)})


@pytest.mark.parametrize("other", [{"account_ref": "xm-demo-b"}, {"mandate_id": "m2-demo"}], ids=["account", "mandate"])
def test_a_write_mixing_couples_is_refused_before_any_connection(other: dict[str, str]) -> None:
    engine = _Recorder()
    store = PgRegisterStore(cast(Engine, engine))
    with pytest.raises(ValueError, match="couple"):
        store.write([entry(**other)], state(), after=None)
    assert engine.opened == 0
