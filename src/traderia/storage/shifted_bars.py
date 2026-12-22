"""Barres d'un jeu ``SIMULATED`` passé, rejouées à l'heure réelle (port ``BarSource``).

L'horloge reste réelle partout ; seules les dates du jeu sont décalées, d'un nombre entier de semaines, le même pour
tous les processus. Le jour de la semaine et l'heure UTC sont donc gardés. L'heure du serveur ne l'est pas les semaines
où New York n'a pas changé d'heure aux mêmes dates les deux années : une heure d'écart, limite écrite et non corrigée.

Le jeu et son descripteur ne changent pas, la provenance non plus. Une barre n'est rendue qu'une fois close à
``until``. Ni ce module ni ``DatasetBars`` ne comparent ``until`` à l'horloge : l'appelant passe l'heure réelle, jamais
un instant futur.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import BarSource


class ShiftError(ValueError):
    """Décalage qui n'est pas un nombre entier et positif de semaines."""


def shift_of(weeks: int) -> timedelta:
    if weeks < 1:
        raise ShiftError(f"décalage de {weeks} semaines : une au moins")
    return timedelta(weeks=weeks)


class ShiftedBars:
    def __init__(self, source: BarSource, weeks: int) -> None:
        self._source = source
        self._shift = shift_of(weeks)

    @property
    def data_origin(self) -> DataOrigin:
        return self._source.data_origin

    def closed_bars(self, symbol: str, timeframe: Timeframe, *, until: datetime, count: int) -> tuple[Bar, ...]:
        found = self._source.closed_bars(symbol, timeframe, until=until - self._shift, count=count)
        return tuple(bar.model_copy(update={"open_time_utc": bar.open_time_utc + self._shift}) for bar in found)


__all__ = ["ShiftError", "ShiftedBars", "shift_of"]
