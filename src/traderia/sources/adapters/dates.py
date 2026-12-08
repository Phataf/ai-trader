"""Lecture stricte des dates des sources et calcul conservateur des instants de disponibilité.

Une date illisible est un contenu malformé, jamais « aujourd'hui ». Les instants de disponibilité calculés à partir d'un
calendrier de publication sont des majorants nommés : un contenu n'est jamais supposé connu plus tôt qu'il ne l'a été.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, timedelta
from email.utils import parsedate_to_datetime
from typing import Final
from zoneinfo import ZoneInfo

from traderia.sources.adapter import SourceMalformedError

NEW_YORK: Final = ZoneInfo("America/New_York")
_ISO_DATE: Final = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Un millésime ALFRED (realtime_start) est une date sans heure. Hypothèse conservatrice : la valeur est connue au plus
# tard à la fin de cette journée à New York (les publications américaines ont lieu en journée, heure de New York).
VINTAGE_KNOWN_BY: Final = time(23, 59, 59)

# EDGAR accepte les dépôts jusqu'à 22 h, heure de New York (« accessing-edgar-data », lu le 2026-12-08) : un fait daté
# du jour de dépôt est connu au plus tard à 22 h ce jour-là.
EDGAR_LAST_ACCEPTANCE: Final = time(22, 0)

# Commitments of Traders : publication le vendredi à 15 h 30, heure de New York, pour les positions du mardi
# (cadrage 3.2, § 3.1). Les jours fériés la décalent : c'est une affirmation de calendrier, jamais une preuve.
COT_RELEASE_DELAY_DAYS: Final = 3
COT_RELEASE_TIME: Final = time(15, 30)


def parse_iso_date(value: object, what: str) -> date:
    if not isinstance(value, str) or not _ISO_DATE.match(value):
        raise SourceMalformedError(f"{what} : date attendue au format AAAA-MM-JJ")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise SourceMalformedError(f"{what} : date impossible") from None


def parse_iso_day_prefix(value: object, what: str) -> date:
    """Date en tête d'un horodatage (« 2026-12-01T00:00:00.000 ») : seule la date est retenue."""
    if not isinstance(value, str) or len(value) < 10:
        raise SourceMalformedError(f"{what} : horodatage attendu")
    return parse_iso_date(value[:10], what)


def parse_rfc822(value: object, what: str) -> datetime:
    """Date RSS (RFC 822) avec fuseau explicite, convertie en UTC. Sans fuseau : refusée."""
    if not isinstance(value, str) or not value.strip():
        raise SourceMalformedError(f"{what} : date absente")
    try:
        parsed = parsedate_to_datetime(value.strip())
    except (TypeError, ValueError, IndexError):
        raise SourceMalformedError(f"{what} : date RFC 822 illisible") from None
    if parsed.tzinfo is None:
        raise SourceMalformedError(f"{what} : date sans fuseau")
    return parsed.astimezone(UTC)


def parse_utc_timestamp(value: object, what: str) -> datetime:
    """Horodatage ISO 8601 avec fuseau (« 2026-12-01T10:00:00Z » ou « +00:00 »), en UTC."""
    if not isinstance(value, str):
        raise SourceMalformedError(f"{what} : horodatage attendu")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise SourceMalformedError(f"{what} : horodatage illisible") from None
    if parsed.tzinfo is None:
        raise SourceMalformedError(f"{what} : horodatage sans fuseau")
    return parsed.astimezone(UTC)


def new_york(day: date, at: time) -> datetime:
    return datetime.combine(day, at, tzinfo=NEW_YORK).astimezone(UTC)


def vintage_known_by(vintage: date) -> datetime:
    return new_york(vintage, VINTAGE_KNOWN_BY)


def edgar_known_by(filed: date) -> datetime:
    return new_york(filed, EDGAR_LAST_ACCEPTANCE)


def cot_scheduled_release(as_of: date) -> datetime:
    return new_york(as_of + timedelta(days=COT_RELEASE_DELAY_DAYS), COT_RELEASE_TIME)
