"""Série ``D1`` d'un jeu ``SIMULATED`` intrajournalier, écrite comme un jeu du catalogue.

Une stratégie en direct lit sa tendance sur des barres ``D1`` déjà closes. Cette série les forme avec la même fonction
que le banc d'essai (``aggregate``), sur une journée de la liste fermée de ``server_days``. Même jeu source, même
journée : même série.

Une journée que le jeu source ne couvre pas en entier est écartée, au début comme à la fin. Une journée de plus de
24 heures est refusée : le magasin de marché rend une barre ``D1`` lisible 24 heures après son ouverture, donc avant sa
fin.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Final

from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import (
    DataQualityReport,
    DatasetDescriptor,
    DatasetRef,
    GeneratorSpec,
    dataset_content_digest,
    quality_verdict,
)
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.lab.data.catalog import DatasetCatalog, LabDataError, snapshot_files, write_bar_snapshot
from traderia.lab.data.quality import CHECKER_VERSION, DEFAULT_THRESHOLDS, check_bars
from traderia.lab.data.server_days import SERVER_DAY_KEY, day_parameter, known_day

from .feed import BarSeries, aggregate, load_dataset_bars

DAILY_GENERATOR: Final = "daily-aggregation"
DAILY_GENERATOR_VERSION: Final = "1.0.0"
_DAY: Final = timedelta(days=1)


def export_daily(
    catalog: DatasetCatalog,
    source: DatasetDescriptor,
    *,
    day_id: str,
    dataset_id: str,
    version: str,
    clock: Clock,
) -> tuple[DatasetDescriptor, DataQualityReport]:
    """Agrège, contrôle et enregistre la série ``D1`` de ``source``. Rien n'est écrit en cas de refus."""
    where = f"{source.dataset_id} {source.version}"
    if source.data_origin is not DataOrigin.SIMULATED or source.generator is None or source.price_source is None:
        raise LabDataError(f"{where} : seul un jeu SIMULATED généré s'exporte en D1")
    if source.timeframe is None or source.timeframe == "D1" or len(source.symbols) != 1:
        raise LabDataError(f"{where} : un seul symbole et une unité plus courte que la D1")
    if source.account_ref is None:
        raise LabDataError(f"{where} : compte absent")
    day = known_day(day_id, price_source=source.price_source)
    ref = DatasetRef(
        dataset_id=source.dataset_id,
        version=source.version,
        content_sha256=source.content_sha256,
        data_origin=source.data_origin,
        price_source=source.price_source,
    )
    catalog.require_quality(ref)
    fine = load_dataset_bars(catalog, ref, start=source.period_start, end=source.period_end, clock=clock)
    if len(fine) != source.row_count:
        raise LabDataError(f"{where} : {len(fine)} barres lues, {source.row_count} attendues")
    series = aggregate(BarSeries(fine), "D1", day)
    bars = []
    for bar, known in zip(series.bars, series.available, strict=True):
        if bar.open_time_utc < source.period_start or known > source.period_end:
            continue  # journée incomplète
        if known != bar.open_time_utc + _DAY:
            raise LabDataError(f"journée du {bar.open_time_utc.isoformat()} : plus de 24 heures, lisible avant sa fin")
        bars.append(bar)
    if not bars:
        raise LabDataError(f"{where} : aucune journée entière")
    symbol = source.symbols[0]
    catalog.prepare(dataset_id, version)  # refuse une version enregistrée, retire les restes
    acquired_at = clock.now()
    try:
        data_root = catalog.data_dir(dataset_id, version)
        files = snapshot_files(data_root, write_bar_snapshot(data_root, bars, ingested_at=acquired_at))
        descriptor = DatasetDescriptor(
            dataset_id=dataset_id,
            version=version,
            title=f"{symbol} D1 simulé, journée {day_id}, agrégé de {where}",
            data_origin=DataOrigin.SIMULATED,
            kind="BARS",
            symbols=(symbol,),
            timeframe="D1",
            period_start=bars[0].open_time_utc,
            period_end=bars[-1].open_time_utc + _DAY,
            acquired_at=acquired_at,
            adapter=DAILY_GENERATOR,
            adapter_version=DAILY_GENERATOR_VERSION,
            source_ref=f"agrégation {DAILY_GENERATOR} {DAILY_GENERATOR_VERSION} de {where}",
            account_ref=source.account_ref,
            price_source=source.price_source,
            time_basis="UTC (généré)",
            generator=GeneratorSpec(
                generator=DAILY_GENERATOR,
                generator_version=DAILY_GENERATOR_VERSION,
                seed=source.generator.seed,
                parameters={
                    "source": {
                        "dataset_id": source.dataset_id,
                        "version": source.version,
                        "content_sha256": source.content_sha256,
                    },
                    SERVER_DAY_KEY: day_parameter(day),
                },
            ),
            files=files,
            row_count=len(bars),
            content_sha256=dataset_content_digest(files),
            notes="Données synthétiques : jamais une preuve ni une mesure XM. Journée du serveur : hypothèse.",
        )
        findings = check_bars(bars, symbol=symbol, timeframe="D1", server_day=day)
        report = DataQualityReport(
            report_id=uuid7(),
            dataset_id=dataset_id,
            dataset_version=version,
            content_sha256=descriptor.content_sha256,
            data_origin=DataOrigin.SIMULATED,
            checked_at=acquired_at,
            checker_version=CHECKER_VERSION,
            rows_checked=len(bars),
            thresholds=DEFAULT_THRESHOLDS.as_dict(),
            findings=tuple(findings),
            verdict=quality_verdict(findings),
        )
        catalog.register(descriptor, report)
    except BaseException:
        catalog.discard_unregistered(dataset_id, version)  # aucune version à moitié écrite
        raise
    return descriptor, report


__all__ = ["DAILY_GENERATOR", "DAILY_GENERATOR_VERSION", "export_daily"]
