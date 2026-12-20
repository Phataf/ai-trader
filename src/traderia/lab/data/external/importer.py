"""Import d'un historique externe décrit par un gabarit (``import_external_bars``), dans le catalogue du laboratoire.

Mêmes étapes, dans le même ordre, que ``import_mt5_csv``, chacune bloquante :

1. **droits** : licence vérifiée par le propriétaire (recherche et conservation), avant toute lecture ;
2. **provenance** : ``EXTERNAL_HISTORICAL`` seulement, compte ``ext-…`` et source de prix ``ext-…-bid`` (les barres
   sont en Bid ; le côté est écrit dans la source de prix, jamais mélangé) ;
3. **intégrité** : empreinte SHA-256 de chaque fichier brut, comparée aux empreintes attendues quand elles sont
   fournies ;
4. **lecture, fusion et contrôle qualité** : gabarit, convention horaire déclarée, fusion Bid et Ask (H-IMPORT-01),
   retrait borné des barres plates des fermetures (sauf ``keep_flat_closed_bars``), puis ``check_bars`` ;
5. **instantané** : barres triées, doublons retirés (première occurrence) ;
6. **enregistrement** : descripteur et rapport, liés par l'empreinte du contenu.

Le prix moyen est refusé dans cet incrément. Aucune de ces données n'est une mesure XM.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Final

from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.lab import (
    DataQualityReport,
    DatasetDescriptor,
    DatasetFile,
    DatasetLicence,
    QualityFinding,
    dataset_content_digest,
    quality_verdict,
)
from traderia.core.contracts.market import Timeframe
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.storage.market import TIMEFRAMES

from ..catalog import DatasetCatalog, IntegrityError, LabDataError, describe_file, snapshot_files, write_bar_snapshot
from ..mt5_csv import RowIssue
from ..quality import CHECKER_VERSION, DEFAULT_THRESHOLDS, QualityThresholds, check_bars
from .layouts import CsvLayout, read_layout_csv
from .normalize import SPREAD_RULE, Normalized, bid_only, drop_flat_closed_bars, merge_bid_ask
from .time_convention import TimeConvention

ADAPTER_NAME: Final = "external-csv-bars"
ADAPTER_VERSION: Final = "1.0.0"
EXTERNAL_NOTE: Final = "Historique externe (autre fournisseur) : jamais une mesure XM."
STUDY_NOTE: Final = "barres plates des fermetures conservées : jeu d'étude, pas de backtest"
UNMEASURED_SPREAD: Final = "spread non mesuré : source au Bid seul, le moteur prend le plancher de l'instrument"


@dataclass(frozen=True, slots=True)
class ExternalSource:
    symbol: str
    bid_path: Path
    ask_path: Path | None = None


def check_rights(licence: DatasetLicence) -> None:
    """Droits d'un historique : recherche et conservation établies, vérifiées par le propriétaire."""
    if not (licence.research_use and licence.storage):
        raise LabDataError("droits de recherche et de conservation non établis : import refusé")
    if licence.checked_by != "OWNER":
        raise LabDataError("droits d'un historique : vérification du propriétaire exigée")


def _check_provenance(account_ref: str, price_source: str) -> None:
    if not account_ref.startswith("ext-"):
        raise LabDataError("un historique externe est rangé sous une étiquette ext-… (jamais un compte XM)")
    if not price_source.startswith("ext-"):
        raise LabDataError("la source de prix d'un historique externe s'écrit ext-… (jamais un flux XM)")
    if not price_source.endswith("-bid"):
        raise LabDataError("la source de prix porte son côté : ext-<source>-bid (barres Bid seulement)")


def _check_shape(
    sources: Sequence[ExternalSource], bid_layout: CsvLayout, ask_layout: CsvLayout | None, point: Decimal
) -> None:
    if not sources or len({s.symbol for s in sources}) != len(sources):
        raise LabDataError("un symbole par source, au moins une source")
    if bid_layout.side != "BID":
        raise LabDataError("le gabarit des barres principales est un gabarit Bid")
    with_ask = {s.ask_path is not None for s in sources}
    if len(with_ask) != 1:
        raise LabDataError("toutes les sources ont un fichier Ask, ou aucune")
    if with_ask == {True} and (ask_layout is None or ask_layout.side != "ASK"):
        raise LabDataError("un fichier Ask demande un gabarit Ask")
    if with_ask == {False} and ask_layout is not None:
        raise LabDataError("un gabarit Ask sans fichier Ask")
    if not point.is_finite() or point <= 0:
        raise LabDataError("le point de l'instrument est un paramètre explicite et positif")


def _deduplicate(bars: Sequence[Bar]) -> list[Bar]:
    kept: dict[datetime, Bar] = {}
    for bar in bars:
        kept.setdefault(bar.open_time_utc, bar)
    return [kept[moment] for moment in sorted(kept)]


def _hash_raw(sources: Sequence[ExternalSource], expected_sha256: Mapping[str, str] | None) -> tuple[DatasetFile, ...]:
    raw_files = []
    for path in (p for s in sources for p in (s.bid_path, s.ask_path) if p is not None):
        raw = describe_file(path, path.parent)
        expected = (expected_sha256 or {}).get(path.name)
        if expected_sha256 is not None and expected != raw.sha256:
            raise IntegrityError(f"{path.name} : empreinte {raw.sha256} différente de l'attendue {expected}")
        raw_files.append(raw)
    return tuple(sorted(raw_files, key=lambda f: f.path))


def import_external_bars(
    catalog: DatasetCatalog,
    sources: Sequence[ExternalSource],
    *,
    dataset_id: str,
    version: str,
    title: str,
    timeframe: Timeframe,
    account_ref: str,
    price_source: str,
    bid_layout: CsvLayout,
    ask_layout: CsvLayout | None,
    time_convention: TimeConvention,
    point: Decimal,
    licence: DatasetLicence,
    source_ref: str,
    clock: Clock,
    expected_sha256: Mapping[str, str] | None = None,
    expected_period: tuple[datetime, datetime] | None = None,
    thresholds: QualityThresholds = DEFAULT_THRESHOLDS,
    keep_flat_closed_bars: bool = False,
    notes: str = "",
) -> tuple[DatasetDescriptor, DataQualityReport]:
    check_rights(licence)
    _check_provenance(account_ref, price_source)
    if time_convention.kind == "SERVER_NY_OFFSET":
        raise LabDataError(
            "heure de serveur MT5 : conversion seulement avec une convention prouvée (H1), voie HISTO-XM ; refusée ici"
        )
    _check_shape(sources, bid_layout, ask_layout, point)
    catalog.prepare(dataset_id, version)  # refuse une version enregistrée, retire les restes
    acquired_at = clock.now()
    raw_files = _hash_raw(sources, expected_sha256)

    findings: list[QualityFinding] = []
    kept: list[Bar] = []
    rows_checked = 0
    removed_notes: list[str] = []
    for source in sources:
        bid = read_layout_csv(source.bid_path, bid_layout, time_convention)
        issues: list[RowIssue] = list(bid.issues)
        ticks = bid_layout.volume_is_ticks
        if source.ask_path is not None and ask_layout is not None:
            ask = read_layout_csv(source.ask_path, ask_layout, time_convention)
            issues += ask.issues
            merged: Normalized = merge_bid_ask(
                bid.rows,
                ask.rows,
                symbol=source.symbol,
                timeframe=timeframe,
                account_ref=account_ref,
                point=point,
                ticks_volume=ticks,
            )
        else:
            merged = bid_only(
                bid.rows, symbol=source.symbol, timeframe=timeframe, account_ref=account_ref, ticks_volume=ticks
            )
        issues += merged.issues
        bars = merged.bars
        if not keep_flat_closed_bars:
            removal = drop_flat_closed_bars(merged.bars, merged.volumes)
            bars = removal.kept
            removed_notes.append(f"{source.symbol} : {removal.describe()}")
        rows_checked += bid.rows_read
        findings += check_bars(
            bars,
            symbol=source.symbol,
            timeframe=timeframe,
            issues=issues,
            rows_read=bid.rows_read,
            has_spread=True,  # une source au Bid seul porte un spread nul : signalé « spread nul » (WARNING)
            has_volume=bid_layout.volume_is_ticks,
            expected_period=expected_period,
            thresholds=thresholds,
        )
        kept += _deduplicate(bars)
    if not kept:
        raise LabDataError("aucune barre valide : rien à enregistrer")

    spread_note = SPREAD_RULE if ask_layout is not None else UNMEASURED_SPREAD
    flat_note = STUDY_NOTE if keep_flat_closed_bars else " ; ".join(removed_notes)
    all_notes = " ".join(part for part in (notes, EXTERNAL_NOTE, spread_note + ".", flat_note + ".") if part)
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
            time_basis=time_convention.describe(),
            licence=licence,
            files=files,
            source_files=raw_files,
            row_count=sum(f.rows for f in files),
            content_sha256=dataset_content_digest(files),
            notes=all_notes,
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
