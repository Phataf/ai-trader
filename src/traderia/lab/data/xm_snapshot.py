"""Instantané du magasin de marché de la collecte dans le catalogue du laboratoire (point 12 du propriétaire).

Le laboratoire ne lit ni le connecteur, ni la collecte : il lit, en lecture seule, la racine du magasin de marché que
la collecte écrit (``traderia.storage.market``), par ``MarketStore.as_of``, et en fige une version dans le catalogue.

Règles, chacune bloquante avant toute écriture :

1. **provenance** : celle du type de la racine, jamais choisie par l'appelant. Une racine ``OPERATIONAL`` (qui
   n'admet que ``XM_DEMO`` : le réel est verrouillé) donne un jeu ``XM_DEMO`` ; une racine ``SIMULATION`` (FakeBroker,
   tests) donne un jeu ``SIMULATED``, décrit par son générateur. Une racine sans marqueur est refusée. Les reçus de
   provenance sont vérifiés à l'écriture par la collecte et ne sont pas conservés ligne à ligne : à la lecture, la
   garantie est le marqueur de la racine et la colonne ``data_origin`` (seule la provenance de la racine est lue) ;
2. **étiquettes** : compte et source de prix ``xm-demo…`` pour ``XM_DEMO``, ``sim-…`` pour ``SIMULATED`` ; un jeu
   ``SIMULATED`` dont un libellé nomme XM (identifiant, titre, notes, compte, source de prix, générateur) est refusé :
   un jeu synthétique n'est jamais présenté comme venant de XM (E5c) ;
3. **périmètre** : EURUSD d'abord (``FIRST_SYMBOLS``) ; l'or est exclu pour A, B et C ;
4. **période** : ``[début, fin)`` close à l'instant de l'instantané ; seules les barres entièrement dans la période,
   et connues du magasin à cet instant (base ``ingested``), sont figées. Des jours scellés d'un
   magasin qui a des barres sont refusés avant de l'ouvrir ; le catalogue les refuse dans tous les cas ;
5. **version** : une version enregistrée n'est jamais remplacée.

Un rapport ``FAIL`` n'empêche pas l'enregistrement ; il empêche l'usage du jeu dans une expérience. Rien ici n'ouvre une
collecte : aucune donnée réelle n'est importée sans l'autorisation de collecte, et ce module n'en crée aucune.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Final

from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.lab import (
    DataQualityReport,
    DatasetDescriptor,
    GeneratorSpec,
    dataset_content_digest,
    quality_verdict,
)
from traderia.core.contracts.market import Timeframe
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.core.provenance import EnvironmentKind
from traderia.lab.research_period import PERIOD_REFUSALS, reaches_sealed_days
from traderia.storage.market import TIMEFRAMES, MarketStore, read_root_kind

from .catalog import DatasetCatalog, LabDataError, snapshot_files, write_bar_snapshot
from .quality import DEFAULT_THRESHOLDS, QualityThresholds, check_bars

ADAPTER_NAME: Final = "market-store-snapshot"
ADAPTER_VERSION: Final = "1.0.0"

FIRST_SYMBOLS: Final = frozenset({"EURUSD"})
"""Périmètre initial (EURUSD d'abord). Hypothèse H-XM-SYMBOL-NAME : le nom exact du symbole chez XM (suffixe éventuel)
n'est pas encore relevé ; un nom différent est refusé, jamais deviné."""

ROOT_ORIGIN: Final = {
    EnvironmentKind.OPERATIONAL: DataOrigin.XM_DEMO,
    EnvironmentKind.SIMULATION: DataOrigin.SIMULATED,
}
LABEL_PREFIX: Final = {DataOrigin.XM_DEMO: "xm-demo-", DataOrigin.SIMULATED: "sim-"}
SOURCE_PREFIX: Final = {DataOrigin.XM_DEMO: "xm-demo", DataOrigin.SIMULATED: "sim-"}
TIME_BASIS: Final = {
    DataOrigin.XM_DEMO: "UTC, converti par la collecte (hypothèses H-CLK-01 à H-CLK-03)",
    DataOrigin.SIMULATED: "UTC (simulé)",
}
NOTES: Final = {
    DataOrigin.XM_DEMO: "Instantané du magasin de la collecte : mesure d'un compte de démo XM, jamais du réel.",
    DataOrigin.SIMULATED: "Instantané d'un magasin simulé : jamais une preuve ni une mesure XM.",
}
XM_MENTION: Final = re.compile(r"xm(?!l)", re.IGNORECASE)
"""Mention de XM dans un libellé (``xm``, ``XM_demo``, ``xm-feed``…), mais pas ``xml``."""


def _origin(store_root: Path) -> DataOrigin:
    kind = read_root_kind(store_root)
    if kind is None:
        raise LabDataError("racine du magasin sans marqueur d'environnement : instantané refusé")
    return ROOT_ORIGIN[kind]


def _holds_bars(store_root: Path) -> bool:
    """Vrai si le magasin a un fichier de barres ; seuls les noms sont vus, aucun prix n'est lu."""
    return any((store_root / "bars").rglob("*.parquet"))


def _check_labels(origin: DataOrigin, account_ref: str, price_source: str, generator: GeneratorSpec | None) -> None:
    label, source = LABEL_PREFIX[origin], SOURCE_PREFIX[origin]
    if not account_ref.startswith(label):
        raise LabDataError(f"jeu {origin.value} : compte rangé sous une étiquette {label}…")
    if not price_source.startswith(source):
        raise LabDataError(f"jeu {origin.value} : source de prix {source}…")
    if (origin is DataOrigin.SIMULATED) != (generator is not None):
        raise LabDataError("un générateur décrit un instantané simulé, et lui seul")


def _check_presentation(origin: DataOrigin, texts: dict[str, str]) -> None:
    if origin is not DataOrigin.SIMULATED:
        return
    named = sorted(name for name, text in texts.items() if XM_MENTION.search(text))
    if named:
        raise LabDataError(f"jeu SIMULATED présenté comme venant de XM ({', '.join(named)}) : refusé")


def _check_symbols(symbols: Sequence[str]) -> None:
    if not symbols or len(set(symbols)) != len(symbols):
        raise LabDataError("un symbole au moins, sans doublon")
    outside = sorted(set(symbols) - FIRST_SYMBOLS)
    if outside:
        raise LabDataError(f"symbole hors du périmètre initial : {', '.join(outside)}")


def _read_bars(
    store: MarketStore,
    origin: DataOrigin,
    *,
    at: datetime,
    account_ref: str,
    symbol: str,
    timeframe: Timeframe,
    period: tuple[datetime, datetime],
) -> list[Bar]:
    start, end = period
    step = TIMEFRAMES[timeframe]
    table = store.as_of("bars", at, origins=[origin], symbol=symbol, basis="ingested")
    bars = []
    for row in table.to_pylist():
        if row["data_origin"] != origin.value:
            raise LabDataError("provenance d'une ligne différente de celle de la racine")
        if row["account_ref"] != account_ref or row["timeframe"] != timeframe:
            continue
        if not (start <= row["open_time_utc"] and row["open_time_utc"] + step <= end):
            continue
        bars.append(
            Bar(
                account_ref=row["account_ref"],
                symbol=row["symbol"],
                timeframe=row["timeframe"],
                open_time_utc=row["open_time_utc"],
                open=row["open"],
                high=row["high"],
                low=row["low"],
                close=row["close"],
                tick_volume=row["tick_volume"],
                spread_points=row["spread_points"],
                real_volume=row["real_volume"],
                data_origin=origin,
            )
        )
    return bars


def snapshot_xm_demo(
    catalog: DatasetCatalog,
    store_root: Path,
    *,
    dataset_id: str,
    version: str,
    title: str,
    account_ref: str,
    symbols: Sequence[str],
    timeframe: Timeframe,
    period: tuple[datetime, datetime],
    price_source: str,
    clock: Clock,
    generator: GeneratorSpec | None = None,
    thresholds: QualityThresholds = DEFAULT_THRESHOLDS,
    notes: str = "",
) -> tuple[DatasetDescriptor, DataQualityReport]:
    """Fige dans le catalogue les barres du magasin connues à l'instant de l'horloge, pour une période close."""
    origin = _origin(store_root)
    _check_labels(origin, account_ref, price_source, generator)
    _check_presentation(
        origin,
        {
            "dataset_id": dataset_id,
            "title": title,
            "notes": notes,
            "account_ref": account_ref,
            "price_source": price_source,
            "generator": generator.generator if generator else "",
        },
    )
    _check_symbols(symbols)
    acquired_at = clock.now()
    start, end = period
    if not start < end <= acquired_at:
        raise LabDataError("période vide, ou pas encore close à l'instant de l'instantané")
    if reaches_sealed_days((origin,), end) and _holds_bars(store_root):
        raise LabDataError(PERIOD_REFUSALS["SEALED_DAYS"])
    catalog.prepare(dataset_id, version)  # refuse une version enregistrée, retire les restes

    store = MarketStore(store_root, clock)  # lecture seule : aucun type d'environnement donné
    findings = []
    kept: list[Bar] = []
    for symbol in symbols:
        bars = _read_bars(
            store, origin, at=acquired_at, account_ref=account_ref, symbol=symbol, timeframe=timeframe, period=period
        )
        findings += check_bars(
            bars,
            symbol=symbol,
            timeframe=timeframe,
            has_spread=True,
            has_volume=True,
            expected_period=period,
            thresholds=thresholds,
        )
        kept += bars
    if not kept:
        raise LabDataError("aucune barre connue du magasin pour cette période : rien à enregistrer")

    try:
        data_root = catalog.data_dir(dataset_id, version)
        files = snapshot_files(data_root, write_bar_snapshot(data_root, kept, ingested_at=acquired_at))
        descriptor = DatasetDescriptor(
            dataset_id=dataset_id,
            version=version,
            title=title,
            data_origin=origin,
            kind="BARS",
            symbols=tuple(symbols),
            timeframe=timeframe,
            period_start=start,
            period_end=end,
            acquired_at=acquired_at,
            adapter=ADAPTER_NAME,
            adapter_version=ADAPTER_VERSION,
            source_ref=f"magasin de marché (racine marquée), connu au {acquired_at.isoformat()}",
            account_ref=account_ref,
            price_source=price_source,
            time_basis=TIME_BASIS[origin],
            generator=generator,
            files=files,
            row_count=sum(f.rows for f in files),
            content_sha256=dataset_content_digest(files),
            notes=notes or NOTES[origin],
        )
        report = DataQualityReport(
            report_id=uuid7(),
            dataset_id=dataset_id,
            dataset_version=version,
            content_sha256=descriptor.content_sha256,
            data_origin=origin,
            checked_at=acquired_at,
            checker_version=ADAPTER_VERSION,
            rows_checked=len(kept),
            thresholds=thresholds.as_dict(),
            findings=tuple(findings),
            verdict=quality_verdict(findings),
        )
        catalog.register(descriptor, report)
    except BaseException:
        catalog.discard_unregistered(dataset_id, version)  # aucune version à moitié écrite
        raise
    return descriptor, report
