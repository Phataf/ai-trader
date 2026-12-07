"""Découverte dynamique des symboles et de leurs caractéristiques (aucun nom de symbole XM écrit en dur).

Le catalogue est relu depuis le terminal ; la comparaison avec le catalogue précédent signale les symboles apparus,
disparus et les caractéristiques modifiées (taille de contrat, pas de volume, niveaux de stop, swaps...) : un
changement chez le courtier ne passe jamais inaperçu. La classe d'actif est déduite des devises, du chemin et du mode
de calcul (hypothèse H-SYM-03, à confirmer en démo) ; dans le doute : ``OTHER``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, fields
from typing import Final

from traderia.core.contracts.enums import AssetClass
from traderia.core.ports import BrokerSymbolInfo, MarketDataPort

FX_MAJOR_CURRENCIES: Final = frozenset({"USD", "EUR", "JPY", "GBP", "CHF", "CAD", "AUD", "NZD"})
METAL_CODES: Final = frozenset({"XAU", "XAG", "XPT", "XPD"})
CRYPTO_CODES: Final = frozenset({"BTC", "ETH", "LTC", "XRP", "BCH", "ADA", "DOT", "SOL", "DOGE"})
CALC_MODE_FOREX: Final = frozenset({0, 5})  # SYMBOL_CALC_MODE_FOREX, FOREX_NO_LEVERAGE
_VOLATILE_FIELDS: Final = frozenset({"spread_points"})  # varie à chaque tick : pas une caractéristique


_PATH_HINTS: Final = (
    (("metal",), AssetClass.METAL),
    (("crypto",), AssetClass.CRYPTO),
    (("energ", "oil"), AssetClass.ENERGY),
    (("indice", "index"), AssetClass.INDEX),
    (("stock", "share", "equit"), AssetClass.STOCK),
)


def _classify_fx(base: str, profit: str) -> AssetClass:
    if base in FX_MAJOR_CURRENCIES and profit in FX_MAJOR_CURRENCIES:
        return AssetClass.FX_MAJOR if "USD" in (base, profit) else AssetClass.FX_MINOR
    return AssetClass.FX_EXOTIC


def classify_asset(info: BrokerSymbolInfo) -> AssetClass:
    path = info.path.lower()
    base, profit = info.currency_base.upper(), info.currency_profit.upper()
    if base in METAL_CODES:
        return AssetClass.METAL
    if base in CRYPTO_CODES:
        return AssetClass.CRYPTO
    for hints, asset in _PATH_HINTS:
        if any(h in path for h in hints):
            return asset
    is_pair = len(base) == 3 and len(profit) == 3 and base != profit
    if info.calc_mode_raw in CALC_MODE_FOREX and is_pair:
        return _classify_fx(base, profit)
    return AssetClass.OTHER


@dataclass(frozen=True, slots=True)
class FieldChange:
    symbol: str
    field: str
    before: object
    after: object


@dataclass(frozen=True, slots=True)
class CatalogueDiff:
    added: tuple[str, ...]
    removed: tuple[str, ...]
    changed: tuple[FieldChange, ...]

    @property
    def empty(self) -> bool:
        return not (self.added or self.removed or self.changed)


def read_catalogue(port: MarketDataPort, names: Iterable[str] | None = None) -> dict[str, BrokerSymbolInfo]:
    """Caractéristiques de tous les symboles du terminal (ou de ceux nommés)."""
    selected = port.symbol_names() if names is None else tuple(names)
    return {name: port.symbol_info(name) for name in selected}


def diff_catalogues(before: Mapping[str, BrokerSymbolInfo], after: Mapping[str, BrokerSymbolInfo]) -> CatalogueDiff:
    changes: list[FieldChange] = []
    for name in sorted(before.keys() & after.keys()):
        old, new = before[name], after[name]
        for f in fields(BrokerSymbolInfo):
            if f.name in _VOLATILE_FIELDS:
                continue
            a, b = getattr(old, f.name), getattr(new, f.name)
            if a != b:
                changes.append(FieldChange(name, f.name, a, b))
    return CatalogueDiff(
        added=tuple(sorted(after.keys() - before.keys())),
        removed=tuple(sorted(before.keys() - after.keys())),
        changed=tuple(changes),
    )
