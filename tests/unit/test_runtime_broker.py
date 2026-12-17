"""Lecteur des faits du courtier de la racine de composition (ADR 0044, tâche 4.17a).

Il ne fait que lire le port du connecteur (``core.ports.BrokerPort``) dans l'ordre exigé par ``BrokerFactsPort`` et
convertir par ``traderia.mt5.translate`` : aucune décision, aucune valeur par défaut. Une lecture qui échoue rend
``None`` ; le refus qui en découle se décide dans ``control``. Tout est ``SIMULATED`` (``FakeBroker``).
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.control_path_support import Path
from tests.fake_broker_support import FX, GOLD, MAGIC, START, fx_symbol, gold_symbol, make_broker
from traderia.control.risk.assemble import MarginReading
from traderia.control_service.ports import BrokerFacts, BrokerFactsPort, RestingOrder
from traderia.core.contracts import AccountSnapshot, DealRecord, ServerClockSample, Side, TradingMode
from traderia.core.contracts.enums import DealReason, ExecutionOrigin
from traderia.core.ids import order_comment, uuid7
from traderia.core.ports import (
    BrokerDisconnectedError,
    BrokerOrderType,
    BrokerRequest,
    DealReasonRaw,
    FixedClock,
    TradeAction,
)
from traderia.core.provenance import ProvenanceError
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.timestamps import ClockError, TimestampNormalizer
from traderia.runtime.broker import BrokerFactsReader

pytestmark = pytest.mark.unit

D = Decimal
REF = "xm-demo-test"
OTHER = "xm-demo-other"
NOTHING: dict[str, UUID] = {}


class Recorder:
    """Relaie le vrai port, note chaque appel et avance l'horloge d'une seconde à chacun. Peut faire échouer un appel.
    Tout envoi, toute vérification d'ordre et toute session échouent le test."""

    def __init__(self, broker: FakeBroker, clock: FixedClock) -> None:
        self.broker = broker
        self.clock = clock
        self.calls: list[str] = []
        self.margin_prices: dict[tuple[str, BrokerOrderType], Decimal] = {}
        self.failing: dict[str, BaseException] = {}

    @property
    def data_origin(self) -> Any:
        return self.broker.data_origin

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name in {"send", "check", "connect", "disconnect"}:
            raise AssertionError(f"le lecteur ne doit jamais appeler {name}")
        target = getattr(self.broker, name)

        def call(*args: Any, **kwargs: Any) -> Any:
            self.calls.append(name)
            self.clock.advance(1)
            failure = self.failing.get(name)
            if failure is not None:
                raise failure
            if name == "calc_margin":
                order_type, symbol, _, price = args
                self.margin_prices[(symbol, order_type)] = price
            return target(*args, **kwargs)

        return call


def world(*, symbols: tuple[Any, ...] | None = None) -> tuple[FakeBroker, FixedClock]:
    clock = FixedClock(START)
    broker = make_broker(clock, symbols=symbols or (fx_symbol(), gold_symbol()))
    broker.push_tick(FX, D("1.08000"), D("1.08010"))
    broker.push_tick(GOLD, D("2000.00"), D("2000.20"))
    return broker, clock


def reader_of(
    port: Any,
    clock: FixedClock,
    *,
    mode: TradingMode = TradingMode.DEMO,
    comments: dict[str, UUID] | None = None,
    server_clock: Callable[[], ServerClockSample | None] | None = None,
    other_accounts: Callable[[frozenset[str]], tuple[AccountSnapshot, ...] | None] | None = None,
) -> BrokerFactsReader:
    return BrokerFactsReader(
        account_ref=REF,
        broker=port,
        clock=clock,
        mode=mode,
        normalizer=TimestampNormalizer(REF),
        resolve_command=(comments if comments is not None else NOTHING).get,
        guardian_magic=None,
        server_clock=server_clock,
        other_accounts=other_accounts,
    )


def pending_on(symbol: str, price: str) -> BrokerRequest:
    return BrokerRequest(
        action=TradeAction.PENDING,
        symbol=symbol,
        order_type=BrokerOrderType.BUY_LIMIT,
        volume=D("0.01"),
        price=D(price),
        magic=MAGIC,
        comment="tia:PENDINGORDER",
    )


# ----------------------------------------------------------------------------------------------------- forme


def test_the_reader_satisfies_the_port() -> None:
    broker, clock = world()
    port: BrokerFactsPort = reader_of(broker, clock)
    assert isinstance(port.broker_facts(REF, GOLD, frozenset()), BrokerFacts)


def test_the_reader_serves_one_account_only() -> None:
    broker, clock = world()
    with pytest.raises(ValueError, match="compte"):
        reader_of(broker, clock).broker_facts(OTHER, GOLD, frozenset())


def test_reads_follow_the_order_of_the_port_and_nothing_is_ever_sent() -> None:
    broker, clock = world()
    broker.inject_position(FX, Side.BUY, D("0.01"), stop_loss=D("1.07000"))
    recorder = Recorder(broker, clock)
    reader_of(recorder, clock).broker_facts(REF, GOLD, frozenset())
    per_symbol = ["last_tick", "symbol_info", "calc_margin", "calc_margin"]
    assert recorder.calls == [
        "open_orders",
        "account_info",
        "terminal_info",
        "positions",
        "history_deals",
        *per_symbol,  # TESTFX
        *per_symbol,  # TESTGOLD
    ]


def test_the_pass_starts_on_the_clock_before_the_first_call() -> None:
    broker, clock = world()
    recorder = Recorder(broker, clock)
    facts = reader_of(recorder, clock).broker_facts(REF, GOLD, frozenset())
    assert facts.resting is not None
    assert facts.resting.started_at == START
    assert clock.now() > START  # chaque appel a avancé l'horloge


# ----------------------------------------------------------------------------------------------------- contenu


def test_it_matches_the_bench_prototype_field_by_field() -> None:
    """``tests/control_path_support.Path.broker_facts`` relie les mêmes conversions sur le même courtier factice."""
    path = Path()
    path.broker.inject_position(GOLD, Side.BUY, D("0.01"), stop_loss=D("1998.00"))
    reader = BrokerFactsReader(
        account_ref=path.account_ref,
        broker=path.broker,
        clock=path.clock,
        mode=TradingMode.DEMO,
        normalizer=path.normalizer,
        resolve_command=path.comments.get,
        guardian_magic=None,
        server_clock=None,
        other_accounts=None,
    )
    mine = reader.broker_facts(path.account_ref, GOLD, frozenset())
    bench = path.broker_facts(path.account_ref, GOLD, frozenset())
    assert mine.resting == bench.resting
    assert mine.account is not None and bench.account is not None
    assert mine.account.model_copy(update={"snapshot_id": bench.account.snapshot_id}) == bench.account
    assert mine.deals is not None and bench.deals is not None and len(mine.deals) == len(bench.deals) > 0
    for own, theirs in zip(mine.deals, bench.deals, strict=True):
        assert own.model_copy(update={"record_id": theirs.record_id}) == theirs
    assert mine.symbols is not None and bench.symbols is not None
    assert set(mine.symbols) == set(bench.symbols)
    for name, facts in mine.symbols.items():
        assert facts.spec == bench.symbols[name].spec
        assert facts.tick == bench.symbols[name].tick
        assert facts.margins is not None
        bench_margins = bench.symbols[name].margins
        assert bench_margins is not None
        assert facts.margins[Side.BUY] == bench_margins[Side.BUY]  # le banc prend l'offre pour les deux sens


def test_resting_orders_are_relayed_as_read() -> None:
    broker, clock = world()
    broker.send(pending_on(FX, "1.07000"))
    (order,) = broker.open_orders()
    facts = reader_of(broker, clock).broker_facts(REF, None, frozenset())
    assert facts.resting is not None
    assert facts.resting.orders == (
        RestingOrder(
            ticket=order.ticket,
            symbol=FX,
            side=Side.BUY,
            volume_lots=order.volume_current,
            price=order.price_open,
            stop_loss=order.stop_loss,
            comment=order.comment,
        ),
    )


def test_symbols_are_the_judged_one_and_those_held_or_resting() -> None:
    broker, clock = world()
    broker.inject_position(FX, Side.SELL, D("0.01"), stop_loss=D("1.09000"))
    facts = reader_of(broker, clock).broker_facts(REF, GOLD, frozenset())
    assert facts.symbols is not None and set(facts.symbols) == {FX, GOLD}


def test_without_a_judged_symbol_only_held_and_resting_symbols_are_read() -> None:
    broker, clock = world()
    broker.send(pending_on(GOLD, "1990.00"))
    facts = reader_of(broker, clock).broker_facts(REF, None, frozenset())
    assert facts.symbols is not None and set(facts.symbols) == {GOLD}


def test_margins_are_read_for_one_lot_at_the_opening_price_of_each_side() -> None:
    broker, clock = world()
    recorder = Recorder(broker, clock)
    facts = reader_of(recorder, clock).broker_facts(REF, GOLD, frozenset())
    assert recorder.margin_prices == {
        (GOLD, BrokerOrderType.BUY): D("2000.20"),  # achat à la demande
        (GOLD, BrokerOrderType.SELL): D("2000.00"),  # vente à l'offre
    }
    assert facts.symbols is not None
    margins = facts.symbols[GOLD].margins
    assert margins is not None and set(margins) == set(Side)
    for side, reading in margins.items():
        kind = BrokerOrderType.BUY if side is Side.BUY else BrokerOrderType.SELL
        price = recorder.margin_prices[(GOLD, kind)]
        assert reading == MarginReading(
            account_ref=REF,
            symbol=GOLD,
            side=side,
            per_lot=broker.calc_margin(kind, GOLD, D(1), price),
            measured_at=reading.measured_at,
        )


def test_the_account_takes_the_latest_tick_of_the_pass_as_server_time() -> None:
    broker, clock = world()
    clock.advance(30)
    late = broker.push_tick(GOLD, D("2001.00"), D("2001.20"))
    broker.inject_position(FX, Side.BUY, D("0.01"), stop_loss=D("1.07000"))
    facts = reader_of(broker, clock).broker_facts(REF, GOLD, frozenset())
    assert facts.account is not None
    assert facts.account.server_time == TimestampNormalizer(REF).to_utc_msc(late.time_msc)


def test_without_any_tick_in_the_pass_the_account_is_none_never_the_local_clock() -> None:
    broker, clock = world()
    facts = reader_of(broker, clock).broker_facts(REF, None, frozenset())
    assert facts.symbols == {}
    assert facts.account is None
    assert facts.resting is not None and facts.deals is not None


def test_deals_carry_the_account_read_in_the_pass_and_the_resolved_command() -> None:
    broker, clock = world()
    command_id = uuid7()
    comment = order_comment(command_id)
    broker.inject_position(
        GOLD, Side.BUY, D("0.01"), stop_loss=D("1998.00"), comment=comment, reason=DealReasonRaw.EXPERT
    )
    facts = reader_of(broker, clock, comments={comment: command_id}).broker_facts(REF, GOLD, frozenset())
    info = broker.account_info()
    assert facts.deals is not None
    (deal,) = [d for d in facts.deals if d.symbol == GOLD]
    assert isinstance(deal, DealRecord)
    assert (deal.login, deal.server, deal.currency) == (info.login, info.server, info.currency)
    assert deal.reason is DealReason.EXPERT
    assert (deal.origin, deal.command_id) == (ExecutionOrigin.GATEWAY, command_id)


# ----------------------------------------------------------------------------------------------------- échecs


FAILURES: dict[str, Callable[[BrokerFacts], bool]] = {
    "open_orders": lambda f: f.resting is None and f.symbols is None,
    "account_info": lambda f: f.account is None and f.deals is None,
    "terminal_info": lambda f: f.account is None and f.deals is not None,
    "positions": lambda f: f.account is None and f.symbols is None,
    "history_deals": lambda f: f.deals is None and f.account is not None,
    "symbol_info": lambda f: f.symbols is not None and f.symbols[GOLD].spec is None,
    "last_tick": lambda f: f.symbols is not None and f.symbols[GOLD].tick is None and f.symbols[GOLD].margins is None,
    "calc_margin": lambda f: f.symbols is not None and f.symbols[GOLD].margins is None,
}


@pytest.mark.parametrize("error", [BrokerDisconnectedError("terminal perdu"), ClockError("décalage inconnu")])
@pytest.mark.parametrize("method", sorted(FAILURES))
def test_a_failed_read_gives_none_never_a_default_and_is_logged_without_content(
    method: str, error: BaseException
) -> None:
    broker, clock = world(symbols=(gold_symbol(),))
    broker.push_tick(GOLD, D("2000.00"), D("2000.20"))
    recorder = Recorder(broker, clock)
    recorder.failing[method] = error
    with capture_logs() as logs:
        facts = reader_of(recorder, clock).broker_facts(REF, GOLD, frozenset())
    assert FAILURES[method](facts)
    failed = [e for e in logs if e["event"] == "runtime.broker_read_failed"]
    assert failed and all(e["reason"] == type(error).__name__ for e in failed)
    assert all(str(error) not in repr(e) for e in logs)


def test_a_simulated_source_for_a_real_account_is_never_hidden() -> None:
    broker, clock = world()
    with pytest.raises(ProvenanceError):
        reader_of(broker, clock, mode=TradingMode.REAL).broker_facts(REF, GOLD, frozenset())


def test_an_unexpected_error_of_the_terminal_is_never_hidden() -> None:
    broker, clock = world()
    recorder = Recorder(broker, clock)
    recorder.failing["positions"] = RuntimeError("bug")
    with pytest.raises(RuntimeError, match="bug"):
        reader_of(recorder, clock).broker_facts(REF, GOLD, frozenset())


# ----------------------------------------------------------------------------------------------- fournisseurs


def test_absent_providers_give_none_never_zero_nor_the_local_clock() -> None:
    broker, clock = world()
    facts = reader_of(broker, clock).broker_facts(REF, GOLD, frozenset({OTHER}))
    assert facts.server_clock is None
    assert facts.other_accounts is None


def test_no_other_account_asked_is_an_empty_answer_without_any_read() -> None:
    broker, clock = world()
    asked: list[frozenset[str]] = []

    def others(refs: frozenset[str]) -> tuple[AccountSnapshot, ...] | None:
        asked.append(refs)
        return None

    assert reader_of(broker, clock).broker_facts(REF, GOLD, frozenset()).other_accounts == ()
    assert reader_of(broker, clock, other_accounts=others).broker_facts(REF, GOLD, frozenset()).other_accounts == ()
    assert asked == []


def test_providers_are_relayed_untouched() -> None:
    broker, clock = world()
    sample = ServerClockSample(
        account_ref=REF, measured_at_utc=START, server_time_raw=int(START.timestamp()) + 7200, offset_seconds=7200
    )
    path = Path()
    path_snapshot = path.broker_facts(path.account_ref, GOLD, frozenset()).account
    assert path_snapshot is not None
    snapshot = path_snapshot.model_copy(update={"account_ref": OTHER})
    asked: list[frozenset[str]] = []

    def others(refs: frozenset[str]) -> tuple[AccountSnapshot, ...] | None:
        asked.append(refs)
        return (snapshot,)

    facts = reader_of(broker, clock, server_clock=lambda: sample, other_accounts=others).broker_facts(
        REF, GOLD, frozenset({OTHER})
    )
    assert facts.server_clock is sample
    assert facts.other_accounts == (snapshot,)
    assert asked == [frozenset({OTHER})]


@pytest.mark.parametrize("error", [BrokerDisconnectedError("perdu"), OSError("base"), ValueError("illisible")])
def test_a_failing_provider_gives_none_and_is_logged_without_content(error: BaseException) -> None:
    broker, clock = world()

    def fail(*_: Any) -> Any:
        raise error

    with capture_logs() as logs:
        facts = reader_of(broker, clock, server_clock=fail, other_accounts=fail).broker_facts(
            REF, GOLD, frozenset({OTHER})
        )
    assert facts.server_clock is None and facts.other_accounts is None
    failed = [e for e in logs if e["event"] == "runtime.broker_read_failed"]
    assert {e["piece"] for e in failed} == {"server_clock", "other_accounts"}
    assert all(e["reason"] == type(error).__name__ for e in failed)
    assert all(str(error) not in repr(e) for e in logs)


def test_an_unexpected_error_of_a_provider_is_never_hidden() -> None:
    broker, clock = world()

    def bug() -> ServerClockSample | None:
        raise RuntimeError("bug")

    with pytest.raises(RuntimeError, match="bug"):
        reader_of(broker, clock, server_clock=bug).broker_facts(REF, GOLD, frozenset())


def test_the_reader_holds_no_state_between_passes() -> None:
    broker, clock = world()
    reader = reader_of(broker, clock)
    first = reader.broker_facts(REF, GOLD, frozenset())
    clock.advance(5)
    broker.inject_position(GOLD, Side.BUY, D("0.01"), stop_loss=D("1998.00"))
    second = reader.broker_facts(REF, GOLD, frozenset())
    assert first.account is not None and second.account is not None
    assert len(second.account.positions) == len(first.account.positions) + 1
