"""Ouverture du registre d'un compte simulé neuf : ``traderia.control_service.register_opening``.

- Le capital d'ouverture vient **du seul mandat signé** : jamais du solde du compte, jamais d'un réglage.
- Ouvrir deux fois ne change rien. Un montant différent de celui du mandat refuse.
- **Une session, un compte, un mandat** : un registre du même compte sous un autre mandat refuse.
- Un compte qui a déjà vécu (position, ordre, transaction, commande signée) refuse. Un registre perdu ne se rouvre donc
  pas à neuf, ce qui rendrait un budget de perte déjà entamé.
- Un refus n'écrit rien et porte un code fermé, jamais un montant.

``World`` tient lieu de courtier et de registre des mandats. La preuve sur PostgreSQL est dans
``tests/integration/test_pg_register_opening.py``.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from structlog.testing import capture_logs

from tests.control_service_support import (
    CALENDAR,
    LIMITS,
    OPENED,
    A,
    B,
    D,
    World,
    deal,
    refresher_of,
    resting,
    signed,
    weekly,
)
from tests.factories import NOW
from tests.unit.test_compliance_rules import position
from traderia.control_service.outcomes import NotJudgedCode, NotRefreshed, Refreshed
from traderia.control_service.ports import RegisterConflictError, RegisterReading
from traderia.control_service.register_opening import (
    Opening,
    OpeningEnvironmentError,
    OpeningRefusal,
    RegisterOpening,
    RegisterOpeningRefusedError,
)
from traderia.core.contracts import DataOrigin, LedgerEntry, LedgerEntryKind, Mandate, MandateLedgerState
from traderia.core.contracts.enums import DealEntry, DealKind, DealReason, ExecutionOrigin
from traderia.core.provenance import EnvironmentKind

pytestmark = pytest.mark.unit

R = OpeningRefusal


class Registers:
    """Registres par (compte, mandat), vides au départ ; tout ou rien, comme le magasin."""

    def __init__(self) -> None:
        self.books: dict[tuple[str, str], RegisterReading] = {}
        self.writes = 0
        self.fail = ""  # "before" : rien n'est écrit ; "after" : écrit, réponse perdue
        self.conflicts = 0
        self.first_elsewhere = False  # au conflit, un autre a ouvert le même registre

    def mandates(self, account_ref: str) -> frozenset[str]:
        return frozenset(mandate_id for account, mandate_id in self.books if account == account_ref)

    def register(self, account_ref: str, mandate_id: str) -> RegisterReading:
        return self.books.get((account_ref, mandate_id), RegisterReading(entries=(), last_state=None))

    def record(self, entries: Sequence[LedgerEntry], state: MandateLedgerState, *, after: datetime | None) -> None:
        key = (state.account_ref, state.mandate_id)
        if self.fail == "before":
            raise RuntimeError("compte 12345678")
        if self.conflicts:
            self.conflicts -= 1
            if self.first_elsewhere:
                self.books[key] = RegisterReading(entries=tuple(entries), last_state=state)
            raise RegisterConflictError("un autre est passé")
        known = self.register(*key)
        if (known.last_state.as_of if known.last_state else None) != after:
            raise RegisterConflictError("le dernier état n'est plus celui qui a été lu")
        self.books[key] = RegisterReading(entries=(*known.entries, *entries), last_state=state)
        self.writes += 1
        if self.fail == "after":
            raise RuntimeError("réponse perdue")


class Bench:
    def __init__(self, mandate: Mandate | None = None) -> None:
        self.world = World() if mandate is None else World(mandate=mandate)
        self.world.over["command_owners"] = {}  # compte neuf : aucune commande signée
        self.registers = Registers()

    def opening(self, environment: EnvironmentKind = EnvironmentKind.SIMULATION) -> RegisterOpening:
        return RegisterOpening(
            environment=environment,
            registers=self.registers,
            broker=self.world,
            control=self.world,
            clock=self.world.clock,
            calendar=CALENDAR,
            limits=LIMITS,
        )

    def open(self) -> Opening:
        return self.opening().open(A)

    def refused(self, code: OpeningRefusal, cause: NotJudgedCode | None = None) -> None:
        before = dict(self.registers.books)
        with capture_logs() as logs, pytest.raises(RegisterOpeningRefusedError) as raised:
            self.open()
        assert (raised.value.code, raised.value.cause) == (code, cause)
        assert self.registers.books == before
        told = [e for e in logs if e["event"] == "register_opening.refused"]
        assert told == [
            {
                "event": "register_opening.refused",
                "log_level": "error",
                "account_ref": A,
                "code": code.value,
                "cause": None if cause is None else cause.value,
            }
        ]
        assert "12345678" not in str(logs)

    @property
    def book(self) -> RegisterReading:
        return self.registers.register(A, self.world.mandate.mandate_id)


@pytest.fixture
def bench() -> Bench:
    return Bench()


# --- ouverture --------------------------------------------------------------------------------------------------------


def test_the_register_opens_at_the_capital_of_the_signed_mandate(bench: Bench) -> None:
    capital = bench.world.mandate.cycle.capital_reference
    account = bench.world.broker_facts(A, None, frozenset()).account
    assert account is not None and account.balance != capital  # le solde du courtier ne compte pas
    assert bench.open() is Opening.OPENED
    (entry,) = bench.book.entries
    assert (entry.kind, entry.amount, entry.currency) == (LedgerEntryKind.OPENING_CAPITAL, capital, "USD")
    assert (entry.seq, entry.data_origin) == (0, DataOrigin.SIMULATED)
    assert (entry.effective_at, entry.recorded_at) == (OPENED, NOW)  # départ du cycle, écrite maintenant


def test_the_first_state_is_written_with_the_opening(bench: Bench) -> None:
    bench.open()
    state = bench.book.last_state
    assert state is not None and bench.registers.writes == 1
    assert (state.capital_start, state.peak_performance_equity) == (D(100), D(100))
    assert (state.as_of, state.ledger_head_seq) == (NOW, 0)
    assert not state.entries_locked_by_loss_budget


def test_an_opened_register_can_then_be_refreshed(bench: Bench) -> None:
    """Sans ouverture, la mise à jour du registre et tout jugement s'arrêtent sur ``REGISTER_NOT_OPENED``."""

    class Ports(World):
        def register(self, account_ref: str, mandate_id: str) -> RegisterReading:
            return bench.registers.register(account_ref, mandate_id)

        def record(self, entries: Sequence[LedgerEntry], state: MandateLedgerState, *, after: datetime | None) -> None:
            bench.registers.record(entries, state, after=after)

    ports = Ports(over={"command_owners": {}})
    first = refresher_of(ports).refresh(A)
    assert isinstance(first, NotRefreshed) and first.code is NotJudgedCode.REGISTER_NOT_OPENED
    bench.open()
    ports.clock.advance(5)
    assert isinstance(refresher_of(ports).refresh(A), Refreshed)


# --- deux fois --------------------------------------------------------------------------------------------------------


def test_opening_twice_changes_nothing(bench: Bench) -> None:
    bench.open()
    before = dict(bench.registers.books)
    bench.world.clock.advance(3600)
    assert bench.open() is Opening.ALREADY_OPEN
    assert bench.registers.books == before and bench.registers.writes == 1


def test_a_register_that_has_lived_is_left_as_it_is(bench: Bench) -> None:
    """Déjà ouvert : le compte a pu négocier depuis, et rien ne se relit ni ne se réécrit."""
    bench.open()
    bench.world.open()
    bench.world.calls.clear()
    before = dict(bench.registers.books)
    assert bench.open() is Opening.ALREADY_OPEN
    assert bench.registers.books == before
    assert "broker_facts" not in [name for name, _ in bench.world.calls]


# --- montant et mandat ------------------------------------------------------------------------------------------------


def test_an_amount_that_differs_from_the_mandate_refuses(bench: Bench) -> None:
    bench.open()
    bench.world.mandate = signed(version=2, supersedes_version=1, cycle=weekly(capital_reference=D(200)))
    bench.refused(R.CAPITAL_DIFFERS)


def test_a_new_version_with_the_same_capital_keeps_the_register(bench: Bench) -> None:
    bench.open()
    bench.world.mandate = signed(version=2, supersedes_version=1)
    assert bench.open() is Opening.ALREADY_OPEN


@pytest.mark.parametrize("own_is_open", [False, True])
def test_a_register_of_the_same_account_under_another_mandate_refuses(bench: Bench, own_is_open: bool) -> None:
    if own_is_open:
        bench.open()
    other = Bench(signed(mandate_id="m2-demo"))
    other.open()
    bench.registers.books |= other.registers.books
    bench.refused(R.OTHER_MANDATE)


def test_a_register_of_another_account_does_not_matter(bench: Bench) -> None:
    bench.registers.books[(B, "m2-demo")] = RegisterReading(entries=(), last_state=None)
    assert bench.open() is Opening.OPENED


def test_no_mandate_refuses(bench: Bench) -> None:
    bench.world.over["mandate"] = None
    bench.refused(R.MANDATE_MISSING)


def test_an_expired_mandate_opens_nothing(bench: Bench) -> None:
    bench.world.over["mandate_expired"] = True
    bench.refused(R.MANDATE_EXPIRED)


def test_an_expired_mandate_finds_its_register_again(bench: Bench) -> None:
    """Un service relancé après l'échéance doit démarrer : lui seul fermera les positions encore ouvertes."""
    bench.open()
    bench.world.over["mandate_expired"] = True
    assert bench.open() is Opening.ALREADY_OPEN
    assert bench.registers.writes == 1


@pytest.mark.parametrize(
    ("changed", "code"),
    [
        (signed(version=2, supersedes_version=1, cycle=weekly(capital_reference=D(200))), R.CAPITAL_DIFFERS),
        (signed(mandate_id="m2-demo"), R.OTHER_MANDATE),
    ],
    ids=["another-amount", "another-mandate"],
)
def test_an_expired_mandate_that_differs_still_refuses(bench: Bench, changed: Mandate, code: OpeningRefusal) -> None:
    bench.open()
    bench.world.mandate = changed
    bench.world.over["mandate_expired"] = True
    bench.refused(code)


def test_a_mandate_that_does_not_cite_the_account_refuses(bench: Bench) -> None:
    bench.world.mandate = signed(account_refs=(B,))
    bench.refused(R.MANDATE_MISSING)


# --- compte neuf ------------------------------------------------------------------------------------------------------

DEPOSIT = deal(
    None,
    kind=DealKind.BALANCE,
    kind_raw=2,
    entry=DealEntry.NONE,
    reason=DealReason.CLIENT,
    reason_raw=0,
    origin=ExecutionOrigin.MANUAL,
    symbol=None,
    side=None,
    position_ticket=None,
    volume_lots=D(0),
    price=D(0),
    profit=D(500),
)


@pytest.mark.parametrize("trace", ["position", "order", "trade", "deposit", "command"])
def test_an_account_that_has_already_lived_refuses(bench: Bench, trace: str) -> None:
    world = bench.world
    if trace == "position":
        world.account["positions"] = (position(opened_at=NOW - timedelta(hours=1)),)
    elif trace == "order":
        world.orders = (resting(),)
    elif trace == "trade":
        world.deals = (deal(uuid4()),)
    elif trace == "deposit":
        world.deals = (DEPOSIT,)
    else:
        world.over["command_owners"] = {uuid4(): world.mandate.mandate_id}
    bench.refused(R.ACCOUNT_NOT_NEW)


# --- lectures ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("piece", ["resting", "account", "deals", "command_owners"])
def test_a_missing_reading_refuses(bench: Bench, piece: str) -> None:
    bench.world.over[piece] = None
    bench.refused(R.READ_FAILED, NotJudgedCode.READ_FAILED)


@pytest.mark.parametrize("port", ["broker_facts", "register_facts"])
def test_a_reading_that_raises_refuses(bench: Bench, port: str) -> None:
    bench.world.broken = {port}
    bench.refused(R.READ_FAILED, NotJudgedCode.READ_FAILED)


@pytest.mark.parametrize("why", ["stale", "other-account", "netting"])
def test_an_unusable_account_reading_refuses(bench: Bench, why: str) -> None:
    changes: dict[str, dict[str, Any]] = {
        "stale": {"captured_at": NOW - timedelta(seconds=16)},
        "other-account": {"account_ref": B},
        "netting": {"margin_mode_raw": 0, "margin_mode": "RETAIL_NETTING"},  # compte en compensation
    }
    bench.world.account |= changes[why]
    bench.refused(R.READ_FAILED, NotJudgedCode.RISK_INPUT_UNKNOWN)


@pytest.mark.parametrize("origin", [o for o in DataOrigin if o is not DataOrigin.SIMULATED])
def test_an_account_that_is_not_simulated_refuses(bench: Bench, origin: DataOrigin) -> None:
    read = bench.world.broker_facts(A, None, frozenset()).account
    assert read is not None
    bench.world.over["account"] = read.model_copy(update={"data_origin": origin})
    bench.refused(R.READ_FAILED, NotJudgedCode.RISK_INPUT_UNKNOWN)


def test_an_account_that_may_not_trade_still_opens_its_register(bench: Bench) -> None:
    """Comme la mise à jour du registre : ouvrir un registre n'ouvre aucune position."""
    bench.world.account["trade_expert"] = False
    assert bench.open() is Opening.OPENED


@pytest.mark.parametrize(
    ("cycle", "cause"),
    [
        (weekly(starts_at=NOW + timedelta(hours=1)), NotJudgedCode.CYCLE_NOT_STARTED),
        (weekly(end_on_gain_pct=D(10)), NotJudgedCode.MANDATE_UNSUPPORTED),
    ],
    ids=["not-started", "unsupported"],
)
def test_a_cycle_that_cannot_run_now_refuses(cycle: Any, cause: NotJudgedCode) -> None:
    Bench(signed(cycle=cycle)).refused(R.CYCLE_REFUSED, cause)


# --- écriture ---------------------------------------------------------------------------------------------------------


def test_a_write_that_fails_is_told_and_the_next_opening_reads_what_was_written(bench: Bench) -> None:
    for fail, then in (("before", Opening.OPENED), ("after", Opening.ALREADY_OPEN)):
        bench.registers = Registers()
        bench.registers.fail = fail
        with pytest.raises(RegisterOpeningRefusedError) as raised:
            bench.open()
        assert raised.value.code is R.WRITE_FAILED  # écrit ou non : on ne le sait pas
        bench.registers.fail = ""
        assert bench.open() is then
        assert len(bench.book.entries) == 1


def test_a_register_opened_meanwhile_by_another_is_kept(bench: Bench) -> None:
    bench.registers.conflicts, bench.registers.first_elsewhere = 1, True
    assert bench.open() is Opening.ALREADY_OPEN
    assert len(bench.book.entries) == 1


def test_a_second_conflict_stops_without_a_loop(bench: Bench) -> None:
    bench.registers.conflicts = 5
    bench.refused(R.CONFLICT)
    assert bench.registers.conflicts == 3


def test_a_state_without_any_entry_is_a_damaged_register(bench: Bench) -> None:
    bench.open()
    key = (A, bench.world.mandate.mandate_id)
    bench.registers.books[key] = RegisterReading(entries=(), last_state=bench.book.last_state)
    bench.refused(R.REGISTER_DAMAGED)


def test_a_register_that_does_not_start_with_its_opening_is_damaged(bench: Bench) -> None:
    bench.open()
    (entry,) = bench.book.entries
    bench.registers.books[(A, entry.mandate_id)] = RegisterReading(
        entries=(entry.model_copy(update={"kind": LedgerEntryKind.MANUAL_DEPOSIT}),), last_state=bench.book.last_state
    )
    bench.refused(R.REGISTER_DAMAGED)


# --- simulation seulement ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("environment", [kind for kind in EnvironmentKind if kind is not EnvironmentKind.SIMULATION])
def test_only_a_simulation_opens_a_register_this_way(bench: Bench, environment: EnvironmentKind) -> None:
    with pytest.raises(OpeningEnvironmentError, match="SIMULATION"):
        bench.opening(environment)
