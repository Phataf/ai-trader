"""Lecture d'un export CSV de barres MetaTrader 5 (historique externe).

Format attendu (en-tête obligatoire, séparateur virgule) : ``datetime,open,high,low,close`` puis, facultatifs,
``volume`` ou ``tick_volume`` (nombre de ticks), ``spread`` (en points) et ``real_volume``. Toute autre colonne est
refusée : un format qui dérive doit être relu, pas deviné. ``datetime`` au format ``AAAA-MM-JJ HH:MM[:SS]`` (ou avec
``T``), sans fuseau ; sa convention est déclarée par ``TimeBasis`` et conservée dans le descripteur.

Une ligne illisible ou incohérente n'interrompt pas la lecture : elle est écartée et comptée (``RowIssue``) pour le
rapport de qualité. Aucune valeur n'est corrigée ni arrondie.
"""

from __future__ import annotations

import csv
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Final, Literal
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.market import Timeframe
from traderia.storage.market import TIMEFRAMES

REQUIRED: Final = ("datetime", "open", "high", "low", "close")
OPTIONAL: Final = frozenset({"volume", "tick_volume", "spread", "real_volume"})
_FORMATS: Final = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M")
_NEW_YORK: Final = ZoneInfo("America/New_York")
_EASTERN_EUROPE: Final = ZoneInfo("Europe/Athens")


class CsvFormatError(ValueError):
    """En-tête absent, colonne inconnue ou obligatoire manquante : le fichier n'est pas lu."""


@dataclass(frozen=True, slots=True)
class TimeBasis:
    """Convention horaire de la source.

    - ``UTC`` : horodatages déjà en UTC ;
    - ``SERVER_NY_OFFSET`` : heure d'un serveur MT5 calée sur New York plus ``offset_hours`` (convention courante :
      +7 h, la semaine s'ouvrant à 00:00 serveur), changements d'heure américains compris. C'est le cas des données de
      ``research/sim_v2`` (vérifié sur les ouvertures hebdomadaires, ``params.yaml``) ;
    - ``SERVER_EASTERN_EUROPE`` : heure d'un serveur MT5 à l'heure d'Europe de l'Est (``Europe/Athens``), changements
      d'heure européens compris (règle H1 2.0.0).
    """

    kind: Literal["UTC", "SERVER_NY_OFFSET", "SERVER_EASTERN_EUROPE"]
    offset_hours: int = 0

    def __post_init__(self) -> None:
        if self.kind != "SERVER_NY_OFFSET" and self.offset_hours:
            raise ValueError("aucun décalage pour cette convention horaire")
        if not -12 <= self.offset_hours <= 14:
            raise ValueError("décalage hors plage")

    def describe(self) -> str:
        if self.kind == "UTC":
            return "horodatages de la source en UTC, sans conversion"
        if self.kind == "SERVER_EASTERN_EUROPE":
            return (
                "heure du serveur = heure d'Europe de l'Est (Europe/Athens, changements d'heure européens), convertie "
                "en UTC ; heure ambiguë : première occurrence ; heure inexistante : ligne écartée"
            )
        return (
            f"heure du serveur = heure de New York {self.offset_hours:+d} h (changements d'heure américains), "
            "convertie en UTC ; heure ambiguë : première occurrence ; heure inexistante : ligne écartée"
        )

    def to_utc(self, naive: datetime) -> datetime | None:
        """Convertit ; ``None`` si l'heure n'existe pas dans la convention (saut de printemps)."""
        if self.kind == "UTC":
            return naive.replace(tzinfo=UTC)
        zone = _EASTERN_EUROPE if self.kind == "SERVER_EASTERN_EUROPE" else _NEW_YORK
        local = (naive - timedelta(hours=self.offset_hours)).replace(tzinfo=zone)
        roundtrip = local.astimezone(UTC).astimezone(zone).replace(tzinfo=None)
        if roundtrip != local.replace(tzinfo=None):
            return None
        return local.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class RowIssue:
    line: int
    reason: str


@dataclass(slots=True)
class CsvBars:
    """Barres lues dans l'ordre du fichier, doublons compris (le contrôle qualité les compte, l'import les retire)."""

    bars: list[Bar] = field(default_factory=list)
    issues: list[RowIssue] = field(default_factory=list)
    rows_read: int = 0
    has_spread: bool = False
    has_volume: bool = False
    held_back: int = 0
    """Lignes d'une barre finissant après la date de coupure : ni lues au-delà de leur heure, ni comptées."""


def _parse_time(text: str) -> datetime:
    for pattern in _FORMATS:
        try:
            return datetime.strptime(text.strip(), pattern)  # noqa: DTZ007 - fuseau appliqué par TimeBasis
        except ValueError:
            continue
    raise ValueError("horodatage illisible (colonne datetime)")


def _decimal(text: str, column: str) -> Decimal:
    try:
        value = Decimal(text.strip())
    except InvalidOperation as error:
        raise ValueError(f"nombre illisible (colonne {column})") from error
    if not value.is_finite():
        raise ValueError(f"nombre non fini (colonne {column})")
    return value


def _integer(text: str, column: str) -> int:
    value = _decimal(text, column)
    if value != value.to_integral_value():
        raise ValueError(f"entier attendu (colonne {column})")
    return int(value)


def _rows(path: Path) -> Iterator[tuple[int, dict[str, str]]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        header = [name.strip() for name in (reader.fieldnames or [])]
        if not header:
            raise CsvFormatError(f"{path.name} : ligne 1, en-tête absent")
        missing = [name for name in REQUIRED if name not in header]
        unknown = [name for name in header if name not in REQUIRED and name not in OPTIONAL]
        if missing or unknown or len(set(header)) != len(header):
            raise CsvFormatError(  # les noms lus ne sont jamais recopiés : sans en-tête, ce sont des prix
                f"{path.name} : ligne 1, en-tête non reconnu : colonnes manquantes {missing}, "
                f"{len(unknown)} inconnue(s), ou une colonne en double"
            )
        if "volume" in header and "tick_volume" in header:
            raise CsvFormatError(f"{path.name} : ligne 1, volume et tick_volume à la fois")
        reader.fieldnames = header
        for row in reader:
            yield reader.line_num, row


def _ends_after(row: dict[str, str], timeframe: Timeframe, time_basis: TimeBasis, limit: datetime) -> bool:
    """La barre de cette ligne finit-elle après ``limit`` ? Seule la colonne ``datetime`` est lue ; une heure illisible
    ou inexistante répond non, et la ligne suit le chemin ordinaire, qui la signale sans lire ses prix."""
    try:
        moment = time_basis.to_utc(_parse_time(row.get("datetime") or ""))
    except ValueError:
        return False
    return moment is not None and moment + TIMEFRAMES[timeframe] > limit


def read_mt5_bars_csv(
    path: Path,
    *,
    symbol: str,
    timeframe: Timeframe,
    account_ref: str,
    time_basis: TimeBasis,
    data_origin: DataOrigin = DataOrigin.EXTERNAL_HISTORICAL,
    before: datetime | None = None,
) -> CsvBars:
    result = CsvBars()
    for line, row in _rows(path):
        if before is not None and _ends_after(row, timeframe, time_basis, before):
            result.held_back += 1
            continue
        result.rows_read += 1
        if None in row or any(value is None for value in row.values()):
            result.issues.append(RowIssue(line, "nombre de champs différent de l'en-tête"))
            continue
        result.has_spread = "spread" in row
        volume_column = "volume" if "volume" in row else "tick_volume" if "tick_volume" in row else None
        result.has_volume = volume_column is not None
        try:
            naive = _parse_time(row["datetime"])
            moment = time_basis.to_utc(naive)
            if moment is None:
                result.issues.append(RowIssue(line, "heure inexistante dans la convention"))
                continue
            bar = Bar(
                account_ref=account_ref,
                symbol=symbol,
                timeframe=timeframe,
                open_time_utc=moment,
                open=_decimal(row["open"], "open"),
                high=_decimal(row["high"], "high"),
                low=_decimal(row["low"], "low"),
                close=_decimal(row["close"], "close"),
                tick_volume=_integer(row[volume_column], volume_column) if volume_column else 0,
                spread_points=_integer(row["spread"], "spread") if "spread" in row else 0,
                real_volume=_integer(row["real_volume"], "real_volume") if "real_volume" in row else 0,
                data_origin=data_origin,
            )
        except ValidationError as error:
            reasons = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors())
            result.issues.append(RowIssue(line, reasons))
            continue
        except ValueError as error:
            result.issues.append(RowIssue(line, str(error)))
            continue
        result.bars.append(bar)
    return result
