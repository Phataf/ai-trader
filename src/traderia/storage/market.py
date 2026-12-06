"""Données de marché en Parquet, lues par DuckDB (jalon 1.2 ; ADR 0004, REFERENCE §6.3).

Partage des sources de vérité, sans doublon :

- **Parquet** (ce module) : séries volumineuses, en ajout seul — ticks, barres, échantillons de spread ;
- **PostgreSQL** : métadonnées à faible volume et versionnées — spécifications des symboles, calendrier économique,
  horloge du serveur (``traderia.storage.db.records``, lecture « à une date » par ``ContractStore``).

Organisation : ``<racine>/<nature>/origin=<provenance>/account=<compte>/symbol=<symbole>/[tf=<unité>/]date=<jour>/``,
un fichier par écriture (``part-…``), fusionné par jour clos (``compact-…``). Chaque ligne porte ``data_origin`` ; les
données fictives sont ``SIMULATED`` et rangées à part (``origin=SIMULATED``) ; aucune requête ne mélange des
provenances sans les nommer.

Biais d'anticipation : chaque ligne porte son heure d'événement, ``available_at`` (le premier instant où la donnée
pouvait être connue : l'heure du tick, la **clôture** de la barre, l'heure de l'échantillon) et ``ingested_at`` (heure
d'écriture). ``as_of`` ne rend que ce qui était disponible à l'instant demandé, au sens du marché (``event``) ou de
la collecte (``ingested``).

Les montants et prix sont des décimaux exacts (``decimal128(38, 10)``) ; une valeur plus fine est refusée, jamais
arrondie.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Final, Literal

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from traderia.core.contracts import DataOrigin
from traderia.core.contracts.market import Bar, SpreadSample, Tick
from traderia.core.ports import Clock

DECIMAL: Final = pa.decimal128(38, 10)
TS: Final = pa.timestamp("us", tz="UTC")
TIMEFRAMES: Final[Mapping[str, timedelta]] = {
    "M1": timedelta(minutes=1),
    "M5": timedelta(minutes=5),
    "M15": timedelta(minutes=15),
    "H1": timedelta(hours=1),
    "D1": timedelta(days=1),
}
Kind = Literal["ticks", "bars", "spreads"]
Basis = Literal["event", "ingested"]


class MarketStoreError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class KindSpec:
    model: type[Any]
    schema: pa.Schema
    event: str  # colonne de l'heure d'événement
    key: tuple[str, ...]  # identité d'une ligne (doublons de collecte)
    row: Callable[[Any], dict[str, Any]]
    available: Callable[[Any], datetime]
    partition: Callable[[Any], tuple[str, ...]]


def _meta_fields() -> list[pa.Field]:
    return [
        pa.field("data_origin", pa.string(), nullable=False),
        pa.field("available_at", TS, nullable=False),
        pa.field("ingested_at", TS, nullable=False),
    ]


SPECS: Final[Mapping[str, KindSpec]] = {
    "ticks": KindSpec(
        Tick,
        pa.schema(
            [
                pa.field("account_ref", pa.string(), nullable=False),
                pa.field("symbol", pa.string(), nullable=False),
                pa.field("time_msc", pa.int64(), nullable=False),
                pa.field("time_utc", TS, nullable=False),
                pa.field("bid", DECIMAL, nullable=False),
                pa.field("ask", DECIMAL, nullable=False),
                pa.field("last", DECIMAL),
                pa.field("volume", DECIMAL),
                pa.field("flags", pa.int64(), nullable=False),
                *_meta_fields(),
            ]
        ),
        "time_utc",
        ("account_ref", "symbol", "time_msc", "bid", "ask", "last", "volume", "flags"),
        lambda t: {
            "account_ref": t.account_ref,
            "symbol": t.symbol,
            "time_msc": t.time_msc,
            "time_utc": t.time_utc,
            "bid": t.bid,
            "ask": t.ask,
            "last": t.last,
            "volume": t.volume,
            "flags": t.flags,
        },
        lambda t: t.time_utc,
        lambda t: (t.account_ref, t.symbol),
    ),
    "bars": KindSpec(
        Bar,
        pa.schema(
            [
                pa.field("account_ref", pa.string(), nullable=False),
                pa.field("symbol", pa.string(), nullable=False),
                pa.field("timeframe", pa.string(), nullable=False),
                pa.field("open_time_utc", TS, nullable=False),
                pa.field("open", DECIMAL, nullable=False),
                pa.field("high", DECIMAL, nullable=False),
                pa.field("low", DECIMAL, nullable=False),
                pa.field("close", DECIMAL, nullable=False),
                pa.field("tick_volume", pa.int64(), nullable=False),
                pa.field("spread_points", pa.int64(), nullable=False),
                pa.field("real_volume", pa.int64(), nullable=False),
                *_meta_fields(),
            ]
        ),
        "open_time_utc",
        ("account_ref", "symbol", "timeframe", "open_time_utc"),
        lambda b: {
            "account_ref": b.account_ref,
            "symbol": b.symbol,
            "timeframe": b.timeframe,
            "open_time_utc": b.open_time_utc,
            "open": b.open,
            "high": b.high,
            "low": b.low,
            "close": b.close,
            "tick_volume": b.tick_volume,
            "spread_points": b.spread_points,
            "real_volume": b.real_volume,
        },
        lambda b: b.open_time_utc + TIMEFRAMES[b.timeframe],  # une barre n'est connue qu'à sa clôture
        lambda b: (b.account_ref, b.symbol, f"tf={b.timeframe}"),
    ),
    "spreads": KindSpec(
        SpreadSample,
        pa.schema(
            [
                pa.field("account_ref", pa.string(), nullable=False),
                pa.field("symbol", pa.string(), nullable=False),
                pa.field("sampled_at", TS, nullable=False),
                pa.field("bid", DECIMAL, nullable=False),
                pa.field("ask", DECIMAL, nullable=False),
                pa.field("spread_points", pa.int64(), nullable=False),
                *_meta_fields(),
            ]
        ),
        "sampled_at",
        ("account_ref", "symbol", "sampled_at", "bid", "ask"),
        lambda s: {
            "account_ref": s.account_ref,
            "symbol": s.symbol,
            "sampled_at": s.sampled_at,
            "bid": s.bid,
            "ask": s.ask,
            "spread_points": s.spread_points,
        },
        lambda s: s.sampled_at,
        lambda s: (s.account_ref, s.symbol),
    ),
}

_SAFE = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-#")


def _segment(value: str) -> str:
    if not value or any(ch not in _SAFE for ch in value) or value in {".", ".."}:
        raise MarketStoreError(f"segment de chemin refusé : {value!r}")
    return value


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


@dataclass(frozen=True, slots=True)
class Compaction:
    directory: Path
    files_merged: int
    rows_in: int
    rows_out: int


class MarketStore:
    def __init__(self, root: Path, clock: Clock) -> None:
        self.root, self._clock = root, clock

    # --- écriture -------------------------------------------------------------------------------------------------

    def write(self, kind: Kind, records: Iterable[Any]) -> list[Path]:
        """Écrit un fichier par partition touchée (atomique : fichier temporaire puis renommage). Rend les fichiers."""
        spec = SPECS[kind]
        ingested = self._clock.now()
        groups: dict[Path, list[dict[str, Any]]] = {}
        for record in records:
            if not isinstance(record, spec.model):
                raise MarketStoreError(f"{kind} : contrat attendu {spec.model.__name__}")
            origin = DataOrigin(record.data_origin)
            if origin is DataOrigin.XM_REAL:
                raise MarketStoreError("aucune donnée de compte réel en jalon 1.2 (mode réel verrouillé)")
            event_day = getattr(record, spec.event).astimezone(UTC).date()
            directory = self._directory(kind, origin.value, spec.partition(record), event_day)
            row = spec.row(record)
            row.update(data_origin=origin.value, available_at=spec.available(record), ingested_at=ingested)
            groups.setdefault(directory, []).append(row)
        written = []
        for directory, rows in sorted(groups.items()):
            table = pa.Table.from_pylist(rows, schema=spec.schema)
            stamp = ingested.astimezone(UTC).strftime("%Y%m%dT%H%M%S")
            written.append(self._atomic_write(table, directory / f"part-{stamp}-{uuid.uuid4().hex[:12]}.parquet"))
        return written

    def _directory(self, kind: str, origin: str, partition: tuple[str, ...], day: date) -> Path:
        account, symbol, *rest = partition
        parts = [kind, f"origin={_segment(origin)}", f"account={_segment(account)}", f"symbol={_segment(symbol)}"]
        for item in rest:  # sous-partitions nommées, par exemple tf=M5
            name, _, value = item.partition("=")
            parts.append(f"{_segment(name)}={_segment(value)}")
        return self.root.joinpath(*parts, f"date={day.isoformat()}")

    @staticmethod
    def _atomic_write(table: pa.Table, target: Path, metadata: Mapping[bytes, bytes] | None = None) -> Path:
        target.parent.mkdir(parents=True, exist_ok=True)
        if metadata:
            table = table.replace_schema_metadata({**(table.schema.metadata or {}), **metadata})
        temporary = target.with_name("." + target.name + ".tmp")
        pq.write_table(table, temporary, compression="zstd")
        os.replace(temporary, target)
        return target

    # --- fusion -----------------------------------------------------------------------------------------------------

    def compact(self, kind: Kind, *, before: date | None = None) -> list[Compaction]:
        """Fusionne les fichiers de chaque jour **clos** (antérieur à ``before``, par défaut le jour de l'horloge) en
        un fichier trié, dédoublonné, puis retire les fichiers fusionnés. Un arrêt brutal entre l'écriture du fichier
        fusionné et le retrait laisse des doublons que les lectures écartent et que la fusion suivante nettoie."""
        limit = before or self._clock.now().astimezone(UTC).date()
        spec = SPECS[kind]
        results = []
        for directory in sorted({p.parent for p in (self.root / kind).rglob("*.parquet")}):
            day = date.fromisoformat(directory.name.removeprefix("date="))
            if day >= limit:
                continue
            sources = sorted(p for p in directory.glob("*.parquet") if not p.name.startswith("."))
            if len(sources) == 1 and sources[0].name.startswith("compact-"):
                continue
            tables = [pq.read_table(p, schema=spec.schema) for p in sources]
            merged = pa.concat_tables(tables)
            unique = _deduplicate(merged, spec)
            target = directory / f"compact-{uuid.uuid4().hex[:12]}.parquet"
            self._atomic_write(unique, target, {b"traderia.sources": ",".join(p.name for p in sources).encode()})
            if pq.read_metadata(target).num_rows != unique.num_rows:
                raise MarketStoreError(f"{directory} : fichier fusionné incomplet")
            for source in sources:
                source.unlink()  # fichiers propres au magasin, déjà intégrés au fichier fusionné
            results.append(Compaction(directory, len(sources), merged.num_rows, unique.num_rows))
        return results

    # --- lecture ----------------------------------------------------------------------------------------------------

    def connect(self) -> duckdb.DuckDBPyConnection:
        """Connexion DuckDB en mémoire avec une vue dédoublonnée par nature (``ticks``, ``bars``, ``spreads``). Les
        fichiers ne sont jamais modifiés par DuckDB."""
        connection = duckdb.connect(":memory:")
        for kind, spec in SPECS.items():
            files = sorted(str(p) for p in (self.root / kind).rglob("*.parquet") if not p.name.startswith("."))
            if not files:
                columns = ", ".join(f"CAST(NULL AS {_duck_type(field.type)}) AS {field.name}" for field in spec.schema)
                connection.execute(f"CREATE VIEW {kind} AS SELECT {columns} WHERE false")
                continue
            listing = "[" + ", ".join(_sql_literal(f) for f in files) + "]"
            key = ", ".join(spec.key)
            connection.execute(
                f"CREATE VIEW {kind} AS SELECT * FROM read_parquet({listing}, union_by_name = false) "  # noqa: S608 - noms des SPECS, chemins échappés
                f"QUALIFY row_number() OVER (PARTITION BY data_origin, {key} ORDER BY ingested_at) = 1"
            )
        return connection

    def as_of(
        self,
        kind: Kind,
        at: datetime,
        *,
        origins: Sequence[DataOrigin],
        symbol: str | None = None,
        basis: Basis = "event",
    ) -> pa.Table:
        """Ce qui était connu à l'instant ``at`` pour les provenances **nommées** (jamais de mélange implicite)."""
        if not origins:
            raise MarketStoreError("provenances à nommer explicitement")
        spec = SPECS[kind]
        with self.connect() as connection:
            params: list[Any] = [at, [o.value for o in origins]]
            where = "available_at <= ? AND data_origin IN (SELECT unnest(?))"
            if basis == "ingested":  # en plus : ce que le système avait effectivement collecté à cet instant
                where += " AND ingested_at <= ?"
                params.append(at)
            if symbol is not None:
                where += " AND symbol = ?"
                params.append(symbol)
            return connection.sql(
                f"SELECT * FROM {kind} WHERE {where} ORDER BY {spec.event}, {', '.join(spec.key)}",  # noqa: S608 - noms des SPECS
                params=params,
            ).to_arrow_table()


def _duck_type(arrow_type: pa.DataType) -> str:
    if pa.types.is_decimal(arrow_type):
        return "DECIMAL(38, 10)"
    if pa.types.is_timestamp(arrow_type):
        return "TIMESTAMPTZ"
    if pa.types.is_int64(arrow_type):
        return "BIGINT"
    return "VARCHAR"


def _deduplicate(table: pa.Table, spec: KindSpec) -> pa.Table:
    with duckdb.connect(":memory:") as connection:
        connection.register("merged", table)
        key = ", ".join(spec.key)
        unique = connection.sql(
            "SELECT * FROM merged "  # noqa: S608 - noms des SPECS
            f"QUALIFY row_number() OVER (PARTITION BY data_origin, {key} ORDER BY ingested_at) = 1 "
            f"ORDER BY {spec.event}, {key}"
        ).to_arrow_table()
    return unique.cast(spec.schema)
