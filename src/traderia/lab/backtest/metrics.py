"""Indicateurs descriptifs d'une simulation (en R et en devise du compte) et journal des trades.

Une position partiellement fermée compte pour un seul trade : son R est la somme de ses gains nets divisée par son
risque initial. Les indicateurs sont descriptifs : la validation statistique (intervalles, tests, Sharpe dégonflé)
relève du jalon 2.4. L'empreinte canonique des trades (``trades_sha256``) entre dans les indicateurs : un rejeu doit
redonner exactement les mêmes trades.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Final

import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import JsonValue

from traderia.lab.data.catalog import file_sha256
from traderia.lab.registry.canonical import unsigned_sha256

from .records import RunOutcome, TradeRecord

LIMIT_FILL_RULE: Final = "ONE_TICK_THROUGH"
"""Règle d'exécution des ordres limite, publiée avec leur sort (``docs/lab/backtest.md``, § 4)."""
ZERO: Final = Decimal(0)
_MONEY: Final = Decimal("0.00000001")

JOURNAL_SCHEMA: Final = pa.schema(
    [
        pa.field("ticket", pa.int64(), nullable=False),
        pa.field("intent_id", pa.string(), nullable=False),
        pa.field("symbol", pa.string(), nullable=False),
        pa.field("side", pa.string(), nullable=False),
        pa.field("order_type", pa.string(), nullable=False),
        pa.field("requested_volume", pa.string(), nullable=False),
        pa.field("volume", pa.string(), nullable=False),
        pa.field("partial_fill", pa.bool_(), nullable=False),
        pa.field("opened_at", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("entry_price", pa.string(), nullable=False),
        pa.field("initial_stop", pa.string(), nullable=False),
        pa.field("take_profit", pa.string()),
        pa.field("closed_at", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("exit_price", pa.string(), nullable=False),
        pa.field("exit_reason", pa.string(), nullable=False),
        pa.field("risk_money", pa.string(), nullable=False),
        pa.field("price_pnl", pa.string(), nullable=False),
        pa.field("spread_cost", pa.string(), nullable=False),
        pa.field("slippage_cost", pa.string(), nullable=False),
        pa.field("commission", pa.string(), nullable=False),
        pa.field("swap", pa.string(), nullable=False),
        pa.field("net_pnl", pa.string(), nullable=False),
        pa.field("data_origin_of_execution", pa.string(), nullable=False),
    ]
)
"""Journal des trades ; montants en texte décimal exact (aucun arrondi binaire). L'exécution est toujours simulée."""


def _money(value: Decimal) -> str:
    return str(value.quantize(_MONEY))


def trade_row(trade: TradeRecord) -> dict[str, object]:
    return {
        "ticket": trade.ticket,
        "intent_id": str(trade.intent_id),
        "symbol": trade.symbol,
        "side": trade.side.value,
        "order_type": trade.order_type.value,
        "requested_volume": str(trade.requested_volume.normalize()),
        "volume": str(trade.volume.normalize()),
        "partial_fill": trade.partial_fill,
        "opened_at": trade.opened_at,
        "entry_price": str(trade.entry_price.normalize()),
        "initial_stop": str(trade.initial_stop.normalize()),
        "take_profit": None if trade.take_profit is None else str(trade.take_profit.normalize()),
        "closed_at": trade.closed_at,
        "exit_price": str(trade.exit_price.normalize()),
        "exit_reason": trade.exit_reason,
        "risk_money": _money(trade.risk_money),
        "price_pnl": _money(trade.price_pnl),
        "spread_cost": _money(trade.spread_cost),
        "slippage_cost": _money(trade.slippage_cost),
        "commission": _money(trade.commission),
        "swap": _money(trade.swap),
        "net_pnl": _money(trade.net_pnl),
        "data_origin_of_execution": "SIMULATED",
    }


def trades_digest(trades: Sequence[TradeRecord]) -> str:
    """Empreinte canonique du journal, indépendante du format de fichier et de la version de pyarrow. Les
    identifiants d'intention en sont exclus : ils changent d'un rejeu à l'autre, pas les trades."""
    rows = []
    for trade in trades:
        row = trade_row(trade)
        row.pop("intent_id")
        row["opened_at"] = trade.opened_at.isoformat()
        row["closed_at"] = trade.closed_at.isoformat()
        rows.append(row)
    return unsigned_sha256(rows)


def write_journal(trades: Sequence[TradeRecord], target: Path) -> str:
    """Écrit le journal en Parquet et rend l'empreinte du fichier ; un journal existant n'est jamais réécrit."""
    if target.exists():
        raise FileExistsError(f"journal déjà écrit : {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist([trade_row(t) for t in trades], schema=JOURNAL_SCHEMA)
    temporary = target.with_name("." + target.name + ".tmp")
    pq.write_table(table, temporary, compression="zstd")
    temporary.replace(target)
    return file_sha256(target)


def position_results(trades: Sequence[TradeRecord]) -> list[tuple[Decimal, Decimal]]:
    """(gain net, risque initial) par position, dans l'ordre de leur dernière fermeture."""
    grouped: dict[int, list[TradeRecord]] = defaultdict(list)
    for trade in trades:
        grouped[trade.ticket].append(trade)
    ordered = sorted(grouped.values(), key=lambda items: (max(t.closed_at for t in items), items[0].ticket))
    return [(sum((t.net_pnl for t in items), ZERO), sum((t.risk_money for t in items), ZERO)) for items in ordered]


def trade_count(outcome: RunOutcome) -> int:
    """Nombre de trades : positions fermées, une position partiellement fermée comptant pour un."""
    return len({trade.ticket for trade in outcome.trades})


def r_values(trades: Sequence[TradeRecord]) -> list[float]:
    return [float(net / risk) for net, risk in position_results(trades) if risk > 0]


def _max_drawdown(values: Sequence[float]) -> float:
    peak = cumulative = worst = 0.0
    for value in values:
        cumulative += value
        peak = max(peak, cumulative)
        worst = max(worst, peak - cumulative)
    return worst


def _max_losing_streak(values: Sequence[float]) -> int:
    streak = longest = 0
    for value in values:
        streak = streak + 1 if value < 0 else 0
        longest = max(longest, streak)
    return longest


def summarize(outcome: RunOutcome) -> dict[str, JsonValue]:
    """Indicateurs descriptifs d'une simulation, valeurs JSON (flottants finis, entiers, textes)."""
    r = r_values(outcome.trades)
    wins = [value for value in r if value > 0]
    losses = [value for value in r if value < 0]
    total = sum((t.net_pnl for t in outcome.trades), ZERO)
    reasons = Counter(t.exit_reason for t in outcome.trades)
    metrics: dict[str, JsonValue] = {
        "n_trades": len(r),
        "n_wins": len(wins),
        "win_rate": len(wins) / len(r) if r else None,
        "mean_r": statistics.fmean(r) if r else None,
        "median_r": statistics.median(r) if r else None,
        "std_r": statistics.stdev(r) if len(r) > 1 else None,
        "total_r": sum(r),
        "profit_factor": sum(wins) / -sum(losses) if losses else None,
        "max_drawdown_r": _max_drawdown(r),
        "max_consecutive_losses": _max_losing_streak(r),
        "net_pnl": _money(total),
        "commission": _money(sum((t.commission for t in outcome.trades), ZERO)),
        "swap": _money(sum((t.swap for t in outcome.trades), ZERO)),
        "spread_cost": _money(sum((t.spread_cost for t in outcome.trades), ZERO)),
        "slippage_cost": _money(sum((t.slippage_cost for t in outcome.trades), ZERO)),
        "initial_balance": _money(outcome.initial_balance),
        "final_balance": _money(outcome.final_balance),
        "return_fraction": float((outcome.final_balance - outcome.initial_balance) / outcome.initial_balance),
        "max_equity_drawdown": _money(outcome.max_equity_drawdown),
        "max_equity_drawdown_fraction": float(outcome.max_equity_drawdown_fraction),
        "exit_reasons": {key: reasons[key] for key in sorted(reasons)},
        "end_of_data_closes": reasons.get("END_OF_DATA", 0),
        "partial_fills": sum(1 for t in outcome.trades if t.partial_fill and t.exit_reason != "PARTIAL_CLOSE"),
        "order_events": {key: value for key, value in sorted(outcome.counts.items())},
        "execution_counts": {key: value for key, value in sorted(outcome.execution_counts.items())},
        "data_gaps": len(outcome.gaps),
        "missing_bars": sum(gap.missing_bars for gap in outcome.gaps),
        "bars_processed": outcome.bars_processed,
        "decisions": outcome.decisions,
        "trades_sha256": trades_digest(outcome.trades),
    }
    if outcome.limit_counts:  # absent sinon : le résultat d'une stratégie sans ordre limite ne change pas
        metrics["limit_orders"] = {
            "fill_rule": LIMIT_FILL_RULE,
            "fill_rate": outcome.limit_counts["filled"] / outcome.limit_counts["placed"],
            **outcome.limit_counts,
        }
    return metrics
