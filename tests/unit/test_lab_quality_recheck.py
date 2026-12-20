"""Refaire le contrôle qualité d'un jeu enregistré : un nouveau rapport à côté de l'ancien, sans toucher au jeu ni
effacer un constat que les barres enregistrées ne peuvent plus montrer. Données fictives."""

from __future__ import annotations

import ast
import hashlib
import json
from collections import Counter
from collections.abc import Iterable
from datetime import timedelta
from pathlib import Path
from typing import Any, get_args

import pytest

from tests.unit import test_lab_backtest_runner as backtest
from tests.unit.test_lab_data import HEADER, NOW, import_sample, weeks, write_csv
from traderia.core.contracts import Bar
from traderia.core.contracts.lab import (
    DataQualityReport,
    DatasetDescriptor,
    DatasetRef,
    QualityCheck,
    QualityFinding,
    quality_verdict,
)
from traderia.core.ports import FixedClock
from traderia.lab.data import (
    CHECKER_VERSION,
    DEFAULT_THRESHOLDS,
    CsvSource,
    DatasetCatalog,
    DatasetQualityError,
    IntegrityError,
    LabDataError,
    TimeBasis,
    check_bars,
    quality,
    recheck_dataset,
)
from traderia.lab.data.recheck import RECOMPUTED

LATER = FixedClock(NOW + timedelta(days=30))
CURRENT = f"quality-{CHECKER_VERSION}.json"
ADDED_IN_1_1 = {"weekly_closure_tolerance_minutes", "min_weekly_closures", "min_usual_closure_share"}
OLD_THRESHOLDS = {k: v for k, v in DEFAULT_THRESHOLDS.as_dict().items() if k not in ADDED_IN_1_1}


def imported(tmp_path: Path, bars: Iterable[Bar], header: str = HEADER) -> tuple[DatasetCatalog, DatasetDescriptor]:
    """Barres horaires importées d'un CSV en UTC."""
    lines = [
        f"{b.open_time_utc:%Y-%m-%d %H:%M:%S},{b.open},{b.high},{b.low},{b.close},{b.tick_volume},{b.spread_points}"
        for b in bars
    ]
    width = header.count(",") + 1
    path = write_csv(tmp_path / "EURUSD_h1.csv", [",".join(x.split(",")[:width]) for x in lines], header=header)
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, _ = import_sample(
        tmp_path, catalog, sources=[CsvSource(path, "EURUSD")], timeframe="H1", time_basis=TimeBasis("UTC")
    )
    return catalog, descriptor


def folder(catalog: DatasetCatalog, descriptor: DatasetDescriptor) -> Path:
    return catalog.version_dir(descriptor.dataset_id, descriptor.version)


def rewrite(path: Path, findings: Iterable[QualityFinding] | None = None, **changes: Any) -> None:
    """Simule un rapport écrit par un autre contrôle ; en usage réel, un rapport ne se modifie jamais."""
    document = json.loads(path.read_text(encoding="utf-8"))
    if findings is not None:
        kept = tuple(findings)
        document |= {"findings": [f.model_dump(mode="json") for f in kept], "verdict": quality_verdict(kept)}
    path.write_text(json.dumps(document | changes), encoding="utf-8")


def make_old(catalog: DatasetCatalog, descriptor: DatasetDescriptor) -> DataQualityReport:
    """Rapport tel que le contrôle 1.0.0 l'aurait écrit : sans les fermetures hebdomadaires ni leurs seuils."""
    report = catalog.quality(descriptor.dataset_id, descriptor.version)
    kept = [f for f in report.findings if "hebdomadaire" not in f.detail]
    rewrite(folder(catalog, descriptor) / "quality.json", kept, checker_version="1.0.0", thresholds=OLD_THRESHOLDS)
    return catalog.quality(descriptor.dataset_id, descriptor.version)


def recheck(catalog: DatasetCatalog, descriptor: DatasetDescriptor) -> DataQualityReport:
    return recheck_dataset(catalog, descriptor.dataset_id, descriptor.version, clock=LATER)


def reference(descriptor: DatasetDescriptor) -> DatasetRef:
    return DatasetRef.model_validate(
        {
            "dataset_id": descriptor.dataset_id,
            "version": descriptor.version,
            "content_sha256": descriptor.content_sha256,
            "data_origin": descriptor.data_origin,
            "price_source": descriptor.price_source,
        }
    )


def hashes(directory: Path) -> dict[str, str]:
    return {
        p.relative_to(directory).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in directory.rglob("*")
        if p.is_file()
    }


def keys(findings: Iterable[QualityFinding]) -> Counter[tuple[str, str, str | None, int]]:
    """Constats comptés, pas en ensemble : un constat répété doit se voir."""
    return Counter((f.check, f.severity, f.symbol, f.count) for f in findings)


def finding(check: str, severity: str = "ERROR", detail: str = "constat d'un ancien contrôle") -> QualityFinding:
    return QualityFinding.model_validate(
        {"check": check, "severity": severity, "symbol": "EURUSD", "count": 1, "detail": detail}
    )


def test_an_old_dataset_gets_its_dated_warning_and_serves_again_without_changing(tmp_path: Path) -> None:
    catalog, descriptor = imported(tmp_path, weeks({3: (0, 24)}))
    make_old(catalog, descriptor)
    before = hashes(folder(catalog, descriptor))
    with pytest.raises(DatasetQualityError, match="contrôle ancien"):
        catalog.require_quality(reference(descriptor))
    report = recheck(catalog, descriptor)
    (outage,) = [f for f in report.findings if "hebdomadaire" in f.detail]
    assert (outage.severity, outage.count) == ("WARNING", 24) and outage.first_at and outage.last_at
    assert (report.checker_version, report.thresholds) == (CHECKER_VERSION, DEFAULT_THRESHOLDS.as_dict())
    assert (report.checked_at, report.rows_checked) == (LATER.now(), descriptor.row_count)
    after = hashes(folder(catalog, descriptor))
    assert after.pop(CURRENT) and after == before  # dataset.json, data/ et quality.json, octet par octet
    assert catalog.verify(descriptor.dataset_id, descriptor.version) == []
    assert catalog.require_quality(reference(descriptor)) == report
    assert catalog.quality(descriptor.dataset_id, descriptor.version) == report


def test_a_recheck_finds_what_the_import_found_and_never_turns_a_fail_into_a_pass(tmp_path: Path) -> None:
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, original = import_sample(tmp_path, catalog)
    old = make_old(catalog, descriptor)
    report = recheck(catalog, descriptor)
    assert keys(report.findings) == keys(original.findings)  # mêmes constats que le contrôle de l'import
    assert report.verdict == "FAIL"
    carried = [f for f in report.findings if str(old.report_id) in f.detail]
    assert {f.check for f in carried} == {"DUPLICATE", "INVALID_ROW"}
    with pytest.raises(DatasetQualityError, match="FAIL"):
        catalog.require_quality(reference(descriptor))


def test_absent_columns_are_still_absent_and_not_read_as_zeros(tmp_path: Path) -> None:
    catalog, descriptor = imported(tmp_path, weeks({}), header="datetime,open,high,low,close")
    make_old(catalog, descriptor)
    report = recheck(catalog, descriptor)
    assert keys(report.findings) == {
        ("SPREAD_ANOMALY", "INFO", "EURUSD", 1): 1,
        ("VOLUME_ANOMALY", "INFO", "EURUSD", 1): 1,
    }
    assert all("absent de la source" in f.detail for f in report.findings)


def test_every_recomputed_finding_is_dated_except_an_absent_column() -> None:
    """``_carried`` reconnaît une colonne absente à l'absence de date : un autre constat sans date couperait le contrôle
    du spread ou du volume. Lu dans le code, donc vrai aussi d'un constat que les données de test ne déclenchent pas."""
    undated = []
    for node in ast.walk(ast.parse(Path(quality.__file__).read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_finding":
            check = ast.literal_eval(node.args[0])
            if check in RECOMPUTED and "times" not in {keyword.arg for keyword in node.keywords}:
                undated.append((check, ast.literal_eval(node.args[1]), ast.literal_eval(node.args[3])))
    assert sorted(undated) == [
        ("SPREAD_ANOMALY", "INFO", "spread absent de la source : coûts à estimer par un autre jeu"),
        ("VOLUME_ANOMALY", "INFO", "volume absent de la source"),
    ]


def test_recomputed_findings_are_dated_on_bars_that_trigger_them_all() -> None:
    bars = weeks({3: (0, 24)})
    first = bars[0].open_time_utc
    figures: dict[int, dict[str, Any]] = {
        10: {"spread_points": 0, "tick_volume": 0},
        11: {"spread_points": 900, "tick_volume": 9000},
        12: {"close": bars[0].close * 5, "high": bars[0].high * 5},
    }
    bars = [b.model_copy(update=figures.get(i, {})) for i, b in enumerate(bars) if i not in (40, 41, 42)]
    frozen = {"open": bars[200].close, "high": bars[200].close, "low": bars[200].close, "close": bars[200].close}
    bars[201:240] = [b.model_copy(update=frozen) for b in bars[201:240]]
    bars[5] = bars[5].model_copy(update={"open_time_utc": bars[5].open_time_utc + timedelta(minutes=7)})
    saturdays = [bars[0].model_copy(update={"open_time_utc": first + timedelta(days=6, weeks=w)}) for w in range(6)]
    found = check_bars(sorted([*bars, *saturdays], key=lambda b: b.open_time_utc), symbol="EURUSD", timeframe="H1")
    assert {f.check for f in found} == RECOMPUTED  # chaque constat recalculé est bien déclenché
    assert all(f.first_at and f.last_at for f in found)


def test_a_symbol_without_any_valid_bar_is_reported_once(tmp_path: Path) -> None:
    good = [f"{b.open_time_utc:%Y-%m-%d %H:%M:%S},{b.open},{b.high},{b.low},{b.close},20,10" for b in weeks({})]
    sources = [
        CsvSource(write_csv(tmp_path / "EURUSD_h1.csv", good), "EURUSD"),
        CsvSource(write_csv(tmp_path / "XAUUSD_h1.csv", []), "XAUUSD"),
    ]
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, original = import_sample(
        tmp_path, catalog, sources=sources, timeframe="H1", time_basis=TimeBasis("UTC")
    )
    make_old(catalog, descriptor)
    assert (
        keys(recheck(catalog, descriptor).findings)
        == keys(original.findings)
        == {("COVERAGE", "ERROR", "XAUUSD", 1): 1}
    )


@pytest.mark.parametrize("check", sorted(set(get_args(QualityCheck)) - RECOMPUTED))
def test_any_check_that_is_not_recomputed_is_carried_over(tmp_path: Path, check: str) -> None:
    """Le défaut est de reprendre : un constat ajouté plus tard au contrat n'est pas perdu par oubli."""
    catalog, descriptor = imported(tmp_path, weeks({}))
    old = make_old(catalog, descriptor)
    rewrite(folder(catalog, descriptor) / "quality.json", [finding(check)])
    (carried,) = recheck(catalog, descriptor).findings
    assert (carried.check, carried.severity) == (check, "ERROR")
    assert str(old.report_id) in carried.detail and "constat d'un ancien contrôle" in carried.detail


def test_a_recomputed_check_is_replaced_not_repeated(tmp_path: Path) -> None:
    catalog, descriptor = imported(tmp_path, weeks({3: (0, 24)}))
    old = [f for f in catalog.quality(descriptor.dataset_id, descriptor.version).findings if f.check == "GAP"]
    make_old(catalog, descriptor)
    rewrite(folder(catalog, descriptor) / "quality.json", old)  # l'ancien rapport avait déjà ce constat daté
    assert list(recheck(catalog, descriptor).findings) == old and len(old) == 1


def test_an_existing_report_is_never_replaced(tmp_path: Path) -> None:
    catalog, descriptor = imported(tmp_path, weeks({}))
    make_old(catalog, descriptor)
    report = recheck(catalog, descriptor)
    before = hashes(folder(catalog, descriptor))
    with pytest.raises(DatasetQualityError, match="déjà écrit"):  # deux contrôles lancés en même temps
        catalog.add_quality_report(report.model_copy(update={"rows_checked": 1}))
    assert hashes(folder(catalog, descriptor)) == before


def test_a_later_recheck_carries_the_carried_findings_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, _ = import_sample(tmp_path, catalog)
    make_old(catalog, descriptor)
    first = recheck(catalog, descriptor)
    for module in ("catalog", "recheck"):
        monkeypatch.setattr(f"traderia.lab.data.{module}.CHECKER_VERSION", "1.2.0")
    second = recheck(catalog, descriptor)
    assert second.checker_version == "1.2.0" and second.findings == first.findings  # ni perdus, ni répétés
    assert {p.name for p in folder(catalog, descriptor).glob("quality*")} == {
        "quality.json",
        CURRENT,
        "quality-1.2.0.json",
    }


def test_every_earlier_report_counts_not_only_the_first_or_the_latest(tmp_path: Path) -> None:
    """Chaque rapport garde son propre constat ; un seul rapport douteux suffit à tout arrêter."""
    catalog, descriptor = imported(tmp_path, weeks({}))
    make_old(catalog, descriptor)
    first, middle, last = (folder(catalog, descriptor) / f"quality{v}.json" for v in ("", "-1.0.1", "-1.0.2"))
    for path, check in ((middle, "INVALID_ROW"), (last, "NON_MONOTONIC"), (first, "DUPLICATE")):
        path.write_bytes(first.read_bytes())
        rewrite(path, [finding(check)])
    for path in (first, middle, last):
        content = path.read_bytes()
        path.write_text("{", encoding="utf-8")
        refused(catalog, descriptor, "illisible", DatasetQualityError)
        path.write_bytes(content)
    assert {f.check for f in recheck(catalog, descriptor).findings} == {"DUPLICATE", "INVALID_ROW", "NON_MONOTONIC"}


def test_a_dataset_that_is_not_fully_read_is_refused(tmp_path: Path) -> None:
    """Les fichiers sont intacts, mais le descripteur fait lire moins de barres qu'il n'en annonce."""
    catalog, descriptor = imported(tmp_path, weeks({}))
    make_old(catalog, descriptor)
    path = folder(catalog, descriptor) / "dataset.json"
    shorter = {"period_end": (descriptor.period_end - timedelta(days=1)).isoformat()}
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | shorter), encoding="utf-8")
    refused(catalog, descriptor, "nombre de barres", IntegrityError)


def test_only_bars_can_be_rechecked(tmp_path: Path) -> None:
    catalog, descriptor = imported(tmp_path, weeks({}))
    make_old(catalog, descriptor)
    path = folder(catalog, descriptor) / "dataset.json"
    ticks = {"kind": "TICKS", "timeframe": None}
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | ticks), encoding="utf-8")
    refused(catalog, descriptor, "jeu de barres", LabDataError)


def test_a_long_text_still_fits_once_carried(tmp_path: Path) -> None:
    catalog, descriptor = imported(tmp_path, weeks({}))
    old = make_old(catalog, descriptor)
    rewrite(folder(catalog, descriptor) / "quality.json", [finding("INVALID_ROW", detail="x" * 500)])
    (carried,) = recheck(catalog, descriptor).findings
    assert len(carried.detail) == 500 and str(old.report_id) in carried.detail


def refused(catalog: DatasetCatalog, descriptor: DatasetDescriptor, match: str, error: type[Exception]) -> None:
    before = hashes(folder(catalog, descriptor))
    with pytest.raises(error, match=match):
        recheck(catalog, descriptor)
    assert hashes(folder(catalog, descriptor)) == before  # rien n'est écrit


def test_a_second_recheck_of_the_same_version_is_refused(tmp_path: Path) -> None:
    catalog, descriptor = imported(tmp_path, weeks({}))
    refused(catalog, descriptor, "déjà", DatasetQualityError)  # quality.json est à jour
    make_old(catalog, descriptor)
    recheck(catalog, descriptor)
    refused(catalog, descriptor, "déjà", DatasetQualityError)


def test_an_altered_data_file_stops_everything(tmp_path: Path) -> None:
    catalog, descriptor = imported(tmp_path, weeks({}))
    make_old(catalog, descriptor)
    target = folder(catalog, descriptor) / "data" / descriptor.files[0].path
    target.write_bytes(target.read_bytes() + b"x")
    refused(catalog, descriptor, "empreinte différente", IntegrityError)


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"content_sha256": "0" * 64}, "autre contenu"),
        ({"dataset_version": "9.9.9"}, "autre contenu"),
        ({"data_origin": "SIMULATED"}, "autre contenu"),
        ({"verdict": "FAIL"}, "illisible"),
        ({"findings": [finding("GAP").model_dump(mode="json") | {"check": "NOM_INCONNU"}]}, "illisible"),
        ({"thresholds": {**OLD_THRESHOLDS, "max_invalid_rate": 0.5}}, "max_invalid_rate"),
        ({"thresholds": {**OLD_THRESHOLDS, "coverage_tolerance_days": 70}}, "coverage_tolerance_days"),
        ({"thresholds": {}}, "max_invalid_rate"),
    ],
)
def test_an_old_report_that_cannot_be_trusted_is_refused(tmp_path: Path, changes: dict[str, Any], match: str) -> None:
    catalog, descriptor = imported(tmp_path, weeks({}))
    make_old(catalog, descriptor)
    path = folder(catalog, descriptor) / "quality.json"
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | changes), encoding="utf-8")
    refused(catalog, descriptor, match, DatasetQualityError)


def test_a_missing_old_report_is_refused(tmp_path: Path) -> None:
    catalog, descriptor = imported(tmp_path, weeks({}))
    (folder(catalog, descriptor) / "quality.json").unlink()
    refused(catalog, descriptor, "absent", DatasetQualityError)


def test_looser_thresholds_are_replaced_by_the_defaults(tmp_path: Path) -> None:
    """Un rapport de la version courante, établi sans fermeture de fin de semaine, se refait avec les seuils actuels."""
    catalog, descriptor = imported(tmp_path, weeks({3: (0, 24)}))
    loose = {**DEFAULT_THRESHOLDS.as_dict(), "expect_weekend_closure": False}
    rewrite(folder(catalog, descriptor) / "quality.json", [], thresholds=loose)
    report = recheck(catalog, descriptor)
    assert report.thresholds == DEFAULT_THRESHOLDS.as_dict()
    assert [f.severity for f in report.findings] == ["WARNING"]


@pytest.mark.parametrize(
    ("damage", "match"),
    [
        (lambda p: p.write_text("{", encoding="utf-8"), "illisible"),
        (lambda p: rewrite(p, content_sha256="0" * 64), "autre contenu"),
        (lambda p: rewrite(p, [finding("DUPLICATE")]), "FAIL"),
        (lambda p: rewrite(p, checker_version="1.0.0"), "contrôle ancien"),
    ],
)
def test_a_bad_current_report_never_falls_back_to_the_original(tmp_path: Path, damage: Any, match: str) -> None:
    catalog, descriptor = imported(tmp_path, weeks({}))
    directory = folder(catalog, descriptor)
    (directory / CURRENT).write_bytes((directory / "quality.json").read_bytes())
    damage(directory / CURRENT)  # quality.json, lui, est valable
    with pytest.raises(DatasetQualityError, match=match):
        catalog.require_quality(reference(descriptor))


def test_a_rechecked_dataset_gives_the_same_backtest(tmp_path: Path) -> None:
    results = []
    for name in ("intact", "refait"):
        lab = backtest.Lab(tmp_path / name)
        request = lab.request()
        if name == "refait":
            make_old(lab.catalog, lab.descriptor)
            recheck(lab.catalog, lab.descriptor)
        results.append(lab.run(request).result)
    assert results[0].metrics == results[1].metrics
    assert results[0].cost_scenarios == results[1].cost_scenarios
