"""Traductions du port courtier vers les contrats v2 (ADR 0034).

Toutes les sources de ce fichier sont simulées ou historiques : la branche XM passe par ``operational_origin``, testée
dans ``test_provenance_separation.py`` et par l'adaptateur. Ici : la provenance vient du port et jamais d'un
paramètre, une source simulée n'alimente jamais le mode réel, les valeurs brutes inconnues deviennent ``UNKNOWN`` /
``OTHER``, et l'auteur d'une transaction n'est attribué que sur preuve.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from tests.fake_broker_support import COMMENT, FX, MAGIC, START, fx_info, make_broker
from traderia.core.contracts.account import AccountSnapshot
from traderia.core.contracts.enums import (
    CalcMode,
    DataOrigin,
    DealEntry,
    DealKind,
    DealReason,
    ExecutionMode,
    ExecutionOrigin,
    Side,
    TradingMode,
)
from traderia.core.contracts.journal import DealRecord
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerDeal, DealEntryRaw, DealReasonRaw, DealTypeRaw
from traderia.core.provenance import ProvenanceError
from traderia.mt5 import translate
from traderia.mt5.timestamps import TimestampConvention, TimestampNormalizer

pytestmark = pytest.mark.unit

ACCOUNT = "sim-test"
COMMAND = uuid7()
GUARDIAN = 770001


@dataclass(frozen=True)
class Source:
    data_origin: DataOrigin


SIM = Source(DataOrigin.SIMULATED)
EXTERNAL = Source(DataOrigin.EXTERNAL_HISTORICAL)


def normalizer() -> TimestampNormalizer:
    return TimestampNormalizer(ACCOUNT, TimestampConvention.UTC)


def resolver(comment: str) -> UUID | None:
    return COMMAND if comment == COMMENT else None


def deal(**overrides: object) -> BrokerDeal:
    base = BrokerDeal(
        ticket=5001,
        order_ticket=4001,
        position_ticket=3001,
        time_msc=int(START.timestamp()) * 1000 + 250,
        type_raw=int(DealTypeRaw.BUY),
        entry_raw=int(DealEntryRaw.IN),
        reason_raw=int(DealReasonRaw.EXPERT),
        symbol=FX,
        volume=Decimal("0.01"),
        price=Decimal("1.10000"),
        profit=Decimal(0),
        commission=Decimal("-0.05"),
        swap=Decimal(0),
        fee=Decimal(0),
        magic=MAGIC,
        comment=COMMENT,
    )
    return replace(base, **overrides)  # type: ignore[arg-type]


def record(raw: BrokerDeal, *, mode: TradingMode = TradingMode.DEMO, guardian: int | None = GUARDIAN) -> DealRecord:
    return translate.deal_record(
        raw,
        source=SIM,
        mode=mode,
        account_ref=ACCOUNT,
        login=1,
        server="FakeBroker-Demo",
        currency="USD",
        record_id=uuid7(),
        recorded_at=START,
        normalizer=normalizer(),
        resolve_command=resolver,
        guardian_magic=guardian,
    )


# ------------------------------------------------------------------------------------------------------ provenance


def test_origin_comes_from_the_port_and_simulated_never_reaches_real_mode() -> None:
    assert translate.contract_origin(SIM, TradingMode.DEMO) is DataOrigin.SIMULATED
    with pytest.raises(ProvenanceError, match="mode réel"):
        translate.contract_origin(SIM, TradingMode.REAL)
    for mode in TradingMode:
        with pytest.raises(ProvenanceError, match="EXTERNAL_HISTORICAL"):
            translate.contract_origin(EXTERNAL, mode)


def test_every_translation_refuses_a_simulated_source_in_real_mode() -> None:
    with pytest.raises(ProvenanceError):
        translate.symbol_spec(
            fx_info(), source=SIM, mode=TradingMode.REAL, account_ref=ACCOUNT, server="s", captured_at=START
        )
    with pytest.raises(ProvenanceError):
        record(deal(), mode=TradingMode.REAL)


# ------------------------------------------------------------------------------------------------------- symboles


def test_symbol_spec_keeps_raw_values_and_decodes_unknowns_as_unknown() -> None:
    spec = translate.symbol_spec(
        fx_info(execution_mode_raw=99, calc_mode_raw=77),
        source=SIM,
        mode=TradingMode.DEMO,
        account_ref=ACCOUNT,
        server="FakeBroker-Demo",
        captured_at=START,
    )
    assert spec.data_origin is DataOrigin.SIMULATED
    assert (spec.execution_mode_raw, spec.execution_mode) == (99, ExecutionMode.UNKNOWN)
    assert (spec.calc_mode_raw, spec.calc_mode) == (77, CalcMode.UNKNOWN)
    assert spec.filling_flags_raw == 3 and spec.filling_modes  # brut conservé à côté du décodage
    assert spec.volume_step == Decimal("0.01")


# --------------------------------------------------------------------------------------------- compte et marché


def test_account_snapshot_uses_the_server_tick_time_never_the_workstation_clock() -> None:
    broker = make_broker()
    tick = broker.push_tick(FX, Decimal("1.10000"), Decimal("1.10010"))
    broker.inject_position(FX, Side.BUY, Decimal("0.01"), stop_loss=Decimal("1.09000"))
    account, terminal, positions = broker.account_info(), broker.terminal_info(), broker.positions()

    def snapshot_at(server_time_raw_msc: int) -> AccountSnapshot:
        return translate.account_snapshot(
            account,
            terminal,
            positions,
            source=broker,
            mode=TradingMode.DEMO,
            account_ref=ACCOUNT,
            snapshot_id=uuid7(),
            captured_at=START,
            server_time_raw_msc=server_time_raw_msc,
            normalizer=normalizer(),
        )

    snapshot = snapshot_at(tick.time_msc)
    assert snapshot.data_origin is DataOrigin.SIMULATED
    assert snapshot.server_time == normalizer().to_utc_msc(tick.time_msc)
    assert [p.stop_loss for p in snapshot.positions] == [Decimal("1.09000")]
    with pytest.raises(ValueError, match="aucun tick"):
        snapshot_at(0)


def test_tick_and_bars_carry_raw_time_and_simulated_origin() -> None:
    broker = make_broker()
    raw = broker.push_tick(FX, Decimal("1.10000"), Decimal("1.10010"))
    tick = translate.tick(
        raw, symbol=FX, source=broker, mode=TradingMode.DEMO, account_ref=ACCOUNT, normalizer=normalizer()
    )
    assert tick.time_msc == raw.time_msc and tick.data_origin is DataOrigin.SIMULATED
    later = raw.time_msc + 61_000
    broker.push_tick(FX, Decimal("1.10020"), Decimal("1.10030"), time_msc=later)
    start_s = raw.time_msc // 1000 - 120
    columns = broker.bars_range(FX, "M1", start_s, later // 1000 + 120)
    bars = translate.bars(
        columns,
        symbol=FX,
        timeframe="M1",
        source=broker,
        mode=TradingMode.DEMO,
        account_ref=ACCOUNT,
        normalizer=normalizer(),
    )
    assert len(bars) == len(columns) >= 1
    assert all(b.data_origin is DataOrigin.SIMULATED for b in bars)
    assert [b.open_time_utc for b in bars] == [normalizer().to_utc(t) for t in columns.open_time]


# ---------------------------------------------------------------------------------------------------- transactions


def test_gateway_deal_is_linked_to_its_signed_command() -> None:
    result = record(deal())
    assert result.origin is ExecutionOrigin.GATEWAY
    assert result.command_id == COMMAND
    assert result.entry is DealEntry.IN and result.side is Side.BUY
    assert result.executed_at == normalizer().to_utc_msc(deal().time_msc)


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"reason_raw": int(DealReasonRaw.SL), "comment": ""}, ExecutionOrigin.BROKER),
        ({"reason_raw": int(DealReasonRaw.SO), "comment": ""}, ExecutionOrigin.BROKER),
        ({"reason_raw": int(DealReasonRaw.CLIENT), "comment": ""}, ExecutionOrigin.MANUAL),
        ({"reason_raw": int(DealReasonRaw.MOBILE), "comment": COMMENT}, ExecutionOrigin.MANUAL),
        ({"comment": "", "magic": GUARDIAN}, ExecutionOrigin.GUARDIAN),
        ({"comment": "tia:UNKNOWNCMDX"}, ExecutionOrigin.UNKNOWN),  # commentaire non rattaché : jamais GATEWAY
        ({"comment": "", "magic": 1}, ExecutionOrigin.UNKNOWN),
        ({"reason_raw": 42}, ExecutionOrigin.UNKNOWN),
    ],
)
def test_execution_origin_is_attributed_only_on_evidence(
    overrides: dict[str, object], expected: ExecutionOrigin
) -> None:
    result = record(deal(**overrides))
    assert result.origin is expected
    assert (result.command_id is not None) == (expected is ExecutionOrigin.GATEWAY)


def test_guardian_is_never_inferred_without_its_configured_magic() -> None:
    assert record(deal(comment="", magic=GUARDIAN), guardian=None).origin is ExecutionOrigin.UNKNOWN


def test_non_trading_operations_carry_no_volume_side_or_entry() -> None:
    balance = record(
        deal(
            type_raw=int(DealTypeRaw.BALANCE),
            entry_raw=int(DealEntryRaw.IN),
            reason_raw=int(DealReasonRaw.CLIENT),
            position_ticket=None,
            order_ticket=None,
            symbol="",
            volume=Decimal(0),
            price=Decimal(0),
            profit=Decimal(50),
            comment="",
            magic=0,
        )
    )
    assert balance.kind is DealKind.BALANCE and balance.origin is ExecutionOrigin.MANUAL
    assert balance.entry is DealEntry.NONE and balance.side is None and balance.symbol is None
    commission = record(
        deal(type_raw=8, position_ticket=None, order_ticket=None, symbol="", volume=Decimal(0), price=Decimal(0))
    )
    assert commission.kind is DealKind.COMMISSION and commission.origin is ExecutionOrigin.BROKER
    other = record(deal(type_raw=99, position_ticket=None, order_ticket=None, symbol="", volume=Decimal(0)))
    assert (other.kind, other.kind_raw) == (DealKind.OTHER, 99)


def test_unknown_reason_keeps_its_raw_value() -> None:
    result = record(deal(reason_raw=42))
    assert (result.reason, result.reason_raw) == (DealReason.OTHER, 42)


def test_deal_time_is_normalised_not_taken_from_the_record_time() -> None:
    raw = deal(time_msc=int((START + timedelta(hours=3)).timestamp()) * 1000)
    result = record(raw)
    assert result.time_msc == raw.time_msc
    assert result.executed_at != result.recorded_at
