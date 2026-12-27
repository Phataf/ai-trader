"""Mesure de la porte 2 gardée dans un résultat de backtest, et son jugement (ADR 0036, amendement 1, § 2).

Le backtest écrit ``metrics["gate2"]`` une seule fois, dans le résultat de son exécution : région lue, jours de trading,
trades et gains nets **exacts**, en texte décimal. Aucun verdict n'y figure, et aucun ne serait cru :
``gate2_refusals`` recalcule les cinq critères de la référence (§ 16) depuis ces valeurs, et les recoupe avec les
scénarios du même résultat et avec l'exposition consignée.

- Les critères se jugent sur les valeurs exactes. L'arrondi (``rounded_money``, celui du journal des trades) ne sert
  qu'à comparer un gain à celui de son scénario.
- Une valeur absente, mal formée ou incohérente est un refus, jamais une erreur.
- Le motif ne nomme que G4, G5 et la profondeur. G1 à G3 diraient le signe d'un gain ; un refus sans détail peut donc
  venir d'un gain comme d'une valeur mal formée.

Limite : ces valeurs sont écrites par le laboratoire. Les recoupements voient une valeur incohérente, pas un résultat
entièrement faux.

Les seuils de la porte 2 vivent ici, une seule fois ; ``traderia.lab.backtest.gate2`` les réexporte.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Context, Decimal
from typing import Final

from pydantic import JsonValue, TypeAdapter, ValidationError

from traderia.core.contracts import DataOrigin, UtcDatetime
from traderia.core.contracts.lab import MIN_STRESS_SPREAD_MULTIPLIER, ExperimentResult

GATE2_MIN_TRADES: Final = 150
GATE2_SUBPERIODS: Final = 3
GATE2_MIN_POSITIVE_SUBPERIODS: Final = 2
GATE2_SOURCES: Final = frozenset({DataOrigin.EXTERNAL_HISTORICAL, DataOrigin.XM_DEMO, DataOrigin.XM_REAL})
"""Données admises par la porte 2 : historique externe ou XM."""
GATE2_EXPOSED_FROM: Final = datetime(2025, 1, 1, tzinfo=UTC)
"""Début de la période déjà vue par le cadrage, sous embargo : expositions déclarées pour EURUSD dans
``research/declarations/cadrage-ftmo.yaml`` (prix du 2025-01-01 au 2026-05-17, coûts jusqu'au 2026-05-25). Ne change que
par décision du propriétaire, jamais par un paramètre ; un test la relie à cette déclaration."""
GATE2_MIN_DEPTH_TRADING_DAYS: Final = 520
"""Profondeur minimale du bloc d'avant ``GATE2_EXPOSED_FROM`` : deux ans, comptés du lundi au vendredi."""

GATE2_KEY: Final = "gate2"
GATE2_CRITERIA_VERSION: Final = "1.0.0"
COSTS_BASIS_KEY: Final = "costs_basis"
"""Clé d'un résultat à coûts déclarés, non mesurés. Sa présence suffit, quelle que soit sa valeur."""
EXACT: Final = Context(prec=400)
"""Contexte des sommes exactes : bien au-delà des chiffres qu'un gain peut porter (``_DECIMAL``)."""
_MONEY: Final = Decimal("0.00000001")
_DECIMAL: Final = re.compile(r"-?[0-9]{1,15}(\.[0-9]{1,120})?")
_SCENARIO: Final = re.compile(r"-?[0-9]{1,15}(\.[0-9]{1,8})?(E-[1-8])?")
"""Montant d'un scénario, tel que ``rounded_money`` l'écrit : un montant minuscule porte un exposant."""
_FIELDS: Final = frozenset(
    {
        "criteria_version",
        "region",
        "trading_days",
        "n_trades",
        "net_realistic",
        "net_spread_stress",
        "spread_multiplier",
        "subperiod_net",
    }
)
_MOMENT: Final[TypeAdapter[datetime]] = TypeAdapter(UtcDatetime)
_SATURDAY: Final = 5  # ``date.weekday()``
_NOT_MET: Final = "porte 2 non satisfaite"


def rounded_money(value: Decimal) -> str:
    """Montant du journal des trades et des scénarios : huit décimales, demi vers le pair."""
    return str(value.quantize(_MONEY))


def exact_text(value: Decimal) -> str:
    """Texte décimal exact, sans exposant."""
    return format(value, "f")


def region_text(moment: datetime) -> str:
    """Borne d'une région, écrite comme dans l'exposition consignée."""
    text: str = _MOMENT.dump_python(moment, mode="json")
    return text


@dataclass(frozen=True, slots=True)
class Gate2Values:
    """Valeurs relues, bien formées ; rien n'est encore jugé."""

    region: tuple[str, str]
    trading_days: int
    n_trades: int
    net_realistic: Decimal
    net_spread_stress: Decimal
    spread_multiplier: Decimal
    subperiod_net: tuple[Decimal, ...]


def _number(raw: JsonValue) -> Decimal | None:
    return Decimal(raw) if isinstance(raw, str) and _DECIMAL.fullmatch(raw) else None


def _count(raw: JsonValue) -> int | None:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0 else None


def _texts(raw: JsonValue, size: int) -> list[str] | None:
    if not isinstance(raw, list) or len(raw) != size:
        return None
    texts = [item for item in raw if isinstance(item, str)]
    return texts if len(texts) == size else None


def read_gate2(raw: JsonValue) -> Gate2Values | None:
    """Valeurs de la clé ``gate2`` ; ``None`` si une seule manque, est en trop ou n'a pas la forme attendue."""
    if not isinstance(raw, dict) or raw.keys() != _FIELDS or raw["criteria_version"] != GATE2_CRITERIA_VERSION:
        return None
    region, thirds = _texts(raw["region"], 2), _texts(raw["subperiod_net"], GATE2_SUBPERIODS)
    days, trades = _count(raw["trading_days"]), _count(raw["n_trades"])
    realistic, stressed = _number(raw["net_realistic"]), _number(raw["net_spread_stress"])
    multiplier = _number(raw["spread_multiplier"])
    if region is None or thirds is None or days is None or trades is None:
        return None
    if realistic is None or stressed is None or multiplier is None:
        return None
    by_period = [value for value in map(_number, thirds) if value is not None]
    if len(by_period) != GATE2_SUBPERIODS:
        return None
    return Gate2Values(
        region=(region[0], region[1]),
        trading_days=days,
        n_trades=trades,
        net_realistic=realistic,
        net_spread_stress=stressed,
        spread_multiplier=multiplier,
        subperiod_net=tuple(by_period),
    )


def _bounds(region: tuple[str, str]) -> tuple[datetime, datetime] | None:
    try:
        start, end = (_MOMENT.validate_python(text) for text in region)
    except ValidationError:
        return None
    return (start, end) if start < end else None


def _weekdays(start: datetime, end: datetime) -> int:
    """Jours entiers de ``[start, end)``, du lundi au vendredi en UTC."""
    midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
    first = midnight if midnight == start else midnight + timedelta(days=1)
    count = max((end - first).days, 0)
    return sum((first + timedelta(days=i)).weekday() < _SATURDAY for i in range(count))


def _same_scenario(result: ExperimentResult, name: str, net: Decimal, multiplier: Decimal) -> bool:
    found = [item for item in result.cost_scenarios if item.scenario == name]
    if len(found) != 1 or found[0].spread_multiplier != multiplier:
        return False
    written = found[0].metrics.get("net_pnl")
    return (
        isinstance(written, str)
        and _SCENARIO.fullmatch(written) is not None
        and Decimal(written) == net.quantize(_MONEY)
    )


def _coherent(result: ExperimentResult, values: Gate2Values) -> bool:
    total = Decimal(0)
    for net in values.subperiod_net:
        total = EXACT.add(total, net)
    return (
        total == values.net_realistic
        and values.n_trades == result.n_observations
        and _same_scenario(result, "REALISTIC", values.net_realistic, Decimal(1))
        and _same_scenario(result, "SPREAD_STRESS", values.net_spread_stress, values.spread_multiplier)
    )


def gate2_refusals(result: ExperimentResult, exposed: Iterable[tuple[str, str]]) -> list[str]:
    """Vide si ``result``, résultat d'une exécution, satisfait la porte 2. ``exposed`` : bornes des expositions
    consignées pour cette exécution, en texte ; une seule période, celle de la mesure, est admise."""
    values = read_gate2(result.metrics.get(GATE2_KEY))
    bounds = None if values is None else _bounds(values.region)
    if values is None or bounds is None or set(exposed) != {values.region}:
        return [_NOT_MET]
    start, end = bounds
    if values.trading_days > _weekdays(start, end) or not _coherent(result, values):
        return [_NOT_MET]
    gains = (
        values.net_realistic > 0
        and values.net_spread_stress > 0
        and values.spread_multiplier >= MIN_STRESS_SPREAD_MULTIPLIER
        and sum(net > 0 for net in values.subperiod_net) >= GATE2_MIN_POSITIVE_SUBPERIODS
    )
    named = {
        "G4": values.n_trades >= GATE2_MIN_TRADES,
        "G5": set(result.data_origins) <= GATE2_SOURCES and COSTS_BASIS_KEY not in result.metrics,
        "profondeur": end <= GATE2_EXPOSED_FROM and values.trading_days >= GATE2_MIN_DEPTH_TRADING_DAYS,
    }
    missed = [name for name, met in named.items() if not met]
    if missed:
        return [f"{_NOT_MET} ({', '.join(missed)})"]
    return [] if gains else [_NOT_MET]


__all__ = [
    "COSTS_BASIS_KEY",
    "EXACT",
    "GATE2_CRITERIA_VERSION",
    "GATE2_EXPOSED_FROM",
    "GATE2_KEY",
    "GATE2_MIN_DEPTH_TRADING_DAYS",
    "GATE2_MIN_POSITIVE_SUBPERIODS",
    "GATE2_MIN_TRADES",
    "GATE2_SOURCES",
    "GATE2_SUBPERIODS",
    "Gate2Values",
    "exact_text",
    "gate2_refusals",
    "read_gate2",
    "region_text",
    "rounded_money",
]
