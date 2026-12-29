"""Les séances de XM, déclarées par le propriétaire d'après l'écran (``config/demo/market_sessions.yaml``, versionné,
sans identifiant).

Le paquet Python ne les donne pas (hypothèse H-SYM-01) ; le gardien les exportera. En attendant, elles se relèvent à
l'écran, compte par compte et symbole par symbole, **à l'heure du serveur**, avec la date du relevé et sa date de fin.
Rien n'est deviné : un compte ou un symbole absent n'a pas de séances, et son marché n'est alors jamais tenu pour
fermé. Les sept jours s'écrivent, même vides : un jour oublié se lirait « fermé ».

Les jours fériés ne s'écrivent pas : un tel jour semble ouvert, ce qui est le côté sans danger.

L'emplacement est fixe. Un fichier absent ne déclare rien ; un fichier qui n'est pas entièrement valide est refusé.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator, model_validator

from traderia.config.loading import ConfigError, parse_yaml
from traderia.core.contracts.base import Symbol
from traderia.core.contracts.enums import Weekday
from traderia.core.contracts.market import TradingSession

SESSIONS_FILE: Final = Path(__file__).resolve().parents[3] / "config" / "demo" / "market_sessions.yaml"
MAX_VALID_CALENDAR_DAYS: Final = 92  # au-delà, le relevé se refait

_DemoAccount = Annotated[str, StringConstraints(pattern=r"^xm-demo-[a-z0-9][a-z0-9\-]*$", max_length=40)]
_Range = Annotated[str, StringConstraints(pattern=r"^([01]\d|2[0-3]):[0-5]\d-(([01]\d|2[0-3]):[0-5]\d|24:00)$")]
_DayName = Literal["sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"]
_DAY_NAMES: Final[tuple[_DayName, ...]] = ("sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday")


def _minutes(text: str) -> int:
    hours, minutes = text.split(":")
    return int(hours) * 60 + int(minutes)


def _bounds(one: str) -> tuple[int, int]:
    start, end = one.split("-")
    return _minutes(start), _minutes(end)


class _Day(BaseModel):
    """Les deux colonnes de l'écran."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    quote: tuple[_Range, ...]
    trade: tuple[_Range, ...]

    @field_validator("quote", "trade")
    @classmethod
    def _ends_after_it_starts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for one in value:
            start, end = _bounds(one)
            if end <= start:
                raise ValueError("une séance finit après son début ; à minuit, elle se coupe en deux")
        return value


class _Declared(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    observed_on: date
    valid_until: date
    evidence: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    days: dict[_DayName, _Day]

    @model_validator(mode="after")
    def _coherence(self) -> _Declared:
        if not timedelta(0) <= self.valid_until - self.observed_on <= timedelta(days=MAX_VALID_CALENDAR_DAYS):
            raise ValueError(f"un relevé vaut au plus {MAX_VALID_CALENDAR_DAYS} jours calendaires")
        if set(self.days) != set(_DAY_NAMES):
            raise ValueError("les sept jours s'écrivent, même vides")
        if not any(day.quote or day.trade for day in self.days.values()):
            raise ValueError("aucune séance dans la semaine")
        return self


class _SessionsFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1]
    accounts: Annotated[
        dict[_DemoAccount, Annotated[dict[Symbol, _Declared], Field(min_length=1)]], Field(min_length=1)
    ]


@dataclass(frozen=True, slots=True, kw_only=True)
class DeclaredSessions:
    """Un symbole d'un compte. ``sessions`` : cotation et négociation réunies, à l'heure du serveur."""

    observed_on: date
    valid_until: date
    evidence: str
    sessions: tuple[TradingSession, ...]


def load_declared_sessions() -> Mapping[str, Mapping[str, DeclaredSessions]]:
    """Par compte, puis par symbole exact. Vide si le fichier n'existe pas ; ``ConfigError`` s'il existe et qu'il est
    illisible ou pas entièrement valide."""
    name = SESSIONS_FILE.name
    try:
        text = SESSIONS_FILE.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError):
        raise ConfigError(f"{name} : illisible") from None
    data = parse_yaml(text, origin=name)
    try:
        found = _SessionsFile.model_validate(data)
    except ValidationError as error:
        fields = ", ".join(".".join(str(part) for part in item["loc"]) for item in error.errors())
        raise ConfigError(f"{name} : non conforme ({fields})") from None
    return {
        account_ref: {symbol: _declared(one) for symbol, one in symbols.items()}
        for account_ref, symbols in found.accounts.items()
    }


def _declared(one: _Declared) -> DeclaredSessions:
    return DeclaredSessions(
        observed_on=one.observed_on,
        valid_until=one.valid_until,
        evidence=one.evidence,
        sessions=tuple(
            TradingSession(day=day, start_minute=start, end_minute=end)
            for day, name in zip(Weekday, _DAY_NAMES, strict=True)
            for start, end in map(_bounds, (*one.days[name].quote, *one.days[name].trade))
        ),
    )


__all__ = ["MAX_VALID_CALENDAR_DAYS", "SESSIONS_FILE", "DeclaredSessions", "load_declared_sessions"]
