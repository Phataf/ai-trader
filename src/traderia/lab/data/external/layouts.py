"""Gabarits déclaratifs des fichiers CSV d'une source externe : séparateur, en-tête attendu, rôle de chaque colonne,
liste fermée de formats de date et côté du prix. Un format n'est jamais deviné : une colonne inconnue ou manquante
refuse le fichier, une ligne illisible est écartée et comptée (``RowIssue``). Aucune valeur n'est corrigée ni arrondie.

Deux gabarits sont fournis, chacun porté par une hypothèse nommée tant qu'aucun fichier réel n'a été lu (décision
SOURCE-HISTO du propriétaire) :

- **H-IMPORT-02** : ``bid_ask_candles_layout`` — deux fichiers par symbole et unité, un par côté, en-tête
  ``Gmt time,Open,High,Low,Close,Volume``, horodatage ``JJ.MM.AAAA HH:MM:SS.mmm`` en UTC (exports de bougies de type
  Dukascopy) ; le volume n'est pas un nombre de ticks ;
- **H-IMPORT-03** : ``compact_semicolon_layout`` — sans en-tête, séparateur point-virgule, horodatage
  ``AAAAMMJJ HHMMSS``, barres au Bid seul (fichiers de type HistData, en UTC-5 fixe).

Le prix moyen (``MID``) est refusé dans cet incrément : le moteur suppose des barres Bid (H-BT-01).
"""

from __future__ import annotations

import csv
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Final, Literal

from ..mt5_csv import CsvFormatError, RowIssue
from .time_convention import TimeConvention

PriceSide = Literal["BID", "ASK"]
Role = Literal["time", "open", "high", "low", "close", "volume"]
REQUIRED_ROLES: Final = ("time", "open", "high", "low", "close")
KNOWN_ROLES: Final = frozenset({*REQUIRED_ROLES, "volume"})


@dataclass(frozen=True, slots=True)
class CsvLayout:
    """Description d'un format. ``header`` : noms attendus, dans l'ordre, ou ``None`` pour un fichier sans en-tête ;
    ``columns`` : rôle de chaque colonne, dans le même ordre ; ``volume_is_ticks`` : le volume compte des ticks et
    devient ``tick_volume`` (sinon il ne sert qu'à reconnaître une barre de remplissage)."""

    name: str
    delimiter: str
    header: tuple[str, ...] | None
    columns: tuple[str, ...]
    time_formats: tuple[str, ...]
    side: PriceSide
    volume_is_ticks: bool = False

    def __post_init__(self) -> None:
        if self.side not in ("BID", "ASK"):
            raise ValueError(f"côté du prix {self.side!r} refusé : prix moyen ou inconnu, seuls BID et ASK")
        missing = [role for role in REQUIRED_ROLES if role not in self.columns]
        unknown = [role for role in self.columns if role not in KNOWN_ROLES]
        if missing or unknown or len(set(self.columns)) != len(self.columns):
            raise ValueError(f"gabarit {self.name} : rôles manquants {missing}, inconnus {unknown} ou en double")
        if self.header is not None and len(self.header) != len(self.columns):
            raise ValueError(f"gabarit {self.name} : en-tête et colonnes de longueurs différentes")
        if not self.time_formats or len(self.delimiter) != 1:
            raise ValueError(f"gabarit {self.name} : formats de date et séparateur d'un caractère exigés")


def bid_ask_candles_layout(side: PriceSide) -> CsvLayout:
    """H-IMPORT-02 : un fichier de bougies d'un côté (Bid ou Ask), en UTC."""
    return CsvLayout(
        name=f"bid-ask-candles-{str(side).lower()}",
        delimiter=",",
        header=("Gmt time", "Open", "High", "Low", "Close", "Volume"),
        columns=("time", "open", "high", "low", "close", "volume"),
        time_formats=("%d.%m.%Y %H:%M:%S.%f",),
        side=side,
    )


def compact_semicolon_layout() -> CsvLayout:
    """H-IMPORT-03 : barres au Bid seul, sans en-tête, séparateur point-virgule."""
    return CsvLayout(
        name="compact-semicolon-bid",
        delimiter=";",
        header=None,
        columns=("time", "open", "high", "low", "close", "volume"),
        time_formats=("%Y%m%d %H%M%S",),
        side="BID",
    )


@dataclass(frozen=True, slots=True)
class SideRow:
    """Bougie d'un côté, convertie en UTC, avec sa ligne dans le fichier source."""

    line: int
    at: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal


@dataclass(slots=True)
class SideSeries:
    rows: list[SideRow] = field(default_factory=list)
    issues: list[RowIssue] = field(default_factory=list)
    rows_read: int = 0


def _decimal(text: str, column: str) -> Decimal:
    try:
        value = Decimal(text.strip())
    except InvalidOperation as error:
        raise ValueError(f"nombre illisible (colonne {column})") from error
    if not value.is_finite():
        raise ValueError(f"nombre non fini (colonne {column})")
    return value


def _parse_time(text: str, formats: tuple[str, ...]) -> datetime:
    for pattern in formats:
        try:
            return datetime.strptime(text.strip(), pattern)  # noqa: DTZ007 - fuseau appliqué par la convention
        except ValueError:
            continue
    raise ValueError("horodatage hors des formats déclarés")


def _records(path: Path, layout: CsvLayout) -> Iterator[tuple[int, list[str]]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.reader(handle, delimiter=layout.delimiter)
        if layout.header is not None:
            header = [name.strip() for name in next(reader, [])]
            if tuple(header) != layout.header:
                raise CsvFormatError(f"{path.name} : ligne 1, en-tête différent de l'attendu {list(layout.header)}")
        for record in reader:
            if record:
                yield reader.line_num, record


def _row(line: int, record: list[str], layout: CsvLayout, convention: TimeConvention) -> SideRow:
    if len(record) != len(layout.columns):
        raise ValueError("nombre de champs différent du gabarit")
    values = dict(zip(layout.columns, record, strict=True))
    moment = convention.to_utc(_parse_time(values["time"], layout.time_formats))
    if moment is None:
        raise ValueError("heure inexistante dans la convention")
    o, h, low, c = (_decimal(values[name], name) for name in ("open", "high", "low", "close"))
    if min(o, h, low, c) <= 0:
        raise ValueError("prix nul ou négatif")
    if not (low <= min(o, c) and h >= max(o, c)):
        raise ValueError("bougie incohérente (high/low)")
    volume = _decimal(values["volume"], "volume") if "volume" in values else Decimal(0)
    if volume < 0:
        raise ValueError("volume négatif")
    return SideRow(line=line, at=moment, open=o, high=h, low=low, close=c, volume=volume)


def read_layout_csv(path: Path, layout: CsvLayout, convention: TimeConvention) -> SideSeries:
    """Lit un fichier selon son gabarit ; les lignes refusées sont comptées, jamais devinées."""
    result = SideSeries()
    for line, record in _records(path, layout):
        result.rows_read += 1
        try:
            result.rows.append(_row(line, record, layout, convention))
        except ValueError as error:
            result.issues.append(RowIssue(line, str(error)))
    return result
