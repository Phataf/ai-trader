"""Traductions des valeurs du port courtier vers les contrats v2 (ADR 0034) : ``SymbolSpec``, ``AccountSnapshot``,
``PositionState``, ``Tick``, ``Bar``, ``DealRecord``.

Règles :

- la provenance vient du PORT, jamais d'un paramètre (``contract_origin``) : adaptateur officiel vérifié ->
  ``operational_origin`` (``XM_DEMO`` en démo) ; ``FakeBroker`` ou module simulé -> ``SIMULATED`` (admis en démo
  seulement) ; tout autre cas est refusé ;
- les heures passent par le ``TimestampNormalizer`` du compte (valeur brute conservée quand le contrat la porte), qui
  refuse d'abord une source non simulée déclarée en UTC (``require_source``) ;
- chaque valeur brute est conservée à côté de sa forme décodée ; une valeur inconnue devient ``UNKNOWN`` / ``OTHER``,
  jamais une valeur plausible inventée ;
- l'auteur d'une transaction (``ExecutionOrigin``) se déduit de sa raison, de son commentaire (rattaché à une commande
  par la passerelle) et du numéro magique du gardien ; sans rattachement : ``UNKNOWN``, incident à analyser.

Une traduction ne prouve pas l'authenticité d'une donnée XM : l'écriture exige en plus un reçu de provenance
(``traderia.core.provenance``) et une base ``OPERATIONAL``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Final
from uuid import UUID

from traderia.core.contracts import execution_origin_allowed
from traderia.core.contracts.account import MARGIN_MODE_BY_RAW, TRADE_MODE_BY_RAW, AccountSnapshot, PositionState
from traderia.core.contracts.enums import (
    CalcMode,
    DataOrigin,
    DealEntry,
    DealKind,
    DealReason,
    ExecutionMode,
    ExecutionOrigin,
    MarginMode,
    ReportedTradeMode,
    Side,
    TradingMode,
)
from traderia.core.contracts.journal import DealRecord
from traderia.core.contracts.market import (
    CALC_MODE_BY_RAW,
    EXECUTION_MODE_BY_RAW,
    EXPIRATION_FLAGS,
    FILLING_FLAGS,
    WEEKDAY_BY_RAW,
    Bar,
    SymbolSpec,
    Tick,
    Timeframe,
    decode_flags,
)
from traderia.core.ports import (
    BarColumns,
    BrokerAccountInfo,
    BrokerDeal,
    BrokerPosition,
    BrokerSymbolInfo,
    BrokerTerminalInfo,
    BrokerTick,
    DealEntryRaw,
    DealReasonRaw,
    DealTypeRaw,
    TickColumns,
)
from traderia.core.provenance import OriginSource, ProvenanceError, operational_origin

from .discovery import classify_asset
from .timestamps import TimestampNormalizer

DEAL_KIND_BY_RAW: Final = {
    int(DealTypeRaw.BUY): DealKind.TRADE,
    int(DealTypeRaw.SELL): DealKind.TRADE,
    int(DealTypeRaw.BALANCE): DealKind.BALANCE,
    int(DealTypeRaw.CREDIT): DealKind.CREDIT,
    int(DealTypeRaw.CHARGE): DealKind.CHARGE,
    int(DealTypeRaw.CORRECTION): DealKind.CORRECTION,
    int(DealTypeRaw.BONUS): DealKind.BONUS,
    7: DealKind.COMMISSION,  # DEAL_TYPE_COMMISSION
    8: DealKind.COMMISSION,  # DEAL_TYPE_COMMISSION_DAILY
    9: DealKind.COMMISSION,  # DEAL_TYPE_COMMISSION_MONTHLY
    10: DealKind.COMMISSION,  # DEAL_TYPE_COMMISSION_AGENT_DAILY
    11: DealKind.COMMISSION,  # DEAL_TYPE_COMMISSION_AGENT_MONTHLY
    12: DealKind.INTEREST,  # DEAL_TYPE_INTEREST
}
"""``DEAL_TYPE`` de MT5 ; toute autre valeur (annulations, dividendes, taxes...) : ``OTHER``, brut conservé."""
DEAL_ENTRY_BY_RAW: Final = {
    int(DealEntryRaw.IN): DealEntry.IN,
    int(DealEntryRaw.OUT): DealEntry.OUT,
    int(DealEntryRaw.INOUT): DealEntry.INOUT,
    int(DealEntryRaw.OUT_BY): DealEntry.OUT_BY,
}
DEAL_REASON_BY_RAW: Final = {
    int(DealReasonRaw.CLIENT): DealReason.CLIENT,
    int(DealReasonRaw.MOBILE): DealReason.MOBILE,
    int(DealReasonRaw.WEB): DealReason.WEB,
    int(DealReasonRaw.EXPERT): DealReason.EXPERT,
    int(DealReasonRaw.SL): DealReason.SL,
    int(DealReasonRaw.TP): DealReason.TP,
    int(DealReasonRaw.SO): DealReason.SO,
    int(DealReasonRaw.ROLLOVER): DealReason.ROLLOVER,
    int(DealReasonRaw.VMARGIN): DealReason.VMARGIN,
    int(DealReasonRaw.SPLIT): DealReason.SPLIT,
    10: DealReason.CORPORATE_ACTION,  # DEAL_REASON_CORPORATE_ACTION
}
_BROKER_REASONS: Final = frozenset(
    {DealReason.SL, DealReason.TP, DealReason.SO, DealReason.ROLLOVER, DealReason.VMARGIN, DealReason.SPLIT}
)
_MANUAL_REASONS: Final = frozenset({DealReason.CLIENT, DealReason.MOBILE, DealReason.WEB})

CommandResolver = Callable[[str], UUID | None]
"""Commentaire observé -> identifiant de la commande signée qui l'a posé (fourni par la passerelle), sinon ``None``."""


def contract_origin(source: OriginSource, mode: TradingMode) -> DataOrigin:
    """Provenance à porter sur un contrat construit depuis ``source`` pour un compte du mode ``mode``."""
    declared = source.data_origin
    if declared is DataOrigin.SIMULATED:
        if not execution_origin_allowed(mode, declared):
            raise ProvenanceError("source simulée : jamais de contrat en mode réel")
        return declared
    return operational_origin(source, mode)


def _dated_origin(source: OriginSource, mode: TradingMode, normalizer: TimestampNormalizer) -> DataOrigin:
    """``contract_origin`` pour un contrat qui porte une heure : la convention du compte doit convenir à la source."""
    normalizer.require_source(source)
    return contract_origin(source, mode)


# ----------------------------------------------------------------------------------------------- symboles


def symbol_spec(
    info: BrokerSymbolInfo,
    *,
    source: OriginSource,
    mode: TradingMode,
    account_ref: str,
    server: str,
    captured_at: datetime,
) -> SymbolSpec:
    return SymbolSpec(
        account_ref=account_ref,
        server=server,
        captured_at=captured_at,
        symbol=info.name,
        description=info.description[:200],
        path=info.path[:200],
        asset_class=classify_asset(info),
        currency_base=info.currency_base,
        currency_profit=info.currency_profit,
        currency_margin=info.currency_margin,
        digits=info.digits,
        point=info.point,
        contract_size=info.contract_size,
        tick_size=info.tick_size,
        tick_value=info.tick_value,
        volume_min=info.volume_min,
        volume_max=info.volume_max,
        volume_step=info.volume_step,
        stops_level_points=info.stops_level_points,
        freeze_level_points=info.freeze_level_points,
        trade_mode=info.trade_mode,
        execution_mode_raw=info.execution_mode_raw,
        execution_mode=EXECUTION_MODE_BY_RAW.get(info.execution_mode_raw, ExecutionMode.UNKNOWN),
        filling_flags_raw=info.filling_flags_raw,
        filling_modes=decode_flags(info.filling_flags_raw, FILLING_FLAGS),
        expiration_flags_raw=info.expiration_flags_raw,
        expiration_modes=decode_flags(info.expiration_flags_raw, EXPIRATION_FLAGS),
        order_flags_raw=info.order_flags_raw,
        calc_mode_raw=info.calc_mode_raw,
        calc_mode=CALC_MODE_BY_RAW.get(info.calc_mode_raw, CalcMode.UNKNOWN),
        spread_points_current=info.spread_points,
        spread_floating=info.spread_floating,
        margin_initial=info.margin_initial,
        margin_maintenance=info.margin_maintenance,
        swap_long=info.swap_long,
        swap_short=info.swap_short,
        swap_mode=info.swap_mode,
        swap_rollover3days_raw=info.swap_rollover3days_raw,
        swap_triple_day=WEEKDAY_BY_RAW[info.swap_rollover3days_raw],
        visible=info.visible,
        data_origin=contract_origin(source, mode),
    )


# --------------------------------------------------------------------------------------------------- compte


def position_state(position: BrokerPosition, normalizer: TimestampNormalizer, *, source: OriginSource) -> PositionState:
    normalizer.require_source(source)
    return PositionState(
        position_ticket=position.ticket,
        symbol=position.symbol,
        side=position.side,
        volume_lots=position.volume,
        open_price=position.open_price,
        stop_loss=position.stop_loss,
        take_profit=position.take_profit,
        opened_at=normalizer.to_utc_msc(position.open_time_msc),
        magic=position.magic,
        comment=position.comment[:64],
        profit=position.profit,
        swap=position.swap,
    )


def account_snapshot(
    account: BrokerAccountInfo,
    terminal: BrokerTerminalInfo,
    positions: tuple[BrokerPosition, ...],
    *,
    source: OriginSource,
    mode: TradingMode,
    account_ref: str,
    snapshot_id: UUID,
    captured_at: datetime,
    server_time_raw_msc: int,
    normalizer: TimestampNormalizer,
) -> AccountSnapshot:
    """``server_time_raw_msc`` : valeur brute du plus récent tick observé (jamais l'horloge du poste)."""
    if server_time_raw_msc <= 0:
        raise ValueError("heure du serveur inconnue : aucun tick observé")
    data_origin = _dated_origin(source, mode, normalizer)
    return AccountSnapshot(
        snapshot_id=snapshot_id,
        captured_at=captured_at,
        server_time=normalizer.to_utc_msc(server_time_raw_msc),
        account_ref=account_ref,
        mode=mode,
        trade_mode_raw=account.trade_mode_raw,
        trade_mode_reported=TRADE_MODE_BY_RAW.get(account.trade_mode_raw, ReportedTradeMode.UNKNOWN),
        margin_mode_raw=account.margin_mode_raw,
        margin_mode=MARGIN_MODE_BY_RAW.get(account.margin_mode_raw, MarginMode.UNKNOWN),
        login=account.login,
        server=account.server,
        currency=account.currency,
        leverage=account.leverage,
        balance=account.balance,
        equity=account.equity,
        margin=account.margin,
        free_margin=account.free_margin,
        margin_level_pct=account.margin_level_pct,
        margin_so_call_pct=account.margin_so_call_pct,
        margin_so_so_pct=account.margin_so_so_pct,
        trade_allowed=account.trade_allowed,
        trade_expert=account.trade_expert,
        terminal_trade_allowed=terminal.trade_allowed,
        terminal_connected=terminal.connected,
        positions=tuple(position_state(p, normalizer, source=source) for p in positions),
        data_origin=data_origin,
    )


# --------------------------------------------------------------------------------------------------- marché


def tick(
    raw: BrokerTick,
    *,
    symbol: str,
    source: OriginSource,
    mode: TradingMode,
    account_ref: str,
    normalizer: TimestampNormalizer,
) -> Tick:
    data_origin = _dated_origin(source, mode, normalizer)
    return Tick(
        account_ref=account_ref,
        symbol=symbol,
        time_msc=raw.time_msc,
        time_utc=normalizer.to_utc_msc(raw.time_msc),
        bid=raw.bid,
        ask=raw.ask,
        last=raw.last,
        volume=raw.volume,
        flags=raw.flags,
        data_origin=data_origin,
    )


def ticks(
    columns: TickColumns,
    *,
    symbol: str,
    source: OriginSource,
    mode: TradingMode,
    account_ref: str,
    normalizer: TimestampNormalizer,
) -> tuple[Tick, ...]:
    """Ticks d'un intervalle, dans l'ordre de la source (le rang dans la milliseconde en dépend)."""
    origin = _dated_origin(source, mode, normalizer)
    return tuple(
        Tick(
            account_ref=account_ref,
            symbol=symbol,
            time_msc=columns.time_msc[i],
            time_utc=normalizer.to_utc_msc(columns.time_msc[i]),
            bid=columns.bid[i],
            ask=columns.ask[i],
            flags=columns.flags[i],
            data_origin=origin,
        )
        for i in range(len(columns))
    )


def bars(
    columns: BarColumns,
    *,
    symbol: str,
    timeframe: Timeframe,
    source: OriginSource,
    mode: TradingMode,
    account_ref: str,
    normalizer: TimestampNormalizer,
) -> tuple[Bar, ...]:
    origin = _dated_origin(source, mode, normalizer)
    return tuple(
        Bar(
            account_ref=account_ref,
            symbol=symbol,
            timeframe=timeframe,
            open_time_utc=normalizer.to_utc(columns.open_time[i]),
            open=columns.open[i],
            high=columns.high[i],
            low=columns.low[i],
            close=columns.close[i],
            tick_volume=columns.tick_volume[i],
            spread_points=columns.spread_points[i],
            real_volume=columns.real_volume[i],
            data_origin=origin,
        )
        for i in range(len(columns.open_time))
    )


# ----------------------------------------------------------------------------------------------- transactions


def execution_origin(
    deal: BrokerDeal,
    kind: DealKind,
    reason: DealReason,
    *,
    resolve_command: CommandResolver,
    guardian_magic: int | None,
) -> tuple[ExecutionOrigin, UUID | None]:
    if kind is DealKind.BALANCE:
        return ExecutionOrigin.MANUAL, None  # dépôt ou retrait du propriétaire, hors du système
    if kind is not DealKind.TRADE or reason in _BROKER_REASONS:
        return ExecutionOrigin.BROKER, None
    if reason in _MANUAL_REASONS:
        return ExecutionOrigin.MANUAL, None
    if reason is DealReason.EXPERT:
        command_id = resolve_command(deal.comment) if deal.comment else None
        if command_id is not None:
            return ExecutionOrigin.GATEWAY, command_id
        if guardian_magic is not None and deal.magic == guardian_magic:
            return ExecutionOrigin.GUARDIAN, None
    return ExecutionOrigin.UNKNOWN, None


def deal_record(
    deal: BrokerDeal,
    *,
    source: OriginSource,
    mode: TradingMode,
    account_ref: str,
    login: int,
    server: str,
    currency: str,
    record_id: UUID,
    recorded_at: datetime,
    normalizer: TimestampNormalizer,
    resolve_command: CommandResolver,
    guardian_magic: int | None = None,
) -> DealRecord:
    data_origin = _dated_origin(source, mode, normalizer)
    kind = DEAL_KIND_BY_RAW.get(deal.type_raw, DealKind.OTHER)
    reason = DEAL_REASON_BY_RAW.get(deal.reason_raw, DealReason.OTHER)
    origin, command_id = execution_origin(
        deal, kind, reason, resolve_command=resolve_command, guardian_magic=guardian_magic
    )
    trading = kind is DealKind.TRADE
    return DealRecord(
        record_id=record_id,
        recorded_at=recorded_at,
        account_ref=account_ref,
        mode=mode,
        login=login,
        server=server,
        deal_ticket=deal.ticket,
        order_ticket=deal.order_ticket,
        position_ticket=deal.position_ticket,
        kind=kind,
        kind_raw=deal.type_raw,
        entry=DEAL_ENTRY_BY_RAW.get(deal.entry_raw, DealEntry.NONE) if trading else DealEntry.NONE,
        reason=reason,
        reason_raw=deal.reason_raw,
        origin=origin,
        command_id=command_id,
        magic=deal.magic,
        comment=deal.comment[:64],
        symbol=deal.symbol or None,
        side=(Side.BUY if deal.type_raw == int(DealTypeRaw.BUY) else Side.SELL) if trading else None,
        volume_lots=deal.volume if trading else Decimal(0),
        price=deal.price if trading else Decimal(0),
        profit=deal.profit,
        commission=deal.commission,
        swap=deal.swap,
        fee=deal.fee,
        currency=currency,
        executed_at=normalizer.to_utc_msc(deal.time_msc),
        time_msc=deal.time_msc,
        data_origin=data_origin,
    )
