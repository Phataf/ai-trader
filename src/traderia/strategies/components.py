"""Composants déterministes : fonctions pures de barres closes, sans horloge, sans état, sans accès au livre.

``COMPONENTS`` est une liste **fermée** : une stratégie ne compose que ses éléments, à l'identique. Aucun composant ne
gère une position ouverte, n'y ajoute, n'élargit un stop, ni ne choisit une taille : martingale, grille et moyenne à la
baisse n'ont donc aucune brique (règle absolue 6). Changer le calcul d'un composant, c'est changer sa version.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from types import MappingProxyType
from typing import Final, Literal

from traderia.core.contracts import Bar
from traderia.core.contracts.lab import StrategyComponent


def average_range(bars: Sequence[Bar]) -> Decimal:
    """Amplitude moyenne (plus haut moins plus bas)."""
    return sum((b.high - b.low for b in bars), Decimal(0)) / len(bars)


def channel(bars: Sequence[Bar]) -> tuple[Decimal, Decimal]:
    """Plus haut et plus bas des barres."""
    return max(b.high for b in bars), min(b.low for b in bars)


def direction(bars: Sequence[Bar]) -> Literal[-1, 0, 1]:
    """Sens de la dernière clôture par rapport à la première (0 : aucune tendance)."""
    first, last = bars[0].close, bars[-1].close
    return 1 if last > first else -1 if last < first else 0


def mean_close(bars: Sequence[Bar]) -> Decimal:
    return sum((b.close for b in bars), Decimal(0)) / len(bars)


def deviation(bars: Sequence[Bar]) -> Decimal:
    """Écart type (population) des clôtures."""
    mean = mean_close(bars)
    return (sum(((b.close - mean) ** 2 for b in bars), Decimal(0)) / len(bars)).sqrt()


def price_quantum(bars: Sequence[Bar]) -> Decimal:
    """Plus petite unité décimale présente dans les prix des barres : un niveau calculé n'est jamais plus grossier,
    même si la dernière clôture s'écrit sans ses zéros finaux. Le pas de cotation du symbole relève de la passerelle."""
    exponents = [
        e for b in bars for p in (b.open, b.high, b.low, b.close) if isinstance(e := p.as_tuple().exponent, int)
    ]
    return Decimal(1).scaleb(min(0, *exponents))


def _component(
    role: Literal["SIGNAL", "FILTER", "ENTRY", "EXIT"], name: str, parameters: tuple[str, ...], description: str
) -> StrategyComponent:
    return StrategyComponent(
        role=role,
        component_id=name,
        component_version="1.0.0",
        parameter_names=parameters,
        description=description,
    )


COMPONENTS: Final[Mapping[str, StrategyComponent]] = MappingProxyType(
    {
        c.component_id: c
        for c in (
            _component(
                "SIGNAL", "channel-breakout", ("timeframe", "lookback"), "clôture hors du canal des barres précédentes"
            ),
            _component(
                "SIGNAL",
                "deviation-extension",
                ("timeframe", "lookback", "entry_deviations"),
                "clôture éloignée de la moyenne des barres précédentes",
            ),
            _component("FILTER", "daily-trend", ("trend_lookback",), "sens des clôtures journalières, même sens seul"),
            _component("ENTRY", "single-market-entry", (), "une entrée au marché, jamais avec une exposition ouverte"),
            _component("EXIT", "range-stop", ("stop_ranges",), "stop serveur en amplitudes moyennes"),
            _component("EXIT", "range-target", ("target_ranges",), "objectif serveur en amplitudes moyennes"),
            _component("EXIT", "deviation-stop", ("stop_deviations",), "stop serveur en écarts types"),
            _component("EXIT", "mean-target", (), "objectif serveur à la moyenne"),
        )
    }
)

STOP_COMPONENTS: Final = frozenset({"range-stop", "deviation-stop"})
TARGET_COMPONENTS: Final = frozenset({"range-target", "mean-target"})
