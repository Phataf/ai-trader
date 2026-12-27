"""Période ouverte à la recherche et jours scellés : règle décidée par le propriétaire, dates écrites ici seulement.

- **Recherche** : ``[RESEARCH_START, RESEARCH_END)``. Rien d'autre ne se lit sur des données de marché, de tout
  instrument et de toute source. Les barres d'avant ``RESEARCH_START`` sont déjà vues ou réservées.
- **Séparation** : de ``RESEARCH_END`` au premier scellé, cinq jours de semaine, jamais lue.
- **Premier scellé** : ``FIRST_SEALED``, des jours passés. **Second scellé** : à partir de ``SECOND_SEALED_START``.

Aucun réglage ni option ne déplace ces dates : les changer est une décision du propriétaire. Les données simulées ne
sont pas concernées. Une ouverture passera par un chemin à part, qui n'existe pas encore.

La borne de fin est tenue au lancement, au registre (``registry.exposure``), à la lecture des prix
(``backtest.feed.load_dataset_bars``) et au catalogue (``data.catalog.DatasetCatalog.register``). La borne de début ne
l'est qu'au lancement (``backtest.launch``) : les fonctions communes servent aussi à d'autres périodes.

Limite : une écriture directe dans la base du registre, ou un programme hors du projet, n'est pas refusé ici."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Final, Literal

from traderia.core.contracts.enums import DataOrigin

RESEARCH_START: Final = datetime(2026, 5, 25, tzinfo=UTC)
RESEARCH_END: Final = datetime(2026, 6, 24, tzinfo=UTC)
"""Fin exclue : une barre close à cet instant est encore admise."""
FIRST_SEALED: Final = (datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 12, 23, tzinfo=UTC))
SECOND_SEALED_START: Final = datetime(2027, 1, 1, tzinfo=UTC)

PeriodRefusal = Literal["SEALED_DAYS", "CLOSED_PERIOD"]
PERIOD_REFUSALS: Final[Mapping[str, str]] = {
    "SEALED_DAYS": (
        f"jours scellés : aucune donnée de marché après le {RESEARCH_END:%Y-%m-%d %H:%M} UTC avant une ouverture "
        "décidée par le propriétaire"
    ),
    "CLOSED_PERIOD": (
        f"période fermée à la recherche : aucune donnée de marché avant le {RESEARCH_START:%Y-%m-%d %H:%M} UTC, déjà "
        "vue ou réservée"
    ),
}


def on_market_data(origins: Iterable[DataOrigin]) -> bool:
    """Vrai si une seule des provenances n'est pas ``SIMULATED``."""
    return any(origin is not DataOrigin.SIMULATED for origin in origins)


def reaches_sealed_days(origins: Iterable[DataOrigin], end: datetime) -> bool:
    """Vrai si des données de marché finissent après ``RESEARCH_END`` ; ``end`` est exclue."""
    return on_market_data(origins) and end > RESEARCH_END


def period_refusal(origins: Iterable[DataOrigin], start: datetime, end: datetime) -> PeriodRefusal | None:
    """Motif qui interdit de lancer une recherche sur ``[start, end)``, ou ``None``. ``start`` et ``end`` sont les
    bornes **lues** (``read_window``), jamais celles du segment scellé que l'expérience déclare."""
    origins = tuple(origins)
    if reaches_sealed_days(origins, end):
        return "SEALED_DAYS"
    return "CLOSED_PERIOD" if on_market_data(origins) and start < RESEARCH_START else None
