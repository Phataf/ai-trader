"""Données du laboratoire (jalon 2.1) : convention horaire, lecture CSV MT5, import d'historique externe, intégrité
du catalogue, contrôle qualité et générateur simulé déterministe. Toutes les données sont fictives."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.lab import DatasetLicence, QualityFinding
from traderia.core.ports import FixedClock
from traderia.lab.data import (
    CHECKER_VERSION,
    DEFAULT_THRESHOLDS,
    CsvFormatError,
    CsvSource,
    DatasetCatalog,
    IntegrityError,
    LabDataError,
    QualityThresholds,
    TimeBasis,
    check_bars,
    generate_bars,
    generate_simulated,
    import_mt5_csv,
    read_mt5_bars_csv,
)
from traderia.lab.data.simulated import SimulationParameters, VolatilityRegime

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
SERVER = TimeBasis("SERVER_NY_OFFSET", 7)
HEADER = "datetime,open,high,low,close,volume,spread"


def local(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    """Heure locale de la source, sans fuseau (la convention est appliquée par ``TimeBasis``)."""
    return datetime(year, month, day, hour, minute)  # noqa: DTZ001 - heure locale voulue


def licence(**changes: Any) -> DatasetLicence:
    base: dict[str, Any] = {
        "licence": "données fictives de test",
        "evidence": "tests/unit/test_lab_data.py",
        "checked_at": NOW,
        "checked_by": "OWNER",
        "research_use": True,
        "storage": True,
    }
    return DatasetLicence.model_validate({**base, **changes})


def server_minutes(start: datetime, count: int) -> list[datetime]:
    """Minutes consécutives en heure du serveur (naïves), à partir de ``start``."""
    return [start + timedelta(minutes=i) for i in range(count)]


def csv_lines(times: Iterable[datetime], *, price: float = 2000.0, step: float = 0.1) -> list[str]:
    lines = []
    for index, moment in enumerate(times):
        o = price + step * index
        c = o + step
        lines.append(f"{moment:%Y-%m-%d %H:%M:%S},{o:.2f},{c + 0.05:.2f},{o - 0.05:.2f},{c:.2f},{30 + index % 5},25")
    return lines


def write_csv(path: Path, lines: list[str], header: str = HEADER) -> Path:
    path.write_text("\n".join([header, *lines]) + "\n", encoding="utf-8")
    return path


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- convention horaire -------------------------------------------------------------------------------------------


def test_server_time_follows_new_york_daylight_saving() -> None:
    # semaine d'hiver : 00:00 serveur = 17:00 à New York (UTC-5) = 22:00 UTC la veille
    assert SERVER.to_utc(local(2025, 1, 6, 0, 0)) == datetime(2025, 1, 5, 22, 0, tzinfo=UTC)
    # semaine d'été : 00:00 serveur = 17:00 à New York (UTC-4) = 21:00 UTC la veille
    assert SERVER.to_utc(local(2025, 7, 7, 0, 0)) == datetime(2025, 7, 6, 21, 0, tzinfo=UTC)
    # 02:30 à New York n'existe pas le 9 mars 2025 (09:30 serveur)
    assert SERVER.to_utc(local(2025, 3, 9, 9, 30)) is None
    assert TimeBasis("UTC").to_utc(local(2025, 1, 6)) == datetime(2025, 1, 6, tzinfo=UTC)
    with pytest.raises(ValueError, match="aucun décalage"):
        TimeBasis("UTC", 3)


# --- lecture CSV --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "header",
    [
        "datetime,open,high,low,close,volume,bid",  # colonne inconnue
        "datetime,open,high,close,volume",  # colonne obligatoire manquante
        "datetime,open,high,low,close,volume,tick_volume",  # deux volumes
        "",
    ],
)
def test_unexpected_formats_are_refused(tmp_path: Path, header: str) -> None:
    path = write_csv(tmp_path / "XAUUSD_m1.csv", [], header=header)
    with pytest.raises(CsvFormatError):
        read_mt5_bars_csv(path, symbol="XAUUSD", timeframe="M1", account_ref="ext-test", time_basis=SERVER)


def test_bad_rows_are_counted_not_guessed(tmp_path: Path) -> None:
    good = csv_lines(server_minutes(local(2025, 1, 6, 10, 0), 3))
    lines = [
        good[0],
        "2025-01-06 10:01:00,abc,1,1,1,3,25",  # nombre illisible
        "2025-01-06 10:02:00,2000,1999,2001,2000,3,25",  # plus haut sous le plus bas
        "2025-01-06 10:03:00,2000,2001,1999",  # champs manquants
        "06/01/2025 10:04,2000,2001,1999,2000,3,25",  # horodatage illisible
        "2025-03-09 09:30:00,2000,2001,1999,2000,3,25",  # heure inexistante à New York
        good[1],
    ]
    path = write_csv(tmp_path / "XAUUSD_m1.csv", lines)
    parsed = read_mt5_bars_csv(path, symbol="XAUUSD", timeframe="M1", account_ref="ext-test", time_basis=SERVER)
    assert parsed.rows_read == 7
    assert len(parsed.bars) == 2
    assert [issue.line for issue in parsed.issues] == [3, 4, 5, 6, 7]
    assert all(bar.data_origin is DataOrigin.EXTERNAL_HISTORICAL for bar in parsed.bars)
    assert parsed.bars[0].open == Decimal("2000.00")  # décimal exact, jamais arrondi
    assert parsed.has_spread and parsed.has_volume


# --- import d'un historique externe -------------------------------------------------------------------------------


def sample_sources(tmp_path: Path) -> list[CsvSource]:
    week = server_minutes(local(2025, 1, 6, 0, 0), 600)  # lundi 00:00 serveur = dimanche 22:00 UTC
    gold = csv_lines(week)
    gold.insert(10, gold[9])  # doublon identique
    conflicting = gold[20].replace(",25", ",99")  # même instant, autre spread
    gold.insert(21, conflicting)
    gold.insert(30, "2025-01-06 00:29:00,0,1,1,1,3,25")  # prix nul
    fx = csv_lines(week, price=1.03, step=0.00001)
    raw = tmp_path / "raw"
    raw.mkdir()
    return [
        CsvSource(write_csv(raw / "XAUUSD_m1.csv", gold), "XAUUSD"),
        CsvSource(write_csv(raw / "EURUSD_m1.csv", fx), "EURUSD"),
    ]


def import_sample(tmp_path: Path, catalog: DatasetCatalog, **changes: Any) -> Any:
    sources = changes.pop("sources", None) or sample_sources(tmp_path)
    options: dict[str, Any] = {
        "dataset_id": "ext-test-m1",
        "version": "1.0.0",
        "title": "Barres M1 fictives",
        "timeframe": "M1",
        "account_ref": "ext-test",
        "price_source": "ext-test-feed",
        "time_basis": SERVER,
        "licence": licence(),
        "source_ref": "fichiers fictifs générés par le test",
        "clock": FixedClock(NOW),
        "expected_sha256": {s.path.name: sha256(s.path) for s in sources},
    }
    options.update(changes)
    return import_mt5_csv(catalog, sources, **options)


def checks(findings: Iterable[QualityFinding]) -> set[tuple[str, str]]:
    return {(f.check, f.severity) for f in findings}


def test_import_records_provenance_rights_fingerprints_and_quality(tmp_path: Path) -> None:
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, report = import_sample(tmp_path, catalog)
    assert descriptor.data_origin is DataOrigin.EXTERNAL_HISTORICAL
    assert descriptor.licence is not None and descriptor.licence.checked_by == "OWNER"
    assert {f.path for f in descriptor.source_files} == {"XAUUSD_m1.csv", "EURUSD_m1.csv"}
    assert descriptor.row_count == 1200  # doublons et ligne refusée retirés
    assert descriptor.period_start == datetime(2025, 1, 5, 22, 0, tzinfo=UTC)
    assert "New York +7" in descriptor.time_basis
    assert descriptor.price_source == "ext-test-feed"
    found = checks(report.findings)
    assert {("DUPLICATE", "WARNING"), ("DUPLICATE", "ERROR"), ("INVALID_ROW", "ERROR")} <= found
    assert report.verdict == "FAIL"  # un doublon contradictoire ne passe jamais inaperçu
    assert report.content_sha256 == descriptor.content_sha256
    assert catalog.verify("ext-test-m1", "1.0.0") == []
    assert catalog.get("ext-test-m1", "1.0.0") == descriptor
    assert catalog.quality("ext-test-m1", "1.0.0") == report
    assert [d.dataset_id for d in catalog.entries()] == ["ext-test-m1"]


def test_imported_bars_are_read_as_of_and_never_as_xm(tmp_path: Path) -> None:
    catalog = DatasetCatalog(tmp_path / "catalog")
    import_sample(tmp_path, catalog)
    store = catalog.market_store("ext-test-m1", "1.0.0", FixedClock(NOW))
    first_close = datetime(2025, 1, 5, 22, 1, tzinfo=UTC)
    external = store.as_of("bars", first_close, origins=[DataOrigin.EXTERNAL_HISTORICAL], symbol="XAUUSD")
    assert external.num_rows == 1  # une barre n'est visible qu'à sa clôture
    assert store.as_of("bars", NOW, origins=[DataOrigin.XM_DEMO, DataOrigin.XM_REAL]).num_rows == 0


def test_import_is_deterministic(tmp_path: Path) -> None:
    sources = sample_sources(tmp_path)
    first, _ = import_sample(tmp_path, DatasetCatalog(tmp_path / "a"), sources=sources)
    second, _ = import_sample(tmp_path, DatasetCatalog(tmp_path / "b"), sources=sources)
    assert first.content_sha256 == second.content_sha256


def test_checksum_mismatch_refuses_the_import_and_leaves_nothing(tmp_path: Path) -> None:
    catalog = DatasetCatalog(tmp_path / "catalog")
    sources = sample_sources(tmp_path)
    expected = {s.path.name: sha256(s.path) for s in sources} | {"EURUSD_m1.csv": "0" * 64}
    with pytest.raises(IntegrityError, match=r"EURUSD_m1\.csv"):
        import_sample(tmp_path, catalog, sources=sources, expected_sha256=expected)
    assert not (tmp_path / "catalog" / "ext-test-m1").exists()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"licence": licence(storage=False)}, "conservation"),
        ({"licence": licence(research_use=False)}, "recherche"),
        ({"licence": licence(checked_by="LAB_AGENT")}, "propriétaire"),
        ({"account_ref": "xm-demo-a"}, "jamais un compte XM"),
        ({"price_source": "xm-demo"}, "jamais un flux XM"),
    ],
)
def test_rights_and_provenance_are_checked_before_reading(
    tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(LabDataError, match=message):
        import_sample(tmp_path, DatasetCatalog(tmp_path / "catalog"), **changes)


def test_registered_versions_are_immutable_and_tampering_is_detected(tmp_path: Path) -> None:
    catalog = DatasetCatalog(tmp_path / "catalog")
    sources = sample_sources(tmp_path)
    descriptor, _ = import_sample(tmp_path, catalog, sources=sources)
    with pytest.raises(LabDataError, match="déjà enregistrée"):
        import_sample(tmp_path, catalog, sources=sources)
    data = catalog.data_dir("ext-test-m1", "1.0.0")
    target = data / descriptor.files[0].path
    target.write_bytes(target.read_bytes() + b"x")
    (data / "bars" / "stray.parquet").write_bytes(b"")
    problems = catalog.verify("ext-test-m1", "1.0.0")
    assert any("empreinte différente" in p for p in problems)
    assert any("inattendu" in p for p in problems)
    with pytest.raises(IntegrityError):
        catalog.market_store("ext-test-m1", "1.0.0", FixedClock(NOW))


def test_catalog_refuses_path_like_identifiers(tmp_path: Path) -> None:
    catalog = DatasetCatalog(tmp_path)
    for dataset_id, version in (("../x", "1.0.0"), ("ok-id", "1.0"), ("Upper", "1.0.0")):
        with pytest.raises(LabDataError, match="invalide"):
            catalog.version_dir(dataset_id, version)


# --- contrôle qualité ---------------------------------------------------------------------------------------------


def bar(moment: datetime, price: str = "100", *, spread: int = 10, volume: int = 20, **changes: Any) -> Bar:
    values: dict[str, Any] = {
        "account_ref": "ext-test",
        "symbol": "EURUSD",
        "timeframe": "M1",
        "open_time_utc": moment,
        "open": Decimal(price),
        "high": Decimal(price) + Decimal("0.02"),
        "low": Decimal(price) - Decimal("0.02"),
        "close": Decimal(price),
        "tick_volume": volume,
        "spread_points": spread,
        "data_origin": DataOrigin.EXTERNAL_HISTORICAL,
    }
    values.update(changes)
    return Bar.model_validate(values)


def series(start: datetime, count: int) -> list[Bar]:
    return [bar(start + timedelta(minutes=i), f"{100 + (i % 7) * 0.01:.2f}") for i in range(count)]


MONDAY = datetime(2025, 1, 6, 8, 0, tzinfo=UTC)


def run(bars: list[Bar], **options: Any) -> set[tuple[str, str]]:
    return checks(check_bars(bars, symbol="EURUSD", timeframe="M1", **options))


def test_clean_series_passes() -> None:
    assert run(series(MONDAY, 300)) == set()


def test_intraday_gaps_are_reported_and_weekend_closure_is_not() -> None:
    bars = series(MONDAY, 100) + series(MONDAY + timedelta(hours=4), 100)
    assert {("GAP", "INFO"), ("GAP", "WARNING")} <= run(bars)
    friday = datetime(2025, 1, 10, 20, 0, tzinfo=UTC)
    sunday = datetime(2025, 1, 12, 22, 0, tzinfo=UTC)
    (note,) = check_bars(series(friday, 60) + series(sunday, 60), symbol="EURUSD", timeframe="M1")
    assert (note.check, note.severity) == ("GAP", "INFO") and "non établie" in note.detail  # un seul week-end


def test_weekend_bars_misalignment_and_disorder() -> None:
    saturday = datetime(2025, 1, 11, 10, 0, tzinfo=UTC)
    assert ("OUT_OF_SESSION", "WARNING") in run(series(saturday, 30))
    assert ("OUT_OF_SESSION", "WARNING") not in run(
        series(saturday, 30), thresholds=QualityThresholds(expect_weekend_closure=False)
    )
    shifted = [bar(MONDAY + timedelta(seconds=30))]
    assert ("MISALIGNED", "ERROR") in run(series(MONDAY, 5) + shifted)
    disordered = series(MONDAY, 10)
    disordered[3], disordered[4] = disordered[4], disordered[3]
    assert ("NON_MONOTONIC", "WARNING") in run(disordered)


# --- fermetures hebdomadaires -----------------------------------------------------------------------------------------

HOUR = timedelta(hours=1)
WEEK = timedelta(weeks=1)
OPEN = datetime(2025, 1, 5, 22, 0, tzinfo=UTC)  # dimanche ; la semaine de marché dure 120 heures, la fermeture 48


def weeks(lost: dict[int, tuple[int, int]], count: int = 8) -> list[Bar]:
    """``count`` semaines de barres horaires ; ``lost[i] = (début, fin)`` : heures perdues à ces deux bords."""
    found = []
    for week in range(count):
        first, last = lost.get(week, (0, 0))
        for hour in range(first, 120 - last):
            moment = OPEN + WEEK * week + HOUR * hour
            found.append(bar(moment, f"{100 + (hour % 7) * 0.01:.2f}", timeframe="H1"))
    return found


def closures(bars: list[Bar], **options: Any) -> list[QualityFinding]:
    """Constats de fermeture hebdomadaire, reconnus à leur texte."""
    found = check_bars(bars, symbol="EURUSD", timeframe="H1", **options)
    return [f for f in found if f.check == "GAP" and "hebdomadaire" in f.detail]


def test_identical_weekly_closures_leave_no_finding() -> None:
    assert check_bars(weeks({}), symbol="EURUSD", timeframe="H1") == []


@pytest.mark.parametrize(
    ("lost", "missing", "closed_at", "reopened_at"),
    [
        ({3: (0, 24)}, 24, OPEN + WEEK * 3 + HOUR * 96, OPEN + WEEK * 4),  # vendredi
        ({3: (0, 48)}, 48, OPEN + WEEK * 3 + HOUR * 72, OPEN + WEEK * 4),  # jeudi et vendredi
        ({3: (26, 0)}, 26, OPEN + WEEK * 2 + HOUR * 120, OPEN + WEEK * 3 + HOUR * 26),  # dimanche soir et lundi
        ({3: (120, 0)}, 168, OPEN + WEEK * 2 + HOUR * 120, OPEN + WEEK * 4),  # semaine entière, fermeture comprise
    ],
)
def test_an_outage_beside_a_weekend_is_reported_with_its_dates(
    lost: dict[int, tuple[int, int]], missing: int, closed_at: datetime, reopened_at: datetime
) -> None:
    (finding,) = closures(weeks(lost))
    assert (finding.severity, finding.count) == ("WARNING", missing)
    assert (finding.first_at, finding.last_at) == (closed_at, reopened_at)
    assert "48 h" in finding.detail


@pytest.mark.parametrize(("hours", "reported"), [(1, False), (2, True)])
def test_a_clock_change_hour_is_admitted(hours: int, reported: bool) -> None:
    for lost in ({3: (hours, 0)}, {3: (0, hours)}):
        assert bool(closures(weeks(lost))) is reported


def test_a_shorter_closure_is_reported_too() -> None:
    """Si la plupart des vendredis manquent, l'habitude est fausse : les bonnes semaines le montrent."""
    bars = weeks(dict.fromkeys((0, 1, 2, 4, 5, 6), (0, 24)))
    (finding,) = closures(bars)
    assert finding.severity == "WARNING" and "plus courte" in finding.detail
    assert (finding.first_at, finding.last_at) == (OPEN + WEEK * 3 + HOUR * 120, OPEN + WEEK * 4)


@pytest.mark.parametrize("count", [2, 3, 4])
def test_too_few_weekends_cannot_set_the_usual_closure(count: int) -> None:
    (finding,) = closures(weeks({0: (0, 24)}, count))
    assert (finding.severity, finding.count) == ("INFO", count - 1)
    assert "non établie" in finding.detail
    assert (finding.first_at, finding.last_at) == (OPEN + HOUR * 96, OPEN + WEEK * (count - 1))


def test_without_a_majority_the_usual_closure_is_not_established() -> None:
    """Sept fermetures, trois normales et quatre pannes différentes : rien n'est « habituel », et le rapport le dit."""
    (finding,) = closures(weeks({0: (0, 10), 1: (0, 20), 2: (0, 30), 3: (0, 40)}))
    assert (finding.severity, finding.count) == ("WARNING", 7)
    assert "non établie" in finding.detail


def test_closures_are_not_judged_without_an_expected_weekend() -> None:
    assert closures(weeks({3: (0, 24)}), thresholds=QualityThresholds(expect_weekend_closure=False)) == []


def test_a_single_session_has_no_closure_to_judge() -> None:
    assert closures(weeks({}, 1)) == []


def test_the_report_names_the_version_of_the_checker() -> None:
    assert CHECKER_VERSION == "1.1.0"
    assert DEFAULT_THRESHOLDS.as_dict()["weekly_closure_tolerance_minutes"] == 60


def test_price_anomalies() -> None:
    jump = series(MONDAY, 200)
    jump[100] = bar(MONDAY + timedelta(minutes=100), "130.00")
    assert ("OUTLIER", "WARNING") in run(jump)
    frozen = series(MONDAY, 10) + [
        bar(MONDAY + timedelta(minutes=10 + i), "100.00", high=Decimal("100.00"), low=Decimal("100.00"))
        for i in range(40)
    ]
    assert ("STALE", "WARNING") in run(frozen)


def test_spread_and_volume_anomalies() -> None:
    bars = series(MONDAY, 100)
    bars[5] = bar(MONDAY + timedelta(minutes=5), "100.01", spread=0)
    bars[6] = bar(MONDAY + timedelta(minutes=6), "100.02", spread=500)
    bars[7] = bar(MONDAY + timedelta(minutes=7), "100.03", volume=0)
    found = run(bars)
    assert ("SPREAD_ANOMALY", "WARNING") in found
    assert ("VOLUME_ANOMALY", "INFO") in found
    assert ("SPREAD_ANOMALY", "INFO") in run(series(MONDAY, 10), has_spread=False)
    assert ("VOLUME_ANOMALY", "INFO") in run(series(MONDAY, 10), has_volume=False)


def test_wrong_time_convention_is_suspected() -> None:
    weeks = []
    for week in range(3):  # ouvertures le lundi 00:00 UTC : heure du serveur prise pour de l'UTC
        monday = datetime(2025, 1, 6, tzinfo=UTC) + timedelta(weeks=week)
        weeks += series(monday, 30) + series(monday + timedelta(days=4, hours=20), 30)
    assert ("TIMEZONE", "WARNING") in run(weeks)


def test_coverage_against_expected_period() -> None:
    period = (MONDAY - timedelta(days=30), MONDAY + timedelta(days=30))
    assert ("COVERAGE", "WARNING") in run(series(MONDAY, 10), expected_period=period)
    assert ("COVERAGE", "ERROR") in run([])


# --- générateur simulé --------------------------------------------------------------------------------------------

PARAMS = SimulationParameters(
    symbol="SIMXAU",
    timeframe="M1",
    start=datetime(2025, 1, 10, 20, 0, tzinfo=UTC),
    bars=300,
    initial_price=Decimal("2000"),
    digits=2,
    spread_points=25,
    regimes=(
        VolatilityRegime(label="calm", annual_volatility=0.08, mean_duration_bars=50),
        VolatilityRegime(label="storm", annual_volatility=0.6, mean_duration_bars=50),
    ),
)


def test_generator_is_deterministic_and_seed_dependent() -> None:
    first = generate_bars(PARAMS, seed=7)
    assert first == generate_bars(PARAMS, seed=7)
    assert first != generate_bars(PARAMS, seed=8)
    assert all(b.data_origin is DataOrigin.SIMULATED and b.account_ref == "sim-lab" for b in first)
    assert all(b.low <= min(b.open, b.close) and b.high >= max(b.open, b.close) for b in first)


def test_generator_respects_weekend_closure() -> None:
    bars = generate_bars(PARAMS, seed=7)
    friday_close = datetime(2025, 1, 10, 21, 0, tzinfo=UTC)
    sunday_open = datetime(2025, 1, 12, 21, 0, tzinfo=UTC)
    assert not [b for b in bars if friday_close <= b.open_time_utc < sunday_open]
    assert bars[60].open_time_utc == sunday_open


def test_generator_never_poses_as_an_account() -> None:
    with pytest.raises(LabDataError, match="sim-"):
        generate_bars(PARAMS, seed=7, account_ref="xm-demo-a")


def test_simulated_dataset_is_registered_reproducibly(tmp_path: Path) -> None:
    options: dict[str, Any] = {
        "seed": 42,
        "dataset_id": "sim-regimes",
        "version": "1.0.0",
        "title": "Régimes simulés",
        "clock": FixedClock(NOW),
    }
    first, report = generate_simulated(DatasetCatalog(tmp_path / "a"), PARAMS, **options)
    second, _ = generate_simulated(DatasetCatalog(tmp_path / "b"), PARAMS, **options)
    assert first.content_sha256 == second.content_sha256
    assert first.data_origin is DataOrigin.SIMULATED
    assert first.generator is not None and first.generator.seed == 42
    assert first.price_source == "sim-regime-gbm-bars-seed-42"
    assert first.licence is None
    assert report.verdict in ("PASS", "WARN")
