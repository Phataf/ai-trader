"""Journées du serveur que le contrôle qualité connaît : liste fermée, jamais une heure libre.

Une barre ``D1`` s'ouvre à minuit UTC par défaut. Un jeu qui suit une autre journée la nomme dans les paramètres de son
générateur, avec son empreinte ; ``declared_day`` la relit. Absente, inconnue ou altérée : minuit UTC, donc un jeu mal
aligné reste refusé. Un jeu qui n'est pas ``SIMULATED`` n'en déclare aucune.

``new-york-17`` : la journée commence à 17 h à New York (22 h UTC l'hiver, 21 h l'été). C'est une **hypothèse** pour des
données simulées ; aucune valeur d'ici n'est celle de XM (H-CLK-03, non mesurée). Elle vaut de 2007 à 2037 : avant, la
règle américaine était autre ; après, la liste ne donne plus les heures d'été.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Final

from pydantic import JsonValue

from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import DatasetDescriptor
from traderia.lab.registry.server_day import UTC_MIDNIGHT, DayStart, ServerDay, ServerDayError

NEW_YORK_17: Final = "new-york-17"
SERVER_DAY_KEY: Final = "server_day"
"""Paramètre du générateur qui nomme la journée."""
_FIRST_YEAR: Final = 2007  # premières dates actuelles du changement d'heure américain
_LAST_YEAR: Final = 2037
_WINTER: Final = 22 * 60
_SUMMER: Final = 21 * 60
_SUNDAY: Final = 6


def _sunday(year: int, month: int, rank: int, hour: int) -> datetime:
    """``rank``-ième dimanche du mois, à ``hour`` heures UTC."""
    first = datetime(year, month, 1, hour, tzinfo=UTC)
    return first + timedelta(days=(_SUNDAY - first.weekday()) % 7 + 7 * (rank - 1))


@lru_cache(maxsize=64)
def known_day(day_id: str, *, price_source: str) -> ServerDay:
    """Journée ``day_id`` pour cette source de prix. Les changements d'heure se calculent par la règle américaine (2 h
    locales, deuxième dimanche de mars et premier de novembre) : la même empreinte sur toutes les machines."""
    if day_id != NEW_YORK_17:
        raise ServerDayError(f"journée inconnue du contrôle qualité : {day_id}")
    starts = [DayStart(since=datetime(_FIRST_YEAR, 1, 1, tzinfo=UTC), utc_minute=_WINTER)]
    for year in range(_FIRST_YEAR, _LAST_YEAR + 1):
        starts.append(DayStart(since=_sunday(year, 3, 2, 7), utc_minute=_SUMMER))
        starts.append(DayStart(since=_sunday(year, 11, 1, 6), utc_minute=_WINTER))
    return ServerDay(
        server_day_id=NEW_YORK_17,
        version="1.0.0",
        price_source=price_source,
        starts=tuple(starts),
        basis="DECLARED_ASSUMPTION",
        reference="journée de 17 h à 17 h, heure de New York : hypothèse, non mesurée chez XM",
    )


def is_known(day: ServerDay) -> bool:
    """Vrai pour minuit UTC et pour une journée de la liste, à l'identique."""
    if day.is_default:
        return day == UTC_MIDNIGHT
    if day.server_day_id != NEW_YORK_17 or day.price_source is None:
        return False
    return day == known_day(day.server_day_id, price_source=day.price_source)


def day_parameter(day: ServerDay) -> dict[str, JsonValue]:
    """Ce qu'un descripteur écrit de sa journée."""
    return {"id": day.server_day_id, "version": day.version, "sha256": day.sha256()}


def declared_day(descriptor: DatasetDescriptor) -> ServerDay:
    """Journée que nomme un jeu ``D1`` ``SIMULATED`` ; minuit UTC si elle est absente, inconnue ou altérée."""
    generator = descriptor.generator
    if descriptor.data_origin is not DataOrigin.SIMULATED or descriptor.timeframe != "D1":
        return UTC_MIDNIGHT
    if generator is None or descriptor.price_source is None:
        return UTC_MIDNIGHT
    written = generator.parameters.get(SERVER_DAY_KEY)
    if not isinstance(written, dict) or written.get("id") != NEW_YORK_17:
        return UTC_MIDNIGHT
    day = known_day(NEW_YORK_17, price_source=descriptor.price_source)
    return day if written == day_parameter(day) else UTC_MIDNIGHT


__all__ = ["NEW_YORK_17", "SERVER_DAY_KEY", "day_parameter", "declared_day", "is_known", "known_day"]
