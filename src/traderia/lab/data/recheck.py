"""Refaire le contrôle qualité d'un jeu enregistré, quand la version ou les seuils du contrôle ont changé.

Le jeu ne change pas : un nouveau rapport ``quality-<version du contrôle>.json`` s'ajoute, une seule fois, à côté des
anciens. Les barres enregistrées ne montrent plus les lignes refusées, les doublons ni l'ordre du fichier d'origine :
ces constats sont repris des anciens rapports, gravité comprise, sinon un jeu ``FAIL`` pourrait devenir ``PASS``.
"""

from __future__ import annotations

from typing import Final

from traderia.core.contracts import Bar
from traderia.core.contracts.lab import DataQualityReport, DatasetDescriptor, QualityFinding, quality_verdict
from traderia.core.ids import uuid7
from traderia.core.ports import Clock

from .catalog import DatasetCatalog, DatasetQualityError, IntegrityError, LabDataError
from .quality import CHECKER_VERSION, DEFAULT_THRESHOLDS, changed_thresholds, check_bars
from .server_days import declared_day

RECOMPUTED: Final = frozenset(
    {"GAP", "MISALIGNED", "OUTLIER", "STALE", "OUT_OF_SESSION", "TIMEZONE", "SPREAD_ANOMALY", "VOLUME_ANOMALY"}
)
"""Constats que les barres enregistrées montrent encore. Tout autre constat est repris, jamais oublié."""
NOT_REPLAYABLE: Final = frozenset({"max_invalid_rate", "coverage_tolerance_days"})
"""Seuils de constats repris : leur gravité ne peut pas être recalculée avec les seuils actuels."""
CARRIED: Final = "repris du rapport "


def _carried(report: DataQualityReport) -> list[QualityFinding]:
    """Constats à reprendre. Un constat sans date ne vient pas des barres : une colonne absente de la source, par
    exemple, se lirait comme des zéros."""
    found = []
    for finding in report.findings:
        if finding.check in RECOMPUTED and finding.first_at is not None:
            continue
        detail = finding.detail
        if not detail.startswith(CARRIED):
            detail = f"{CARRIED}{report.report_id} : {detail}"[:500]
        found.append(finding.model_copy(update={"detail": detail}))
    return found


def _stored_bars(catalog: DatasetCatalog, descriptor: DatasetDescriptor, clock: Clock) -> dict[str, list[Bar]]:
    store = catalog.market_store(descriptor.dataset_id, descriptor.version, clock)  # vérifie les empreintes
    bars: dict[str, list[Bar]] = {}
    for symbol in descriptor.symbols:
        table = store.as_of("bars", descriptor.period_end, origins=[descriptor.data_origin], symbol=symbol)
        names = [name for name in table.column_names if name in Bar.model_fields]
        bars[symbol] = [Bar.model_validate(row) for row in table.select(names).to_pylist()]
    if sum(map(len, bars.values())) != descriptor.row_count:
        raise IntegrityError("le nombre de barres lues n'est pas celui du descripteur")
    return bars


def recheck_dataset(catalog: DatasetCatalog, dataset_id: str, version: str, *, clock: Clock) -> DataQualityReport:
    """Contrôle de nouveau un jeu, avec la version et les seuils par défaut actuels. Refuse, sans rien écrire, si le
    contrôle est déjà à jour, si une empreinte diffère ou si un ancien rapport n'est pas sûr : il faut alors une
    nouvelle version du jeu, depuis sa source."""
    descriptor = catalog.get(dataset_id, version)
    where = f"{dataset_id} {version}"
    if descriptor.kind != "BARS" or descriptor.timeframe is None:
        raise LabDataError(f"{where} : seul un jeu de barres se contrôle")
    previous = catalog.quality_reports(descriptor)
    for report in previous:
        changed = changed_thresholds(report.thresholds)
        if report.checker_version == CHECKER_VERSION and not changed:
            raise DatasetQualityError(f"{where} : contrôle {CHECKER_VERSION} déjà fait")
        if lost := NOT_REPLAYABLE & set(changed):
            raise DatasetQualityError(f"{where} : ancien rapport à d'autres seuils ({', '.join(sorted(lost))})")
    carried = list(dict.fromkeys(finding for report in previous for finding in _carried(report)))
    undated = {(f.check, f.severity, f.symbol) for f in carried if f.first_at is None}
    findings = list(carried)
    bars = _stored_bars(catalog, descriptor, clock)
    for symbol, series in bars.items():
        found = check_bars(
            series,
            symbol=symbol,
            timeframe=descriptor.timeframe,
            has_spread=("SPREAD_ANOMALY", "INFO", symbol) not in undated,
            has_volume=("VOLUME_ANOMALY", "INFO", symbol) not in undated,
            server_day=declared_day(descriptor),
        )
        # Un constat sans date que le nouveau contrôle redonne est déjà repris : il n'est pas répété.
        findings += [f for f in found if f.first_at is not None or (f.check, f.severity, f.symbol) not in undated]
    report = DataQualityReport(
        report_id=uuid7(),
        dataset_id=dataset_id,
        dataset_version=version,
        content_sha256=descriptor.content_sha256,
        data_origin=descriptor.data_origin,
        checked_at=clock.now(),
        checker_version=CHECKER_VERSION,
        rows_checked=descriptor.row_count,
        thresholds=DEFAULT_THRESHOLDS.as_dict(),
        findings=tuple(findings),
        verdict=quality_verdict(findings),
    )
    catalog.add_quality_report(report)
    return report
