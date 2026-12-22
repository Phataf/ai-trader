"""Barres d'un jeu ``SIMULATED`` documenté, pour le producteur de stratégie (port ``BarSource``).

Un jeu par unité de temps : le dossier d'une version du catalogue (``dataset.json`` et ``data/``). Les séries plus
longues que l'unité de base sont exportées déjà agrégées, chacune avec sa provenance : ni la stratégie ni sa racine
n'agrègent, et ce module n'importe pas le laboratoire.

À l'ouverture : le descripteur se lit par son contrat, le jeu est ``SIMULATED`` et de l'unité demandée, et ses fichiers
sont exactement ceux du descripteur, empreintes comprises. Sinon, refus. Une barre n'est rendue qu'une fois disponible
(``available_at``).

Un jeu est figé : chaque série se lit une seule fois, à sa première demande, puis se sert en mémoire.
"""

from __future__ import annotations

import hashlib
from bisect import bisect_right
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.lab import DatasetDescriptor
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import Clock

from .market import MarketStore

DESCRIPTOR: Final = "dataset.json"
DATA: Final = "data"
_CHUNK: Final = 1 << 20
_END: Final = datetime(9999, 1, 1, tzinfo=UTC)  # après toute barre : la série entière


class DatasetBarsError(RuntimeError):
    """Jeu absent, altéré, d'une autre provenance ou d'une autre unité, ou lecture mal datée."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _checked(directory: Path, timeframe: Timeframe) -> DatasetDescriptor:
    try:
        descriptor = DatasetDescriptor.model_validate_json((directory / DESCRIPTOR).read_bytes())
    except (OSError, ValueError) as error:
        raise DatasetBarsError(f"jeu {timeframe} : descripteur absent ou non conforme") from error
    where = f"jeu {descriptor.dataset_id} {descriptor.version}"
    if descriptor.data_origin is not DataOrigin.SIMULATED:
        raise DatasetBarsError(f"{where} : provenance {descriptor.data_origin}, SIMULATED exigée")
    if descriptor.timeframe != timeframe:
        raise DatasetBarsError(f"{where} : unité {descriptor.timeframe}, {timeframe} attendue")
    data = directory / DATA
    present = {p.relative_to(data).as_posix() for p in data.rglob("*") if p.is_file()} if data.exists() else set()
    if present != {item.path for item in descriptor.files}:
        raise DatasetBarsError(f"{where} : fichiers différents de ceux du descripteur")
    if any(_sha256(data / item.path) != item.sha256 for item in descriptor.files):
        raise DatasetBarsError(f"{where} : fichier altéré")
    return descriptor


class DatasetBars:
    def __init__(
        self,
        directories: Mapping[Timeframe, Path],
        clock: Clock,
        *,
        content: Mapping[Timeframe, str] | None = None,
    ) -> None:
        """``content`` : empreinte attendue du contenu de chaque jeu, quand une configuration la nomme."""
        if not directories:
            raise DatasetBarsError("aucun jeu de barres")
        found = {timeframe: _checked(directory, timeframe) for timeframe, directory in directories.items()}
        if content is not None and dict(content) != {unit: item.content_sha256 for unit, item in found.items()}:
            raise DatasetBarsError("empreinte d'un jeu différente de celle de la configuration")
        self._periods = {unit: (item.period_start, item.period_end) for unit, item in found.items()}
        self._stores = {timeframe: MarketStore(path / DATA, clock) for timeframe, path in directories.items()}
        self._series: dict[tuple[str, Timeframe], tuple[list[datetime], tuple[Bar, ...]]] = {}

    @property
    def data_origin(self) -> DataOrigin:
        return DataOrigin.SIMULATED  # seule provenance admise, vérifiée à l'ouverture de chaque jeu

    def period(self, timeframe: Timeframe) -> tuple[datetime, datetime]:
        """Début et fin exclue du jeu de cette unité."""
        if timeframe not in self._periods:
            raise DatasetBarsError(f"aucun jeu pour l'unité {timeframe}")
        return self._periods[timeframe]

    def closed_bars(self, symbol: str, timeframe: Timeframe, *, until: datetime, count: int) -> tuple[Bar, ...]:
        if until.utcoffset() != timedelta(0):
            raise DatasetBarsError("instant de lecture en UTC")
        known, bars = self._load(symbol, timeframe)
        end = bisect_right(known, until)
        return bars[max(0, end - count) : end]

    def _load(self, symbol: str, timeframe: Timeframe) -> tuple[list[datetime], tuple[Bar, ...]]:
        """Série entière, dans l'ordre des ouvertures, et l'instant où chaque barre est connue."""
        store = self._stores.get(timeframe)
        if store is None:
            raise DatasetBarsError(f"aucun jeu pour l'unité {timeframe}")
        if (symbol, timeframe) not in self._series:
            table = store.as_of("bars", _END, origins=(DataOrigin.SIMULATED,), symbol=symbol)
            known = table.column("available_at").to_pylist()
            if known != sorted(known):
                raise DatasetBarsError(f"série {symbol} {timeframe} : disponibilités dans le désordre")
            rows = table.select(list(Bar.model_fields)).to_pylist()
            self._series[symbol, timeframe] = known, tuple(Bar.model_validate(row) for row in rows)
        return self._series[symbol, timeframe]


__all__ = ["DatasetBars", "DatasetBarsError"]
