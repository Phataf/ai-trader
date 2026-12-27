"""Barres M15 FICTIVES pour la règle H1 2.0.0 : marché ouvert du dimanche 17:00 au vendredi 17:00 à New York, heures
converties dans le fuseau d'un serveur candidat, nombre de ticks tiré de bosses d'activité placées aux heures de
Londres, New York et Tokyo, avec un bruit à graine fixe. Aucune donnée réelle."""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from typing import Final
from zoneinfo import ZoneInfo

NEW_YORK: Final = ZoneInfo("America/New_York")
LONDON: Final = ZoneInfo("Europe/London")
ATHENS: Final = ZoneInfo("Europe/Athens")
TOKYO: Final = ZoneInfo("Asia/Tokyo")
STEP: Final = timedelta(minutes=15)

SERVERS: Final[dict[str, Callable[[datetime], datetime]]] = {
    "new_york_plus_7": lambda t: t.astimezone(NEW_YORK).replace(tzinfo=None) + timedelta(hours=7),
    "eastern_europe": lambda t: t.astimezone(ATHENS).replace(tzinfo=None),
    "utc_plus_2": lambda t: t.astimezone(UTC).replace(tzinfo=None) + timedelta(hours=2),
    "utc_plus_3": lambda t: t.astimezone(UTC).replace(tzinfo=None) + timedelta(hours=3),
}


def _bump(hour: float, center: float, width: float, height: float) -> float:
    return height * math.exp(-(((hour - center) / width) ** 2))


def _activity(moment: datetime, shape: str) -> float:
    london, new_york, tokyo = (
        t.hour + t.minute / 60 for t in (moment.astimezone(z) for z in (LONDON, NEW_YORK, TOKYO))
    )
    value = 100.0 + _bump(tokyo, 9.5, 2.0, 150)
    value += _bump(london, 8.5, 1.0, 500) + _bump(london, 11.0, 3.5, 200)
    value += _bump(new_york, 8.5, 0.4, 600) + _bump(new_york, 10.0, 0.6, 500) + _bump(new_york, 9.0, 3.0, 300)
    close = 2500 if shape == "london_close" else 300  # 16:00 à Londres : 18:00 sur un serveur d'Europe de l'Est
    return value + _bump(london, 16.0, 0.3, close)


def new_york_server_ticks(when: datetime) -> int:
    """Nombre de ticks sans bruit à cette heure d'un serveur New York + 7 h."""
    moment = (when - timedelta(hours=7)).replace(tzinfo=NEW_YORK).astimezone(UTC)
    return round(_activity(moment, "plain"))


def sessions(start: date, end: date) -> list[datetime]:
    """Ouvertures (UTC) des barres M15, semaines dont le dimanche va de ``start`` à ``end`` inclus."""
    moments: list[datetime] = []
    sunday = start
    while sunday <= end:
        moment = datetime.combine(sunday, time(17), tzinfo=NEW_YORK).astimezone(UTC)
        closing = datetime.combine(sunday + timedelta(days=5), time(17), tzinfo=NEW_YORK).astimezone(UTC)
        while moment < closing:
            moments.append(moment)
            moment += STEP
        sunday += timedelta(days=7)
    return moments


def fictitious_bars(
    server: str, start: date, end: date, *, shape: str = "plain", sigma: float = 0.3, seed: int = 0
) -> list[tuple[datetime, int]]:
    """Heure du serveur et nombre de ticks. ``shape`` : ``plain``, ``london_close``, ``flat`` (profil constant) ou
    ``ramp`` (pente régulière dans la journée du serveur)."""
    rng = random.Random(seed)  # noqa: S311 - jeu fictif reproductible, rien de secret
    convert = SERVERS[server]
    bars: list[tuple[datetime, int]] = []
    for moment in sessions(start, end):
        when = convert(moment)
        if shape == "flat":
            ticks = 300
        elif shape == "ramp":
            ticks = 100 + 10 * (when.hour * 4 + when.minute // 15)
        else:
            noise = math.exp(rng.gauss(0, sigma))
            if rng.random() < 0.01:
                noise *= 4  # annonce isolée
            ticks = max(1, round(_activity(moment, shape) * noise))
        bars.append((when, ticks))
    return bars
