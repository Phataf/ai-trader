"""Import d'un historique externe exporté de MetaTrader 5 (CSV) dans le catalogue du laboratoire.

Ordre des opérations, chacune bloquante :

1. **droits** : licence vérifiée par le propriétaire (recherche et conservation), avant toute lecture ;
2. **provenance** : ``EXTERNAL_HISTORICAL`` seulement, sous une étiquette ``ext-…`` qui ne peut pas être un compte
   XM ; un historique d'un autre courtier n'est jamais assimilé à une mesure XM ;
3. **intégrité** : empreinte SHA-256 de chaque fichier brut, comparée aux empreintes attendues quand elles sont
   fournies (``CHECKSUMS.sha256``) ;
4. **lecture et contrôle qualité** : lignes refusées comptées, doublons, horodatages, trous, interruptions, prix,
   spreads, volumes, convention horaire ;
5. **instantané** : barres triées, doublons retirés (première occurrence), écrites au format du magasin de marché ;
6. **enregistrement** : descripteur et rapport, liés par l'empreinte du contenu.

Un rapport ``FAIL`` n'empêche pas l'enregistrement (le constat est une connaissance) ; il empêche l'usage du jeu dans
une expérience (registre, jalon 2.2).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final

from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.lab import (
    DataQualityReport,
    DatasetDescriptor,
    DatasetLicence,
    QualityFinding,
    dataset_content_digest,
    quality_verdict,
)
from traderia.core.contracts.market import Timeframe
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.storage.market import TIMEFRAMES

from .catalog import DatasetCatalog, IntegrityError, LabDataError, describe_file, snapshot_files, write_bar_snapshot
from .mt5_csv import TimeBasis, read_mt5_bars_csv
from .quality import CHECKER_VERSION, DEFAULT_THRESHOLDS, QualityThresholds, check_bars

ADAPTER_NAME: Final = "mt5-csv-bars"
ADAPTER_VERSION: Final = "1.0.0"


@dataclass(frozen=True, slots=True)
class CsvSource:
    path: Path
    symbol: str


def _check_rights(licence: DatasetLicence) -> None:
    if not (licence.research_use and licence.storage):
        raise LabDataError("droits de recherche et de conservation non établis : import refusé")
    if licence.checked_by != "OWNER":
        raise LabDataError("droits d'un historique externe : vérification du propriétaire exigée")


def _deduplicate(bars: Sequence[Bar]) -> list[Bar]:
    kept: dict[datetime, Bar] = {}
    for bar in bars:
        kept.setdefault(bar.open_time_utc, bar)
    return [kept[moment] for moment in sorted(kept)]


def import_mt5_csv(
    catalog: DatasetCatalog,
    sources: Sequence[CsvSource],
    *,
    dataset_id: str,
    version: str,
    title: str,
    timeframe: Timeframe,
    account_ref: str,
    price_source: str,
    time_basis: TimeBasis,
    licence: DatasetLicence,
    source_ref: str,
    clock: Clock,
    expected_sha256: Mapping[str, str] | None = None,
    expected_period: tuple[datetime, datetime] | None = None,
    thresholds: QualityThresholds = DEFAULT_THRESHOLDS,
    notes: str = "",
) -> tuple[DatasetDescriptor, DataQualityReport]:
    _check_rights(licence)
    if not account_ref.startswith("ext-"):
        raise LabDataError("un historique externe est rangé sous une étiquette ext-… (jamais un compte XM)")
    if not price_source.startswith("ext-"):
        raise LabDataError("la source de prix d'un historique externe s'écrit ext-… (jamais un flux XM)")
    if not sources or len({s.symbol for s in sources}) != len(sources):
        raise LabDataError("un fichier par symbole, au moins un")
    catalog.prepare(dataset_id, version)  # refuse une version enregistrée, retire les restes
    acquired_at = clock.now()

    raw_files = []
    for source in sources:
        raw = describe_file(source.path, source.path.parent)
        expected = (expected_sha256 or {}).get(source.path.name)
        if expected_sha256 is not None and expected != raw.sha256:
            raise IntegrityError(f"{source.path.name} : empreinte {raw.sha256} différente de l'attendue {expected}")
        raw_files.append(raw)

    findings: list[QualityFinding] = []
    kept: list[Bar] = []
    rows_checked = 0
    for source in sources:
        parsed = read_mt5_bars_csv(
            source.path,
            symbol=source.symbol,
            timeframe=timeframe,
            account_ref=account_ref,
            time_basis=time_basis,
            data_origin=DataOrigin.EXTERNAL_HISTORICAL,
        )
        rows_checked += parsed.rows_read
        findings += check_bars(
            parsed.bars,
            symbol=source.symbol,
            timeframe=timeframe,
            issues=parsed.issues,
            rows_read=parsed.rows_read,
            has_spread=parsed.has_spread,
            has_volume=parsed.has_volume,
            expected_period=expected_period,
            thresholds=thresholds,
        )
        kept += _deduplicate(parsed.bars)
    if not kept:
        raise LabDataError("aucune barre valide : rien à enregistrer")

    try:
        data_root = catalog.data_dir(dataset_id, version)
        files = snapshot_files(data_root, write_bar_snapshot(data_root, kept, ingested_at=acquired_at))
        step = TIMEFRAMES[timeframe]
        descriptor = DatasetDescriptor(
            dataset_id=dataset_id,
            version=version,
            title=title,
            data_origin=DataOrigin.EXTERNAL_HISTORICAL,
            kind="BARS",
            symbols=tuple(s.symbol for s in sources),
            timeframe=timeframe,
            period_start=min(b.open_time_utc for b in kept),
            period_end=max(b.open_time_utc for b in kept) + step,
            acquired_at=acquired_at,
            adapter=ADAPTER_NAME,
            adapter_version=ADAPTER_VERSION,
            source_ref=source_ref,
            account_ref=account_ref,
            price_source=price_source,
            time_basis=time_basis.describe(),
            licence=licence,
            files=files,
            source_files=tuple(sorted(raw_files, key=lambda f: f.path)),
            row_count=sum(f.rows for f in files),
            content_sha256=dataset_content_digest(files),
            notes=notes or "Historique externe (autre courtier) : jamais une mesure XM.",
        )
        report = DataQualityReport(
            report_id=uuid7(),
            dataset_id=dataset_id,
            dataset_version=version,
            content_sha256=descriptor.content_sha256,
            data_origin=DataOrigin.EXTERNAL_HISTORICAL,
            checked_at=acquired_at,
            checker_version=CHECKER_VERSION,
            rows_checked=rows_checked,
            thresholds=thresholds.as_dict(),
            findings=tuple(findings),
            verdict=quality_verdict(findings),
        )
        catalog.register(descriptor, report)
    except BaseException:
        catalog.discard_unregistered(dataset_id, version)  # aucune version à moitié écrite
        raise
    return descriptor, report
