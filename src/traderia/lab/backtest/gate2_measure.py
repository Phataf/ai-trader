"""Mesure de la porte 2 : région, sous-périodes et gains nets, avant l'enregistrement du résultat.

Ce module ne juge rien. ``gate2.assess_gate2`` en tire le rapport ; ``gate2_metrics`` en écrit les valeurs **exactes**
dans le résultat du backtest (``metrics["gate2"]``), que ``registry.gate2_record`` rejuge à chaque admission (ADR 0036,
amendement 1, § 2). Les deux lisent la même mesure, par la même fonction ; seule la précision des sommes diffère.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, localcontext
from typing import Final

from pydantic import JsonValue

from traderia.lab.registry.gate2_record import (
    EXACT,
    GATE2_CRITERIA_VERSION,
    GATE2_EXPOSED_FROM,
    GATE2_KEY,
    GATE2_MIN_DEPTH_TRADING_DAYS,
    GATE2_SUBPERIODS,
    exact_text,
    region_text,
)
from traderia.lab.validation import Segment, Subperiod, TradingCalendar, day_end, day_start

from .costs import RunScenario
from .errors import BacktestError
from .records import RunOutcome, TradeRecord

_SATURDAY: Final = 5  # ``date.weekday()``


class Gate2Error(BacktestError):
    """Évaluation impossible : sous-périodes, région ou scénario contraires aux critères préenregistrés."""


def gate2_depth(calendar: TradingCalendar, start: datetime, end: datetime) -> int:
    """Profondeur de ``[start, end)`` : jours entiers du calendrier, du lundi au vendredi en UTC. Le marché ouvre le
    dimanche soir en UTC, et ces quelques heures appartiennent à la séance du lundi : compter le dimanche ferait de 520
    jours environ vingt mois, pas deux ans. Seul ce décompte écarte le dimanche ; les tiers gardent le calendrier."""
    return sum(day.weekday() < _SATURDAY for day in calendar.within(start, end))


def gate2_region(calendar: TradingCalendar) -> tuple[datetime, datetime]:
    """Région lue par la porte 2 : du premier jour de trading du jeu jusqu'à ``GATE2_EXPOSED_FROM`` (ou jusqu'au minuit
    qui suit son dernier jour, s'il finit avant). Le bloc d'après la période déjà vue n'est jamais ajouté : la région
    est contiguë. Moins de ``GATE2_MIN_DEPTH_TRADING_DAYS`` jours de trading (``gate2_depth``) : refus."""
    start = day_start(calendar.days[0])
    end = min(GATE2_EXPOSED_FROM, day_end(calendar.days[-1]))
    count = gate2_depth(calendar, start, end) if start < end else 0
    if count < GATE2_MIN_DEPTH_TRADING_DAYS:
        raise Gate2Error(
            f"profondeur insuffisante pour la porte 2 : {count} jours de trading avant "
            f"{GATE2_EXPOSED_FROM:%Y-%m-%d}, {GATE2_MIN_DEPTH_TRADING_DAYS} au moins"
        )
    return start, end


def gate2_subperiods(calendar: TradingCalendar, start: datetime, end: datetime) -> tuple[Subperiod, ...]:
    """Les trois tiers contigus de ``[start, end)``, au même nombre de jours de trading entiers (le reste va au
    dernier). Fixés par la région seule : ils sont connus avant toute lecture des résultats."""
    days = calendar.within(start, end)
    if len(days) < GATE2_SUBPERIODS:
        raise Gate2Error("trois sous-périodes : au moins trois jours de trading entiers dans la région")
    size = len(days) // GATE2_SUBPERIODS
    first, second = day_start(days[size]), day_start(days[2 * size])
    return (
        Subperiod(label="1/3", segment=Segment(start=start, end=first, trading_days=size)),
        Subperiod(label="2/3", segment=Segment(start=first, end=second, trading_days=size)),
        Subperiod(label="3/3", segment=Segment(start=second, end=end, trading_days=len(days) - 2 * size)),
    )


def _positions(trades: Sequence[TradeRecord], start: datetime, end: datetime) -> list[tuple[datetime, Decimal]]:
    """(dernière fermeture, gain net) par position ; une fermeture hors de ``[start, end]`` est refusée."""
    grouped: dict[int, list[TradeRecord]] = defaultdict(list)
    for trade in trades:
        grouped[trade.ticket].append(trade)
    positions = []
    for items in grouped.values():
        closed_at = max(item.closed_at for item in items)
        if not start <= closed_at <= end:
            raise Gate2Error(f"trade {items[0].ticket} fermé le {closed_at.isoformat()}, hors de la région lue")
        positions.append((closed_at, sum((item.net_pnl for item in items), Decimal(0))))
    return sorted(positions, key=lambda position: position[0])


@dataclass(frozen=True, slots=True)
class Gate2Gains:
    """Gains nets d'une exécution sur la région lue ; une position compte pour un trade."""

    n_trades: int
    net_realistic: Decimal
    net_spread_stress: Decimal
    subperiod_net: tuple[Decimal, ...]
    subperiod_trades: tuple[int, ...]


def measure_gains(
    realistic: Sequence[TradeRecord], stressed: Sequence[TradeRecord], subperiods: Sequence[Subperiod]
) -> Gate2Gains:
    """Sommes dans le contexte décimal de l'appelant. Une position compte dans le tiers de sa dernière fermeture."""
    start, end = subperiods[0].segment.start, subperiods[-1].segment.end
    positions = _positions(realistic, start, end)
    by_period = [Decimal(0)] * len(subperiods)
    counts = [0] * len(subperiods)
    for closed_at, net in positions:
        index = max(i for i, period in enumerate(subperiods) if period.segment.start <= closed_at)
        by_period[index] += net
        counts[index] += 1
    return Gate2Gains(
        n_trades=len(positions),
        net_realistic=sum((net for _, net in positions), Decimal(0)),
        net_spread_stress=sum((net for _, net in _positions(stressed, start, end)), Decimal(0)),
        subperiod_net=tuple(by_period),
        subperiod_trades=tuple(counts),
    )


def gate2_metrics(
    outcomes: Mapping[RunScenario, RunOutcome], start: datetime, end: datetime, calendar: TradingCalendar
) -> dict[str, JsonValue]:
    """Clé ``gate2`` du résultat d'une exécution : des valeurs, jamais un verdict. Une région sans trois jours de
    trading entiers n'empêche pas d'enregistrer le résultat : la clé dit alors qu'il n'y a pas de mesure, et ce résultat
    ne satisfera jamais la porte."""
    record: dict[str, JsonValue] = {"criteria_version": GATE2_CRITERIA_VERSION}
    stressed = outcomes["SPREAD_STRESS"]
    try:
        subperiods = gate2_subperiods(calendar, start, end)
        with localcontext(EXACT):
            gains = measure_gains(outcomes["REALISTIC"].trades, stressed.trades, subperiods)
    except Gate2Error:
        return {GATE2_KEY: {**record, "refused": "aucune mesure possible sur la région lue"}}
    return {
        GATE2_KEY: {
            **record,
            "region": [region_text(start), region_text(end)],
            "trading_days": gate2_depth(calendar, start, end),
            "n_trades": gains.n_trades,
            "net_realistic": exact_text(gains.net_realistic),
            "net_spread_stress": exact_text(gains.net_spread_stress),
            "spread_multiplier": exact_text(stressed.scenario.spread_multiplier),
            "subperiod_net": [exact_text(net) for net in gains.subperiod_net],
        }
    }


__all__ = [
    "Gate2Error",
    "Gate2Gains",
    "gate2_depth",
    "gate2_metrics",
    "gate2_region",
    "gate2_subperiods",
    "measure_gains",
]
