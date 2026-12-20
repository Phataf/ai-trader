"""Données de marché en Parquet, lues par DuckDB (jalon 1.2 ; ADR 0004, REFERENCE §6.3).

Partage des sources de vérité, sans doublon :

- **Parquet** (ce module) : séries volumineuses, en ajout seul — ticks, barres, échantillons de spread ;
- **PostgreSQL** : métadonnées à faible volume et versionnées — spécifications des symboles, calendrier économique,
  horloge du serveur (``traderia.storage.db.records``, lecture « à une date » par ``ContractStore``).

Organisation : ``<racine>/<nature>/origin=<provenance>/account=<compte>/symbol=<symbole>/[tf=<unité>/]date=<jour>/``,
un fichier par écriture (``part-…``), fusionné par jour clos (``compact-…``). Chaque ligne porte ``data_origin`` ; les
données fictives sont ``SIMULATED`` et rangées à part (``origin=SIMULATED``) ; aucune requête ne mélange des
provenances sans les nommer.

Quatre instants distincts (biais d'anticipation ; décision du propriétaire du 2026-12-07) :

- l'heure de l'**événement** (``time_utc``, ``open_time_utc``, ``sampled_at`` ; l'heure brute du serveur à côté) ;
- ``available_at``, la disponibilité **théorique** : l'heure du tick, la **clôture** de la barre ;
- ``received_at``, la **première réception** par le système (fin de la lecture attestée) ;
- ``usable_at`` = max(``available_at``, ``ingested_at``), la disponibilité **effective** pour le trader : le premier
  instant où la ligne était lisible dans le magasin (``ingested_at`` : écriture de la première version).

``acquisition`` dit comment la ligne est arrivée : ``LIVE`` (relève courante) ou ``BACKFILL`` (historique téléchargé
après coup, rattrapage). ``as_of`` rend ce qui était disponible à l'instant demandé, au sens du marché (``event`` :
reconstitution d'un backtest) ou de ce que le système détenait réellement (``ingested`` : ``usable_at``) ; un
historique téléchargé après coup n'apparaît donc jamais, en base ``ingested``, comme une observation antérieure. Une
ligne reçue avant sa disponibilité théorique (barre non close) est refusée.

Intégrité (jalon 1.5) : écritures idempotentes et première version conservée. Une ligne de même clé et de mêmes
valeurs n'est pas réécrite ; une ligne de même clé et de valeurs différentes n'écrase jamais l'existante : elle est
rendue comme ``MarketConflict`` et journalisée (clé et empreintes, jamais les valeurs). Les ticks se distinguent par
leur rang dans la milliseconde (``seq_in_msc``) : plusieurs ticks distincts de même horodatage restent distincts.
Une ligne XM (``XM_DEMO``) n'est écrite qu'avec un reçu de provenance vérifié (``ReceiptVerifier``).

Cloisonnement des racines (exigence du propriétaire relayée par la coordination, 2026-12-07) : les contraintes de
PostgreSQL ne protègent pas les fichiers. Une racine écrivable porte un marqueur ``ENVIRONMENT.json`` (type
``OPERATIONAL`` ou ``SIMULATION``), créé une seule fois par ``initialize_root`` et jamais réécrit. Un magasin ouvert
avec un type exige un marqueur intact et du même type ; une racine ``OPERATIONAL`` n'accepte que ``XM_DEMO`` (le réel
reste verrouillé), une racine ``SIMULATION`` que ``SIMULATED`` ; ``EXTERNAL_HISTORICAL`` n'entre dans aucune (il reste
au laboratoire). Sans type, le magasin est en LECTURE SEULE (jeux de données du laboratoire). L'empreinte du marqueur
protège contre l'accident (fichier tronqué, édité à la main), pas contre un adversaire qui réécrirait le fichier et son
empreinte. Chaque écriture et chaque fusion passent d'abord la garde d'espace disque (``traderia.storage.disk``).

Les montants et prix sont des décimaux exacts (``decimal128(38, 10)``) ; une valeur plus fine est refusée, jamais
arrondie.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Final, Literal, Protocol

import duckdb
import pyarrow as pa
import pyarrow.dataset as ds
import pyarrow.parquet as pq

from traderia.core.contracts import DataOrigin
from traderia.core.contracts.enums import XM_ORIGINS
from traderia.core.contracts.market import Bar, SpreadSample, Tick
from traderia.core.ports import Clock
from traderia.core.provenance import EnvironmentKind, ProvenanceReceipt, ReceiptedRow, ReceiptError
from traderia.core.signing import canonical_json, sha256_hex
from traderia.observability.logging import get_logger

from .disk import DiskGuard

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
Acquisition = Literal["LIVE", "BACKFILL"]
META_COLUMNS: Final = frozenset({"data_origin", "available_at", "ingested_at", "received_at", "acquisition"})
"""Colonnes de métadonnées : hors de l'empreinte des valeurs d'une ligne."""

_log = get_logger(__name__)


class MarketStoreError(RuntimeError):
    pass


class MarketStoreEnvironmentError(MarketStoreError):
    """Racine sans marqueur, marqueur altéré ou d'un autre type, provenance interdite pour ce type, ou écriture sur
    un magasin en lecture seule."""


MARKER: Final = "ENVIRONMENT.json"
MARKER_SCHEMA: Final = 1
ALLOWED_ORIGINS: Final[Mapping[EnvironmentKind, frozenset[DataOrigin]]] = {
    EnvironmentKind.OPERATIONAL: frozenset({DataOrigin.XM_DEMO}),  # XM_REAL : mode réel verrouillé
    EnvironmentKind.SIMULATION: frozenset({DataOrigin.SIMULATED}),
}


def _marker_body(kind: EnvironmentKind, created_at: datetime) -> dict[str, object]:
    return {"schema": MARKER_SCHEMA, "kind": kind.value, "created_at": created_at.astimezone(UTC).isoformat()}


def read_root_kind(root: Path) -> EnvironmentKind | None:
    """Type inscrit dans le marqueur de ``root`` ; ``None`` sans marqueur ; ``MarketStoreEnvironmentError`` si le
    marqueur est illisible ou ne correspond pas à son empreinte (accident, pas adversaire)."""
    path = root / MARKER
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        body = {"schema": data["schema"], "kind": data["kind"], "created_at": data["created_at"]}
        digest = data["sha256"]
        kind = EnvironmentKind(body["kind"])
    except (ValueError, KeyError, TypeError) as exc:
        raise MarketStoreEnvironmentError(f"{path} : marqueur illisible") from exc
    if body["schema"] != MARKER_SCHEMA or sha256_hex(canonical_json(body)) != digest:
        raise MarketStoreEnvironmentError(f"{path} : marqueur altéré (empreinte)")
    return kind


def initialize_root(root: Path, kind: EnvironmentKind, clock: Clock) -> EnvironmentKind:
    """Seule création d'un marqueur, explicite. Même type déjà inscrit : sans effet. Autre type, ou racine qui
    contient déjà des fichiers sans marqueur : refus. Le marqueur n'est jamais réécrit (création exclusive)."""
    existing = read_root_kind(root)
    if existing is not None:
        if existing is not kind:
            raise MarketStoreEnvironmentError(f"{root} : racine {existing.value}, jamais {kind.value}")
        return existing
    if root.exists() and any(root.iterdir()):
        raise MarketStoreEnvironmentError(f"{root} : données présentes sans marqueur ; aucun type n'est déduit")
    root.mkdir(parents=True, exist_ok=True)
    body = _marker_body(kind, clock.now())
    payload = json.dumps({**body, "sha256": sha256_hex(canonical_json(body))}, indent=2, sort_keys=True)
    with (root / MARKER).open("x", encoding="utf-8", newline="\n") as handle:  # exclusive : jamais d'écrasement
        handle.write(payload + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    _log.info("market_root_initialized", root=str(root), kind=kind.value)
    return kind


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
        # jalon 1.5 : nulles dans les fichiers antérieurs et les instantanés du laboratoire (lus quand même)
        pa.field("received_at", TS),
        pa.field("acquisition", pa.string()),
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
                pa.field("seq_in_msc", pa.int64()),  # rang du tick dans sa milliseconde, dans la lecture
                *_meta_fields(),
            ]
        ),
        "time_utc",
        ("account_ref", "symbol", "time_msc", "seq_in_msc"),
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


def path_segment(value: str) -> str:
    if not value or any(ch not in _SAFE for ch in value) or value in {".", ".."}:
        raise MarketStoreError(f"segment de chemin refusé : {value!r}")
    return value


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


class ReceiptVerifier(Protocol):
    """``ReceiptAuthority.verify`` du processus du connecteur : lève ``ReceiptError`` si le reçu ne prouve pas ces
    lignes-là, maintenant."""

    def verify(self, receipt: ProvenanceReceipt, rows: Sequence[ReceiptedRow]) -> None: ...


@dataclass(frozen=True, slots=True)
class MarketBatch:
    """Lignes d'UNE lecture, dans l'ordre de la source, avec son reçu (obligatoire pour une ligne XM). Pour les ticks,
    la lecture couvre des millisecondes entières à partir de son début : le rang dans la milliseconde en dépend."""

    rows: Sequence[Any]
    receipt: ProvenanceReceipt | None = None
    received_at: datetime | None = None  # par défaut : fin de la lecture attestée, sinon l'horloge du magasin


@dataclass(frozen=True, slots=True)
class MarketConflict:
    """Même clé qu'une ligne déjà écrite (ou plus tôt dans la même écriture), valeurs différentes : rien n'est
    écrasé, la ligne proposée n'est pas écrite."""

    kind: str
    origin: DataOrigin
    key: tuple[tuple[str, str], ...]  # (colonne, valeur) de la clé ; jamais les valeurs de la ligne
    existing_sha256: str
    proposed_sha256: str
    within_batch: bool


@dataclass(frozen=True, slots=True)
class WriteResult:
    files: tuple[Path, ...]
    written: int
    duplicates: int  # même clé et mêmes valeurs : sans effet
    conflicts: tuple[MarketConflict, ...]


@dataclass(frozen=True, slots=True)
class Compaction:
    directory: Path
    files_merged: int
    rows_in: int
    rows_out: int


def _value_digest(row: Mapping[str, Any]) -> str:
    return sha256_hex(canonical_json({k: v for k, v in row.items() if k not in META_COLUMNS}))


def _key_text(spec: KindSpec, row: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    return tuple((name, str(row[name])) for name in spec.key)


class MarketStore:
    def __init__(
        self,
        root: Path,
        clock: Clock,
        *,
        kind: EnvironmentKind | None = None,
        receipts: ReceiptVerifier | None = None,
        disk: DiskGuard | None = None,
    ) -> None:
        """``kind`` donné : racine marquée de ce type, écrivable. ``kind`` absent : lecture seule."""
        self.root, self._clock, self._receipts, self._disk = root, clock, receipts, disk
        self.kind = kind
        if kind is not None:
            found = read_root_kind(root)
            if found is None:
                raise MarketStoreEnvironmentError(f"{root} : racine sans marqueur (initialize_root explicite)")
            if found is not kind:
                raise MarketStoreEnvironmentError(f"{root} : racine {found.value}, magasin déclaré {kind.value}")

    def _writable(self) -> EnvironmentKind:
        if self.kind is None:
            raise MarketStoreEnvironmentError("magasin sans type d'environnement : lecture seule")
        if read_root_kind(self.root) is not self.kind:  # marqueur retiré ou altéré depuis l'ouverture
            raise MarketStoreEnvironmentError(f"{self.root} : marqueur absent ou modifié depuis l'ouverture")
        return self.kind

    def _check_disk(self, needed_bytes: int) -> None:
        if self._disk is not None:
            self._disk.check(needed_bytes)

    # --- écriture -------------------------------------------------------------------------------------------------

    def write(
        self,
        kind: Kind,
        records: Iterable[Any],
        *,
        receipt: ProvenanceReceipt | None = None,
        received_at: datetime | None = None,
        acquisition: Acquisition = "BACKFILL",
    ) -> WriteResult:
        """Écrit les lignes d'une lecture (voir ``write_batches``)."""
        return self.write_batches(kind, [MarketBatch(tuple(records), receipt, received_at)], acquisition=acquisition)

    def write_batches(
        self, kind: Kind, batches: Sequence[MarketBatch], *, acquisition: Acquisition = "BACKFILL"
    ) -> WriteResult:
        """Écrit un fichier par partition touchée (atomique : fichier temporaire puis renommage).

        Chaque lot est vérifié en entier avant toute écriture : contrat, provenance (jamais de compte réel), reçu de
        provenance pour une ligne XM, réception postérieure à la disponibilité théorique. Puis, ligne à ligne : même
        clé et mêmes valeurs qu'une ligne existante = doublon sans effet ; valeurs différentes = conflit rendu et
        journalisé, rien d'écrasé ; les lignes valides restent écrites. ``acquisition`` vaut ``BACKFILL`` sauf
        déclaration contraire de la relève courante."""
        environment = self._writable()
        spec = SPECS[kind]
        ingested = self._clock.now()
        candidates: list[tuple[Path, DataOrigin, dict[str, Any]]] = []
        for batch in batches:
            candidates.extend(
                self._prepare(kind, spec, batch, ingested=ingested, acquisition=acquisition, environment=environment)
            )
        if not candidates:
            return WriteResult((), 0, 0, ())
        normalized = pa.Table.from_pylist([row for _, _, row in candidates], schema=spec.schema).to_pylist()
        accepted: dict[Path, list[dict[str, Any]]] = {}
        seen: dict[tuple[str, tuple[tuple[str, str], ...]], str] = {}
        existing = self._existing_digests(spec, candidates, normalized)
        conflicts: list[MarketConflict] = []
        duplicates = 0
        for (directory, origin, _), row in zip(candidates, normalized, strict=True):
            key = _key_text(spec, row)
            digest = _value_digest(row)
            for known, within in ((existing.get((origin.value, key)), False), (seen.get((origin.value, key)), True)):
                if known is None:
                    continue
                if known == digest:
                    duplicates += 1
                else:
                    conflicts.append(MarketConflict(kind, origin, key, known, digest, within))
                break
            else:
                seen[(origin.value, key)] = digest
                accepted.setdefault(directory, []).append(row)
        for conflict in conflicts:
            _log.warning(
                "market_conflict",
                kind=conflict.kind,
                data_origin=conflict.origin.value,
                key=dict(conflict.key),
                existing_sha256=conflict.existing_sha256,
                proposed_sha256=conflict.proposed_sha256,
                within_batch=conflict.within_batch,
            )
        tables = {directory: pa.Table.from_pylist(rows, schema=spec.schema) for directory, rows in accepted.items()}
        if tables:
            # estimation du lot : taille en mémoire Arrow, majorant du fichier Parquet compressé qui en sera tiré
            self._check_disk(sum(table.nbytes for table in tables.values()))
        written = []
        for directory, table in sorted(tables.items()):
            stamp = ingested.astimezone(UTC).strftime("%Y%m%dT%H%M%S")
            written.append(self._atomic_write(table, directory / f"part-{stamp}-{uuid.uuid4().hex[:12]}.parquet"))
        count = sum(len(rows) for rows in accepted.values())
        return WriteResult(tuple(written), count, duplicates, tuple(conflicts))

    def _admit(self, kind: str, spec: KindSpec, batch: MarketBatch, environment: EnvironmentKind) -> list[Any]:
        """Contrat, provenance permise dans cette racine, reçu vérifié pour une ligne XM : tout le lot, avant tout."""
        rows = list(batch.rows)
        for record in rows:
            if not isinstance(record, spec.model):
                raise MarketStoreError(f"{kind} : contrat attendu {spec.model.__name__}")
            origin = DataOrigin(record.data_origin)
            if origin is DataOrigin.XM_REAL:
                raise MarketStoreError("aucune donnée de compte réel (mode réel verrouillé)")
            if origin not in ALLOWED_ORIGINS[environment]:
                raise MarketStoreEnvironmentError(
                    f"provenance {origin.value} refusée dans une racine {environment.value}"
                )
        if rows and (batch.receipt is not None or any(DataOrigin(r.data_origin) in XM_ORIGINS for r in rows)):
            if batch.receipt is None:
                raise ReceiptError("ligne XM sans reçu de provenance : refusée")
            if self._receipts is None:
                raise ReceiptError("magasin sans vérificateur de reçus : aucune ligne XM n'y est écrite")
            self._receipts.verify(batch.receipt, rows)
        return rows

    def _prepare(
        self,
        kind: str,
        spec: KindSpec,
        batch: MarketBatch,
        *,
        ingested: datetime,
        acquisition: Acquisition,
        environment: EnvironmentKind,
    ) -> list[tuple[Path, DataOrigin, dict[str, Any]]]:
        rows = self._admit(kind, spec, batch, environment)
        if not rows:
            return []
        received = batch.received_at or (batch.receipt.read_finished_at if batch.receipt else ingested)
        if received.tzinfo is None or received.utcoffset() is None:
            raise MarketStoreError("heure de réception sans fuseau")
        if received > ingested:
            raise MarketStoreError("heure de réception postérieure à l'écriture")
        ranks: dict[tuple[str, str, int], int] = {}
        prepared = []
        for record in rows:
            origin = DataOrigin(record.data_origin)
            available = spec.available(record)
            if available > received:
                raise MarketStoreError(f"{kind} : ligne reçue avant d'être disponible (barre non close ?)")
            event_day = getattr(record, spec.event).astimezone(UTC).date()
            directory = self._directory(kind, origin.value, spec.partition(record), event_day)
            row = spec.row(record)
            if kind == "ticks":
                slot = (record.account_ref, record.symbol, record.time_msc)
                row["seq_in_msc"] = ranks[slot] = ranks.get(slot, -1) + 1
            row.update(
                data_origin=origin.value,
                available_at=available,
                ingested_at=ingested,
                received_at=received,
                acquisition=acquisition,
            )
            prepared.append((directory, origin, row))
        return prepared

    def _existing_digests(
        self,
        spec: KindSpec,
        candidates: Sequence[tuple[Path, DataOrigin, dict[str, Any]]],
        normalized: Sequence[Mapping[str, Any]],
    ) -> dict[tuple[str, tuple[tuple[str, str], ...]], str]:
        """Empreinte de la PREMIÈRE version écrite de chaque clé déjà présente, lue dans les seules partitions et la
        seule plage d'événements touchées."""
        spans: dict[Path, tuple[Any, Any]] = {}
        for (directory, _, _), row in zip(candidates, normalized, strict=True):
            event = row[spec.event]
            low, high = spans.get(directory, (event, event))
            spans[directory] = (min(low, event), max(high, event))
        found: dict[tuple[str, tuple[tuple[str, str], ...]], tuple[datetime, str]] = {}
        for directory, (low, high) in spans.items():
            files = sorted(str(p) for p in directory.glob("*.parquet") if not p.name.startswith("."))
            if not files:
                continue
            dataset = ds.dataset(files, schema=spec.schema, format="parquet")
            event = ds.field(spec.event)
            for row in dataset.to_table(filter=(event >= low) & (event <= high)).to_pylist():
                key = (row["data_origin"], _key_text(spec, row))
                first = found.get(key)
                if first is None or row["ingested_at"] < first[0]:
                    found[key] = (row["ingested_at"], _value_digest(row))
        return {key: digest for key, (_, digest) in found.items()}

    def _directory(self, kind: str, origin: str, partition: tuple[str, ...], day: date) -> Path:
        account, symbol, *rest = partition
        parts = [
            kind,
            f"origin={path_segment(origin)}",
            f"account={path_segment(account)}",
            f"symbol={path_segment(symbol)}",
        ]
        for item in rest:  # sous-partitions nommées, par exemple tf=M5
            name, _, value = item.partition("=")
            parts.append(f"{path_segment(name)}={path_segment(value)}")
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
        self._writable()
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
            # la fusion écrit avant de retirer : son pic est la taille de sortie, majorée par celle des sources
            self._check_disk(sum(p.stat().st_size for p in sources))
            merged = ds.dataset([str(p) for p in sources], schema=spec.schema, format="parquet").to_table()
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
        fichiers ne sont jamais modifiés par DuckDB. La session est en UTC, quel que soit le fuseau de la machine."""
        connection = _utc_connection()
        for kind, spec in SPECS.items():
            files = sorted(str(p) for p in (self.root / kind).rglob("*.parquet") if not p.name.startswith("."))
            if not files:
                columns = ", ".join(f"CAST(NULL AS {_duck_type(field.type)}) AS {field.name}" for field in spec.schema)
                connection.execute(
                    f"CREATE VIEW {kind} AS SELECT {columns}, CAST(NULL AS TIMESTAMPTZ) AS usable_at WHERE false"
                )
                continue
            listing = "[" + ", ".join(_sql_literal(f) for f in files) + "]"
            key = ", ".join(spec.key)
            connection.execute(f"CREATE VIEW raw_{kind} AS SELECT * FROM read_parquet({listing}, union_by_name = true)")  # noqa: S608 - chemins échappés
            present = {row[0] for row in connection.execute(f"DESCRIBE raw_{kind}").fetchall()}
            columns = ", ".join(  # colonnes absentes des fichiers antérieurs : NULL
                f.name if f.name in present else f"CAST(NULL AS {_duck_type(f.type)}) AS {f.name}" for f in spec.schema
            )
            connection.execute(
                f"CREATE VIEW {kind} AS SELECT {columns}, greatest(available_at, ingested_at) AS usable_at "  # noqa: S608 - noms des SPECS
                f"FROM raw_{kind} QUALIFY row_number() OVER (PARTITION BY data_origin, {key} ORDER BY ingested_at) = 1"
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
            if basis == "ingested":  # disponibilité effective : ce que le système détenait réellement à cet instant
                where += " AND usable_at <= ?"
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


def _utc_connection() -> duckdb.DuckDBPyConnection:
    """Seule ouverture d'une connexion DuckDB par le magasin. Sa session est en UTC : sinon, les ``TIMESTAMPTZ``
    reviennent dans le fuseau de la machine, et le contrat ``Bar`` refuse tout décalage non nul."""
    connection = duckdb.connect(":memory:")
    connection.execute("SET TimeZone = 'UTC'")
    return connection


def _deduplicate(table: pa.Table, spec: KindSpec) -> pa.Table:
    with _utc_connection() as connection:
        connection.register("merged", table)
        key = ", ".join(spec.key)
        unique = connection.sql(
            "SELECT * FROM merged "  # noqa: S608 - noms des SPECS
            f"QUALIFY row_number() OVER (PARTITION BY data_origin, {key} ORDER BY ingested_at) = 1 "
            f"ORDER BY {spec.event}, {key}"
        ).to_arrow_table()
    return unique.cast(spec.schema)


_segment = path_segment  # nom historique (tests)
