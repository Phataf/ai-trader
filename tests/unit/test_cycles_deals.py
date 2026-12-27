"""Écritures du registre tirées des transactions (AC1-17) : une fois chacune, relecture comprise ; jamais d'omission."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Any
from uuid import UUID, uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.factories import mandate
from tests.fake_broker_support import (
    COMMENT,
    FX,
    LOGIN,
    PASSWORD,
    SERVER,
    START,
    account,
    close,
    fx_symbol,
    market,
    quote,
)
from tests.unit.test_cycles_ledger_view import facts
from traderia.core.contracts import DataOrigin, DealRecord, LedgerEntry, LedgerEntryKind, Mandate, PositionState, Side
from traderia.core.contracts.enums import DealEntry, DealKind, DealReason, ExecutionOrigin, TradingMode
from traderia.core.contracts.ledger import GENESIS_HASH
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerOrderType, FixedClock
from traderia.core.signing import chain_hash
from traderia.cycles import deals as deals_module
from traderia.cycles.deals import (
    AccountKey,
    DealBook,
    DealCode,
    DealLedgerError,
    check_positions,
    new_entries,
    opening_entry,
    read_deals,
    trades_today,
)
from traderia.cycles.ledger_view import LedgerCarry, last_loss_at, ledger_state
from traderia.cycles.schedule import CycleWindow
from traderia.mt5 import translate
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.timestamps import TimestampConvention, TimestampNormalizer

pytestmark = pytest.mark.unit

K = LedgerEntryKind
D = Decimal
ACCOUNT = AccountKey(account_ref="sim-test", login=LOGIN, server=SERVER, currency="USD")
MANDATE_ID = "m1-demo"
COMMAND = uuid7()
OWNERS = {COMMAND: MANDATE_ID}
OPENED = START + timedelta(minutes=1)
WINDOW = CycleWindow("weekly-20270104", 0, OPENED, START + timedelta(days=7))
AS_OF = START + timedelta(hours=12)


def m(**over: Any) -> Mandate:
    return mandate(**{"account_refs": ("sim-test",), "mandate_id": MANDATE_ID, **over})


_tickets = iter(range(500, 10**9))


def deal(**over: Any) -> DealRecord:
    """Entrée de la passerelle, puis ce que le test change."""
    at: datetime = over.pop("at", START + timedelta(hours=1))
    base: dict[str, Any] = {
        "record_id": uuid7(),
        "recorded_at": at,
        "account_ref": ACCOUNT.account_ref,
        "mode": TradingMode.DEMO,
        "login": LOGIN,
        "server": SERVER,
        "deal_ticket": next(_tickets),
        "position_ticket": 7,
        "kind": DealKind.TRADE,
        "kind_raw": 0,
        "entry": DealEntry.IN,
        "reason": DealReason.EXPERT,
        "reason_raw": 3,
        "origin": ExecutionOrigin.GATEWAY,
        "command_id": COMMAND,
        "symbol": FX,
        "side": Side.BUY,
        "volume_lots": D("0.02"),
        "price": D("1.1"),
        "currency": "USD",
        "executed_at": at,
        "time_msc": int(at.timestamp() * 1000),
        "data_origin": DataOrigin.SIMULATED,
    }
    return DealRecord.model_validate({**base, **over})


def stop_out(profit: str = "-2", **over: Any) -> DealRecord:
    """Sortie par le stop, exécutée par le courtier : sans commande, rattachée par sa position."""
    base: dict[str, Any] = {
        "entry": DealEntry.OUT,
        "reason": DealReason.SL,
        "reason_raw": 4,
        "origin": ExecutionOrigin.BROKER,
        "command_id": None,
        "side": Side.SELL,
        "profit": D(profit),
        "at": START + timedelta(hours=2),
    }
    return deal(**{**base, **over})


def cash(amount: str, **over: Any) -> DealRecord:
    base: dict[str, Any] = {
        "kind": DealKind.BALANCE,
        "kind_raw": 2,
        "entry": DealEntry.NONE,
        "origin": ExecutionOrigin.MANUAL,
        "reason": DealReason.CLIENT,
        "reason_raw": 0,
        "command_id": None,
        "position_ticket": None,
        "symbol": None,
        "side": None,
        "volume_lots": D(0),
        "price": D(0),
        "profit": D(amount),
    }
    return deal(**{**base, **over})


def book(*deals: DealRecord, owners: dict[UUID, str] | None = None, as_of: datetime = AS_OF) -> DealBook:
    return read_deals(
        deals,
        account=ACCOUNT,
        mandate_id=MANDATE_ID,
        owners=OWNERS if owners is None else owners,
        opened_at=OPENED,
        as_of=as_of,
    )


def opening(**over: Any) -> LedgerEntry:
    return opening_entry(mandate=m(**over), account=ACCOUNT, window=WINDOW, opened_at=OPENED, recorded_at=OPENED)


def write(
    register: list[LedgerEntry], *deals: DealRecord, window: CycleWindow = WINDOW, at: datetime = AS_OF
) -> list[LedgerEntry]:
    """Une passe de lecture : rend les seules écritures nouvelles et les ajoute au registre."""
    added = new_entries(book(*deals, as_of=at), register=register, mandate=m(), window=window, recorded_at=at)
    register.extend(added)
    return list(added)


def refused(code: DealCode, call: Callable[[], object]) -> None:
    with pytest.raises(DealLedgerError) as caught:
        call()
    assert caught.value.code is code


# --- ouverture ------------------------------------------------------------------------------------------------------


def test_the_register_opens_with_the_reference_capital_of_the_mandate() -> None:
    first = opening()
    assert (first.seq, first.prev_hash, first.kind, first.amount) == (0, GENESIS_HASH, K.OPENING_CAPITAL, D(100))
    assert (first.account_ref, first.mandate_id, first.cycle_id) == ("sim-test", MANDATE_ID, WINDOW.cycle_id)
    assert first.hash == chain_hash(first) and first.data_origin is DataOrigin.SIMULATED
    assert first == opening()  # relue, elle est identique : jamais deux ouvertures


def test_a_mandate_that_does_not_cite_the_account_opens_nothing() -> None:
    refused(DealCode.FOREIGN, lambda: opening(account_refs=("xm-demo-b",)))


def test_a_register_opened_after_its_first_cycle_started_is_refused() -> None:
    late = OPENED + timedelta(seconds=1)
    refused(
        DealCode.BEFORE_OPENING,
        lambda: opening_entry(mandate=m(), account=ACCOUNT, window=WINDOW, opened_at=late, recorded_at=late),
    )


# --- une transaction, ses écritures ---------------------------------------------------------------------------------


def test_a_round_trip_gives_one_entry_per_family() -> None:
    register = [opening()]
    added = write(register, deal(commission=D("-0.1")), stop_out(commission=D("-0.1"), swap=D("-0.3"), fee=D("-0.05")))
    assert [(e.kind, e.amount) for e in added] == [
        (K.COMMISSION, D("-0.1")),
        (K.REALIZED_PNL, D(-2)),
        (K.COMMISSION, D("-0.1")),
        (K.SWAP, D("-0.3")),
        (K.FEE, D("-0.05")),
    ]
    assert len({e.trade_id for e in added}) == 1 and added[0].trade_id is not None
    assert len({e.entry_id for e in register}) == len(register)
    assert [e.seq for e in register] == list(range(6))
    assert all(e.hash == chain_hash(e) for e in register)
    assert all(b.prev_hash == a.hash for a, b in pairwise(register))


def test_a_break_even_exit_still_leaves_its_result() -> None:
    added = write([opening()], deal(), stop_out("0"))
    assert [(e.kind, e.amount) for e in added] == [(K.REALIZED_PNL, D(0))]


def test_two_positions_are_two_trades() -> None:
    added = write([opening()], deal(), stop_out(), deal(position_ticket=8), stop_out("3", position_ticket=8))
    assert len({e.trade_id for e in added}) == 2


def test_a_manual_or_guardian_exit_counts_for_the_position_it_closes() -> None:
    for origin in (ExecutionOrigin.MANUAL, ExecutionOrigin.GUARDIAN, ExecutionOrigin.UNKNOWN):
        added = write([opening()], deal(), stop_out("-1.5", origin=origin))
        assert [e.amount for e in added] == [D("-1.5")]


def test_deposits_and_withdrawals_are_flows_never_performance() -> None:
    added = write([opening()], cash("50"), cash("-20"))
    assert [(e.kind, e.amount) for e in added] == [(K.MANUAL_DEPOSIT, D(50)), (K.MANUAL_WITHDRAWAL, D(-20))]
    assert not any(e.is_performance for e in added)


def test_a_flow_before_the_opening_is_reported_not_counted() -> None:
    funding = cash("10000", at=START)
    read = book(funding)
    assert read.before_opening == (funding.deal_ticket,)
    assert new_entries(read, register=[opening()], mandate=m(), window=WINDOW, recorded_at=AS_OF) == ()


# --- exactement une fois --------------------------------------------------------------------------------------------


def test_reading_again_adds_nothing() -> None:
    register, deals = [opening()], (deal(commission=D("-0.1")), stop_out(), cash("5"))
    assert len(write(register, *deals)) == 3
    assert write(register, *deals) == []
    assert write(register, *deals, at=AS_OF + timedelta(hours=1)) == []


def test_a_write_cut_in_the_middle_is_completed_with_the_same_entries() -> None:
    deals = (deal(commission=D("-0.1")), stop_out(swap=D("-0.3")))
    whole = [opening()]
    write(whole, *deals)
    for cut in range(1, len(whole)):
        register = whole[:cut]
        write(register, *deals)
        assert register == whole  # mêmes identifiants : la clé de la base refuse un doublon


def test_the_same_deal_read_twice_counts_once_and_two_contents_are_refused() -> None:
    entry, exit_ = deal(), stop_out()
    again = exit_.model_copy(update={"record_id": uuid7(), "recorded_at": AS_OF})
    assert len(write([opening()], entry, exit_, again)) == 1
    other = exit_.model_copy(update={"profit": D(-9)})
    refused(DealCode.CONTRADICTION, lambda: book(entry, exit_, other))


def test_a_booked_deal_that_changes_is_refused() -> None:
    entry, exit_ = deal(), stop_out()
    register = [opening()]
    write(register, entry, exit_)
    changed = exit_.model_copy(update={"profit": D("-1.9")})
    refused(DealCode.CONTRADICTION, lambda: write(register, entry, changed))


def test_a_booked_deal_missing_from_the_reading_is_refused() -> None:
    entry, exit_ = deal(commission=D("-0.1")), stop_out()
    register = [opening()]
    write(register, entry, exit_)
    refused(DealCode.HISTORY_INCOMPLETE, lambda: write(register, entry))


def test_a_register_that_already_counts_a_deal_twice_is_refused() -> None:
    entry, exit_ = deal(), stop_out()
    register = [opening()]
    write(register, entry, exit_)
    last = register[-1]
    twin = last.model_copy(update={"entry_id": uuid4(), "seq": last.seq + 1, "prev_hash": last.hash, "hash": None})
    register.append(twin.model_copy(update={"hash": chain_hash(twin)}))
    refused(DealCode.CONTRADICTION, lambda: write(register, entry, exit_))


def test_a_correction_is_not_a_second_count() -> None:
    entry, exit_ = deal(), stop_out()
    register = [opening()]
    write(register, entry, exit_)
    last = register[-1]
    fix = LedgerEntry.model_validate(
        {
            **last.model_dump(exclude={"hash"}),
            "entry_id": uuid4(),
            "seq": last.seq + 1,
            "prev_hash": last.hash,
            "kind": K.CORRECTION,
            "corrected_kind": K.REALIZED_PNL,
            "corrects_entry_id": last.entry_id,
            "amount": D("0.5"),
        }
    )
    register.append(fix.model_copy(update={"hash": chain_hash(fix)}))
    assert write(register, entry, exit_) == []


def test_a_manual_flow_without_its_deal_is_refused() -> None:
    """Sans ticket, on ne sait pas si le dépôt constaté au courtier est le même : il pourrait compter deux fois."""
    register = [opening()]
    write(register, cash("50"))
    last = register[-1].model_copy(update={"deal_ticket": None, "hash": None})
    register[-1] = last.model_copy(update={"hash": chain_hash(last)})
    refused(DealCode.CONTRADICTION, lambda: write(register, cash("50")))


def test_a_late_deal_goes_to_the_open_cycle_with_its_own_date() -> None:
    entry, exit_ = deal(), stop_out()
    following = CycleWindow("weekly-20270111", 1, WINDOW.started_at + timedelta(days=7), None)
    register = [opening()]
    added = write(register, entry, exit_, window=following, at=following.started_at + timedelta(hours=1))
    assert [(e.cycle_id, e.effective_at) for e in added] == [(following.cycle_id, exit_.executed_at)]


def test_a_recording_before_the_cycle_is_refused() -> None:
    later = replace(WINDOW, started_at=AS_OF + timedelta(seconds=1))
    refused(DealCode.FUTURE, lambda: write([opening()], deal(), stop_out(), window=later))


# --- jamais d'omission silencieuse ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"origin": ExecutionOrigin.MANUAL, "command_id": None},
        {"origin": ExecutionOrigin.UNKNOWN, "command_id": None},
        {"origin": ExecutionOrigin.GUARDIAN, "command_id": None},
        {"command_id": uuid7()},  # commande inconnue
        {"origin": ExecutionOrigin.MANUAL},  # faite à la main, même si elle cite une commande
    ],
)
def test_an_unattributed_entry_is_refused(change: dict[str, Any]) -> None:
    refused(DealCode.UNATTRIBUTED, lambda: book(deal(**change)))
    refused(DealCode.UNATTRIBUTED, lambda: book(deal(), stop_out(), deal(position_ticket=8, **change)))


def test_a_position_enlarged_from_outside_is_refused() -> None:
    by_hand = deal(origin=ExecutionOrigin.MANUAL, command_id=None)
    refused(DealCode.UNATTRIBUTED, lambda: book(deal(), by_hand))


def test_a_position_shared_by_two_mandates_is_refused() -> None:
    other = uuid7()
    owners = {**OWNERS, other: "m2-demo"}
    refused(DealCode.UNATTRIBUTED, lambda: book(deal(), deal(command_id=other), owners=owners))


def test_an_exit_without_its_entry_is_refused() -> None:
    refused(DealCode.HISTORY_INCOMPLETE, lambda: book(stop_out()))


def test_more_volume_closed_than_opened_is_refused() -> None:
    refused(DealCode.HISTORY_INCOMPLETE, lambda: book(deal(), stop_out(volume_lots=D("0.03"))))


def test_another_symbol_or_side_on_the_same_position_is_refused() -> None:
    refused(DealCode.CONTRADICTION, lambda: book(deal(), stop_out(symbol="TESTGOLD")))
    refused(DealCode.CONTRADICTION, lambda: book(deal(), stop_out(side=Side.BUY)))
    refused(DealCode.CONTRADICTION, lambda: book(deal(), deal(side=Side.SELL)))


def test_a_position_of_another_mandate_is_named_not_counted() -> None:
    other = uuid7()
    entry = deal(position_ticket=8, command_id=other, commission=D("-0.1"))
    read = book(deal(), stop_out(), entry, owners={**OWNERS, other: "m0-demo"})
    assert read.other_mandates == (entry.deal_ticket,)
    added = new_entries(read, register=[opening()], mandate=m(), window=WINDOW, recorded_at=AS_OF)
    assert [e.amount for e in added] == [D(-2)]


def test_a_foreign_position_closed_before_the_opening_is_named_not_counted() -> None:
    old = [
        deal(at=START, origin=ExecutionOrigin.MANUAL, command_id=None),
        stop_out(at=START + timedelta(seconds=30)),
    ]
    assert book(*old).before_opening == tuple(d.deal_ticket for d in old)
    refused(DealCode.UNATTRIBUTED, lambda: book(old[0]))  # encore ouverte
    refused(DealCode.UNATTRIBUTED, lambda: book(old[0], stop_out()))  # fermée après l'ouverture


def test_a_position_of_the_mandate_opened_before_its_register_is_refused() -> None:
    refused(DealCode.BEFORE_OPENING, lambda: book(deal(at=START), stop_out()))


@pytest.mark.parametrize(
    "kind",
    [
        DealKind.CREDIT,
        DealKind.BONUS,
        DealKind.CHARGE,
        DealKind.CORRECTION,
        DealKind.COMMISSION,
        DealKind.INTEREST,
        DealKind.OTHER,
    ],
)
def test_an_operation_without_a_decided_family_is_refused(kind: DealKind) -> None:
    refused(DealCode.NO_FAMILY, lambda: book(cash("-1", kind=kind, origin=ExecutionOrigin.BROKER)))


def test_a_balance_operation_with_fees_is_refused() -> None:
    refused(DealCode.NO_FAMILY, lambda: book(cash("50", fee=D("-1"))))


def test_a_netting_reversal_is_refused() -> None:
    refused(DealCode.UNSUPPORTED, lambda: book(deal(), stop_out(entry=DealEntry.INOUT)))


@pytest.mark.parametrize("change", [{"account_ref": "sim-other"}, {"login": LOGIN + 1}, {"server": "Other-Demo"}])
def test_a_deal_of_another_account_is_refused(change: dict[str, Any]) -> None:
    refused(DealCode.FOREIGN, lambda: book(deal(**change)))


def test_another_currency_and_a_future_deal_are_refused() -> None:
    refused(DealCode.CURRENCY, lambda: book(deal(currency="EUR")))
    refused(DealCode.FUTURE, lambda: book(deal(at=AS_OF + timedelta(milliseconds=1))))
    assert book(deal(at=AS_OF)).own


def test_a_register_of_another_account_or_mandate_is_refused() -> None:
    read = book(deal(), stop_out())
    for change in ({"account_ref": "sim-other"}, {"mandate_id": "m2-demo"}, {"currency": "EUR"}):
        first = opening().model_copy(update={**change, "hash": None})
        register = [first.model_copy(update={"hash": chain_hash(first)})]
        refused(
            DealCode.FOREIGN,
            lambda register=register: new_entries(  # type: ignore[misc]
                read, register=register, mandate=m(), window=WINDOW, recorded_at=AS_OF
            ),
        )
    refused(DealCode.FOREIGN, lambda: new_entries(read, register=[], mandate=m(), window=WINDOW, recorded_at=AS_OF))


def test_a_register_opened_at_another_instant_than_the_reading_is_refused() -> None:
    first = opening_entry(mandate=m(), account=ACCOUNT, window=WINDOW, opened_at=START, recorded_at=START)
    refused(DealCode.BEFORE_OPENING, lambda: write([first], deal(), stop_out()))


def test_a_broken_register_is_refused() -> None:
    register = [opening()]
    write(register, deal(), stop_out())
    register[1] = register[1].model_copy(update={"amount": D(5)})
    refused(DealCode.CONTRADICTION, lambda: write(register, deal(), stop_out()))


def test_no_refusal_writes_an_amount_or_an_account() -> None:
    with pytest.raises(DealLedgerError) as caught:
        book(deal(login=LOGIN + 1, profit=D("12.34")))
    assert str(LOGIN + 1) not in str(caught.value) and "12.34" not in str(caught.value)


# --- positions ouvertes : l'historique en retard ne cache pas une perte ---------------------------------------------


def position(**over: Any) -> PositionState:
    base: dict[str, Any] = {
        "position_ticket": 7,
        "symbol": FX,
        "side": Side.BUY,
        "volume_lots": D("0.02"),
        "open_price": D("1.1"),
        "stop_loss": D("1.099"),
        "opened_at": START + timedelta(hours=1),
        "magic": 1,
        "profit": D(0),
        "swap": D(0),
    }
    return PositionState.model_validate({**base, **over})


def test_the_positions_of_the_broker_match_the_deals() -> None:
    check_positions(book(deal()), [position()])
    check_positions(book(deal(), stop_out(volume_lots=D("0.01"))), [position(volume_lots=D("0.01"))])
    check_positions(book(deal(), stop_out()), [])


@pytest.mark.parametrize(
    "positions",
    [
        [],  # fermée au courtier, sortie pas encore dans l'historique : la perte n'est comptée nulle part
        [position(volume_lots=D("0.01"))],
        [position(side=Side.SELL)],
        [position(symbol="TESTGOLD")],
        [position(), position(position_ticket=8)],
        [position(), position()],
    ],
)
def test_a_difference_with_the_broker_is_refused(positions: list[PositionState]) -> None:
    read = book(deal())
    refused(DealCode.HISTORY_INCOMPLETE, lambda: check_positions(read, positions))


def test_the_open_position_of_another_mandate_is_checked_too() -> None:
    other = uuid7()
    read = book(deal(command_id=other), owners={other: "m0-demo"})
    check_positions(read, [position()])
    refused(DealCode.HISTORY_INCOMPLETE, lambda: check_positions(read, []))


# --- trades du jour, dernière perte ---------------------------------------------------------------------------------


def test_trades_of_the_day_count_positions_opened_today() -> None:
    day = START.replace(hour=0)
    deals = [
        deal(position_ticket=1, at=day + timedelta(hours=9)),
        deal(position_ticket=1, at=day + timedelta(hours=9, seconds=1)),  # exécution partielle : un seul trade
        deal(position_ticket=2, at=day + timedelta(hours=10)),
        stop_out(position_ticket=2, at=day + timedelta(hours=11)),  # fermée : elle compte encore
        deal(position_ticket=3, at=day + timedelta(days=1)),
    ]
    read = book(*deals, as_of=day + timedelta(days=1, hours=1))
    assert trades_today(read, as_of=day + timedelta(hours=23)) == 2
    assert trades_today(read, as_of=day + timedelta(days=1, hours=1)) == 1
    assert trades_today(read, as_of=day + timedelta(days=2)) == 0


def test_the_day_of_the_limit_starts_at_midnight_utc() -> None:
    midnight = datetime(2027, 1, 5, tzinfo=UTC)
    read = book(
        deal(position_ticket=1, at=midnight - timedelta(milliseconds=1)),
        deal(position_ticket=2, at=midnight),
        as_of=midnight + timedelta(minutes=30),
    )
    assert trades_today(read, as_of=midnight - timedelta(milliseconds=1)) == 1
    assert trades_today(read, as_of=midnight) == 1
    assert trades_today(read, as_of=midnight + timedelta(hours=23, minutes=59)) == 1
    with pytest.raises(ValueError, match="UTC"):
        trades_today(read, as_of=midnight.replace(tzinfo=None))


def test_the_day_of_the_limit_does_not_read_the_cycle_calendar() -> None:
    """Déplacer les bornes des cycles ne doit changer aucune limite de risque (règle absolue 12)."""
    assert "calendar" not in inspect.signature(trades_today).parameters
    assert "CycleCalendar" not in vars(deals_module)


def test_a_trade_of_another_mandate_is_not_a_trade_of_this_one() -> None:
    other = uuid7()
    read = book(deal(command_id=other), owners={other: "m0-demo"})
    assert trades_today(read, as_of=AS_OF) == 0


def test_the_last_loss_is_the_most_recent_losing_trade() -> None:
    register = [opening()]
    assert last_loss_at(register) is None
    deals = [
        deal(),
        stop_out(at=START + timedelta(hours=2)),
        deal(position_ticket=8, at=START + timedelta(hours=3)),
        stop_out("4", position_ticket=8, at=START + timedelta(hours=4)),
    ]
    write(register, *deals)
    assert last_loss_at(register) == START + timedelta(hours=2)
    deals += [
        deal(position_ticket=9, at=START + timedelta(hours=5)),
        stop_out(
            "0.1", position_ticket=9, commission=D("-0.2"), at=START + timedelta(hours=6)
        ),  # gain brut, perte nette
    ]
    write(register, *deals)
    assert last_loss_at(register) == START + timedelta(hours=6)


def test_the_book_names_the_trades_still_open() -> None:
    deals = [
        deal(position_ticket=1),
        deal(position_ticket=2),
        stop_out("0.5", position_ticket=2, volume_lots=D("0.01")),
    ]
    other = uuid7()
    deals.append(deal(position_ticket=3, command_id=other))
    owners = {**OWNERS, other: "m0-demo"}
    added = new_entries(
        book(*deals, owners=owners), register=[opening()], mandate=m(), window=WINDOW, recorded_at=AS_OF
    )
    running = book(*deals, owners=owners).open_trades
    assert len(running) == 2 and {e.trade_id for e in added} < running  # l'autre mandat n'y est pas
    closing = stop_out("0.5", position_ticket=2, volume_lots=D("0.01"))
    assert len(book(*deals, closing, owners=owners).open_trades) == 1


def test_a_small_partial_gain_does_not_end_a_losing_streak() -> None:
    register = [opening()]
    deals = [
        deal(position_ticket=1),
        stop_out(position_ticket=1),
        deal(position_ticket=2, at=START + timedelta(hours=3)),
        stop_out("0.1", position_ticket=2, volume_lots=D("0.01"), at=START + timedelta(hours=4)),
    ]
    write(register, *deals)
    assert state_of(register, book(*deals)).consecutive_losses == 1
    deals.append(stop_out("0.1", position_ticket=2, volume_lots=D("0.01"), at=START + timedelta(hours=5)))
    write(register, *deals)
    assert state_of(register, book(*deals)).consecutive_losses == 0


def test_a_partial_loss_already_dates_the_last_loss() -> None:
    register = [opening()]
    write(register, deal(), stop_out("-0.5", volume_lots=D("0.01")))
    assert last_loss_at(register) == START + timedelta(hours=2)


def test_an_open_position_is_not_a_lost_trade() -> None:
    """Sa commission d'entrée est déjà payée, mais elle n'a pas encore de résultat."""
    register = [opening()]
    entry = deal(commission=D("-0.1"))
    write(register, entry)
    assert last_loss_at(register) is None
    assert state_of(register, book(entry)).consecutive_losses == 0


def state_of(register: list[LedgerEntry], read: DealBook, *, at: datetime = AS_OF) -> Any:
    return ledger_state(
        entries=register,
        mandate=m(),
        window=WINDOW,
        snapshot=facts(as_of=at, open_trades=read.open_trades),
        carry=LedgerCarry(),
    )


# --- bout en bout sur le faux courtier ------------------------------------------------------------------------------


def records(broker: FakeBroker, *, at: datetime, commands: dict[str, UUID]) -> list[DealRecord]:
    """Ce que la passerelle écrirait au journal : mêmes traductions, provenance SIMULATED."""
    return [
        translate.deal_record(
            raw,
            source=broker,
            mode=TradingMode.DEMO,
            account_ref=ACCOUNT.account_ref,
            login=LOGIN,
            server=SERVER,
            currency="USD",
            record_id=uuid7(),
            recorded_at=at,
            normalizer=TimestampNormalizer(ACCOUNT.account_ref, TimestampConvention.UTC),
            resolve_command=commands.get,
        )
        for raw in broker.history_deals(0, 2**33)
    ]


def test_the_register_follows_the_balance_of_the_fake_broker() -> None:
    """Ordre, fermeture partielle, swap de nuit, stop : à chaque étape, solde du registre = solde du courtier."""
    clock = FixedClock(OPENED)
    broker = FakeBroker(
        clock=clock,
        account=account(),
        symbols=(fx_symbol(commission_per_lot=D(7)),),
        server_offset_seconds=0,
    )
    broker.connect(LOGIN, SERVER, PASSWORD)
    register = [opening()]
    normalizer = TimestampNormalizer(ACCOUNT.account_ref, TimestampConvention.UTC)

    def step() -> Any:
        at = clock.now()
        deals = records(broker, at=at, commands={COMMENT: COMMAND})
        added = write(register, *deals, at=at)
        assert write(register, *deals, at=at) == []
        read = book(*deals, as_of=at)
        check_positions(read, [translate.position_state(p, normalizer, source=broker) for p in broker.positions()])
        state = state_of(register, read, at=at)
        assert state.balance == broker.account_info().balance
        return added, state, read

    quote(broker, "1.10000", "1.10010")
    broker.send(market(BrokerOrderType.BUY, "0.04", sl="1.09000"))
    added, state, read = step()
    assert [e.kind for e in added] == [K.COMMISSION] and state.consecutive_losses == 0
    assert trades_today(read, as_of=clock.now()) == 1

    ticket = broker.positions()[0].ticket
    clock.advance(3600)
    quote(broker, "1.10100", "1.10110")
    broker.send(close(ticket, BrokerOrderType.SELL, "0.01"))
    added, _, _ = step()
    assert [e.kind for e in added] == [K.REALIZED_PNL, K.COMMISSION] and added[0].amount > 0

    clock.advance(86400)
    quote(broker, "1.08900", "1.08910")  # la nuit est passée, puis le stop est touché
    assert broker.positions() == ()
    added, state, read = step()
    assert {e.kind for e in added} == {K.REALIZED_PNL, K.COMMISSION, K.SWAP}
    assert state.consecutive_losses == 1 and last_loss_at(register) == added[0].effective_at
    assert trades_today(read, as_of=clock.now()) == 0


def test_a_position_opened_by_hand_on_the_fake_broker_stops_the_register() -> None:
    clock = FixedClock(OPENED)
    broker = FakeBroker(clock=clock, account=account(), symbols=(fx_symbol(),), server_offset_seconds=0)
    broker.connect(LOGIN, SERVER, PASSWORD)
    quote(broker, "1.10000", "1.10010")
    broker.inject_position(FX, Side.BUY, D("0.01"))
    deals = records(broker, at=clock.now(), commands={COMMENT: COMMAND})
    refused(DealCode.UNATTRIBUTED, lambda: book(*deals, as_of=clock.now()))


# --- propriété ------------------------------------------------------------------------------------------------------

MONEY = st.decimals(min_value=-20, max_value=20, places=2)


@settings(max_examples=300, deadline=None)
@given(
    trades=st.lists(st.tuples(MONEY, MONEY, MONEY, MONEY), min_size=1, max_size=8),
    cuts=st.lists(st.integers(min_value=0, max_value=16), max_size=4),
)
def test_every_amount_is_booked_exactly_once_whatever_the_readings(
    trades: list[tuple[Decimal, Decimal, Decimal, Decimal]], cuts: list[int]
) -> None:
    deals: list[DealRecord] = []
    for index, (profit, commission, swap, fee) in enumerate(trades):
        at = START + timedelta(minutes=10 * index + 5)
        deals.append(deal(position_ticket=index + 1, at=at, commission=commission))
        deals.append(stop_out(str(profit), position_ticket=index + 1, at=at + timedelta(minutes=2), swap=swap, fee=fee))
    register = [opening()]
    for cut in [*sorted(min(c, len(deals)) for c in cuts), len(deals)]:
        write(register, *deals[:cut])
    assert sum((e.amount for e in register[1:]), D(0)) == sum((d.net_amount for d in deals), D(0))
    assert state_of(register, book(*deals)).mandate_net_performance == sum((d.net_amount for d in deals), D(0))
