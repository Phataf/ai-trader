"""Composants déterministes : fonctions pures de barres closes, sans horloge, sans état, sans accès au livre.

``COMPONENTS`` est une liste **fermée** : une stratégie ne compose que ses éléments, à l'identique. Aucun composant ne
gère une position ouverte, n'y ajoute, n'élargit un stop, ni ne choisit une taille : martingale, grille et moyenne à la
baisse n'ont donc aucune brique (règle absolue 6). Changer le calcul d'un composant, c'est changer sa version.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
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


DAY: Final = timedelta(days=1)
MAX_CLOSED_DAYS: Final = 4
"""Plus longue fermeture admise entre deux barres journalières : un pont de Pâques (vendredi à lundi)."""
CLOCK_SHIFT: Final = timedelta(hours=1)
"""Décalage en UTC des journées du serveur quand il change d'heure."""


def missing_days(days: Sequence[Bar], now: datetime) -> tuple[int, int]:
    """Journées sans barre : le plus long trou entre deux barres journalières, puis celles entre la dernière et la
    journée en cours à ``now``. Une journée dure 24 h depuis l'ouverture d'une barre journalière ; entre deux barres,
    une heure de décalage (changement d'heure du serveur) ne compte pas."""
    opens = [b.open_time_utc for b in days]
    gaps = ((opens[i] - opens[i - 1] + DAY / 2) // DAY - 1 for i in range(1, len(opens)))
    return max(gaps, default=0), (now - days[-1].open_time_utc) // DAY - 1


def traded_since(days: Sequence[Bar], recent: Sequence[Bar], now: datetime) -> bool:
    """Vrai si une barre de ``recent`` s'est ouverte après la dernière barre journalière et avant la journée en cours :
    le marché était ouvert, donc une barre journalière manque. La première et la dernière heure de cet intervalle sont
    ignorées : après un changement d'heure du serveur, leurs barres peuvent appartenir à la journée voisine."""
    last = days[-1].open_time_utc
    today = last + DAY * ((now - last) // DAY)
    return any(last + DAY + CLOCK_SHIFT <= b.open_time_utc < today - CLOCK_SHIFT for b in recent)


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
    role: Literal["SIGNAL", "FILTER", "ENTRY", "EXIT"],
    name: str,
    parameters: tuple[str, ...],
    description: str,
    version: str = "1.0.0",
) -> StrategyComponent:
    return StrategyComponent(
        role=role,
        component_id=name,
        component_version=version,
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
            _component(
                "FILTER",
                "daily-trend",
                ("trend_lookback",),
                "sens des clôtures journalières à jour, même sens seul",
                version="1.1.0",  # 1.0.0 : aucune règle de fraîcheur
            ),
            _component("ENTRY", "single-market-entry", (), "une entrée au marché, jamais avec une exposition ouverte"),
            _component(
                "EXIT",
                "range-stop",
                ("stop_ranges",),
                "stop serveur en amplitudes moyennes, depuis la cotation exécutable à la décision",
                version="1.1.0",  # 1.0.0 : depuis la clôture de la barre
            ),
            _component(
                "EXIT",
                "range-target",
                ("target_ranges",),
                "objectif serveur en amplitudes moyennes, depuis la cotation exécutable à la décision",
                version="1.1.0",  # 1.0.0 : depuis la clôture de la barre
            ),
            _component(
                "EXIT",
                "deviation-stop",
                ("stop_deviations",),
                "stop serveur en écarts types, depuis la cotation exécutable à la décision",
                version="1.1.0",  # 1.0.0 : depuis la clôture de la barre
            ),
            _component("EXIT", "mean-target", (), "objectif serveur à la moyenne"),
        )
    }
)

STOP_COMPONENTS: Final = frozenset({"range-stop", "deviation-stop"})
TARGET_COMPONENTS: Final = frozenset({"range-target", "mean-target"})
