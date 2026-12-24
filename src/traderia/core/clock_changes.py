"""Changements d'heure des États-Unis et de l'Europe entre deux instants.

Une échéance écrite à l'heure du serveur, mais calculée avec l'écart d'aujourd'hui, serait fausse d'une heure après un
changement : l'appelant la refuse si l'un des deux changements tombe avant elle.

Hypothèse ``H-CLK-04`` (``docs/runbook/xm-facts.md``), non vérifiée sur XM : le serveur ne change d'écart qu'aux
dates de ces deux règles, au même instant que la zone. S'il change quelques heures plus tôt, une échéance placée entre
les deux passerait ; le marché des devises est alors fermé. S'il ne change jamais, le refus est seulement de trop.

Aucune date ni aucun écart n'est écrit ici : les règles viennent de la base des fuseaux. Sans elle, rien n'est conclu.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ZONES: Final = ("America/New_York", "Europe/Berlin")
_STEP: Final = timedelta(days=7)  # deux changements d'une même zone sont séparés de plusieurs mois


class ClockRulesMissingError(ValueError):
    """La base des fuseaux manque sur ce poste : les changements d'heure sont inconnus."""


def crosses_clock_change(start: datetime, end: datetime) -> bool:
    """``True`` si l'heure change dans l'une des zones après ``start`` et au plus tard à ``end``."""
    if start.utcoffset() is None or end.utcoffset() is None:
        raise ValueError("instants à fuseau explicite exigés")
    try:
        zones = [ZoneInfo(name) for name in ZONES]
    except (ZoneInfoNotFoundError, ValueError, OSError) as error:
        raise ClockRulesMissingError("base des fuseaux absente ou incomplète") from error
    before = [start.astimezone(zone).utcoffset() for zone in zones]
    moment = start
    while moment < end:
        moment = min(moment + _STEP, end)
        if [moment.astimezone(zone).utcoffset() for zone in zones] != before:
            return True
    return False


__all__ = ["ZONES", "ClockRulesMissingError", "crosses_clock_change"]
