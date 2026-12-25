"""Chemin d'import des fichiers HISTO-XM (``import_histo_xm``) : manifeste lu par liste blanche, empreintes,
origine prise dans le manifeste et jamais en paramètre, étiquettes du collecteur, convention horaire déclarée, licence
du propriétaire exigée. Les manifestes de ces tests sont ``SIMULATED`` et toutes les données sont fictives."""

from __future__ import annotations

import hashlib
import inspect
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from tests.h1_fictitious import new_york_server_ticks
from tests.lab_backtest_support import dataset_ref
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import DatasetLicence
from traderia.core.ports import FixedClock
from traderia.lab.data import DatasetCatalog, IntegrityError, LabDataError, TimeBasis
from traderia.lab.data.catalog import _HISTO_CHECKED_SINCE
from traderia.lab.data.external import MANIFEST_NAME, histo_xm, import_histo_xm
from traderia.lab.data.external.h1 import GapWeek, H1Result, H1Verdict
from traderia.lab.data.external.histo_xm import ADAPTER_VERSION

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
SERVER = TimeBasis("SERVER_NY_OFFSET", 7)
HEADER = "datetime,open,high,low,close,tick_volume,spread,real_volume"


def licence(**changes: Any) -> DatasetLicence:
    base: dict[str, Any] = {
        "licence": "données fictives de test",
        "evidence": "tests/unit/test_lab_histo_xm_import.py",
        "checked_at": NOW,
        "checked_by": "OWNER",
        "research_use": True,
        "storage": True,
    }
    return DatasetLicence.model_validate({**base, **changes})


def server_lines(start: datetime, count: int, *, flat_from: int | None = None) -> list[str]:
    """Barres M15 fictives à l'heure du serveur ; à partir de ``flat_from``, barres plates à volume nul."""
    lines = []
    close = 1.03005
    for index in range(count):
        moment = start + timedelta(minutes=15 * index)
        if flat_from is not None and index >= flat_from:
            o = h = low = c = close
            volume = 0
        else:
            o = 1.03 + 0.0001 * (index % 7)
            c = o + 0.00005
            h, low, volume = c + 0.00003, o - 0.00003, 10 + index % 5
        close = c
        lines.append(f"{moment:%Y-%m-%d %H:%M:%S},{o:.5f},{h:.5f},{low:.5f},{c:.5f},{volume},12,0")
    return lines


def _call_at(server: datetime) -> list[int]:
    """Fenêtre d'un appel du poste, en millisecondes UTC, à cette heure du serveur."""
    moment = SERVER.to_utc(server)
    assert moment is not None  # cette heure du serveur existe
    call = int(moment.timestamp() * 1000)
    return [call, call + 250]


def _call_window(last_line: str) -> list[int]:
    """Appel 22 min après l'ouverture de la dernière barre : en séance, barre fermée et récente."""
    return _call_at(datetime.fromisoformat(last_line.split(",", maxsplit=1)[0]) + timedelta(minutes=22))


def write_histo(directory: Path, lines: list[str], **changes: Any) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    data = directory / f"{changes.get('symbol', 'EURUSD')}_M15.csv"
    data.write_text("\n".join([HEADER, *lines]) + "\n", encoding="utf-8")
    entry: dict[str, Any] = {
        "timeframe": "M15",
        "path": data.name,
        "sha256": hashlib.sha256(data.read_bytes()).hexdigest(),
        "requested": 100000,
        "returned": len(lines),
        "first_bar": lines[0].split(",")[0],
        "last_bar": lines[-1].split(",")[0],
        "window_ms": _call_window(lines[-1]),
    }
    entry.update(changes.pop("entry", {}))
    manifest: dict[str, Any] = {
        "manifest_version": "2",
        "module": "traderia.mt5.histo_launch",
        "module_version": "1.0.0",
        "data_origin": "SIMULATED",
        "symbol": "EURUSD",
        "digits": 5,
        "result": "OK",
        "account_ref": "sim-histo",
        "price_source": "sim-histo",
        "forming_bar_excluded": True,
        "server_utc_offset_seconds": 7200,
        "server_offset_measured_at": "2026-12-21T10:00:00Z",
        "quote_time_server": 1_797_854_400,  # 2026-12-21 12:00:00, heure du serveur
        "quote_window_ms": [1_797_847_200_000, 1_797_847_200_250],  # 10:00:00 UTC
        "files": [entry],
    }
    manifest.update(changes)
    (directory / MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")
    return directory


def import_sample(catalog: DatasetCatalog, directory: Path, **changes: Any) -> Any:
    options: dict[str, Any] = {
        "dataset_id": "histo-test-m15",
        "version": "1.0.0",
        "title": "Barres M15 fictives d'un collecteur simulé",
        "timeframe": "M15",
        "time_basis": SERVER,
        "licence": licence(),
        "clock": FixedClock(NOW),
    }
    options.update(changes)
    return import_histo_xm(catalog, directory, **options)


MONDAY = datetime(2025, 1, 6, 0, 0)  # noqa: DTZ001 - heure du serveur, sans fuseau


def test_the_origin_comes_from_the_manifest_never_from_a_parameter(tmp_path: Path) -> None:
    parameters = inspect.signature(import_histo_xm).parameters
    assert not {"data_origin", "account_ref", "price_source"} & set(parameters)  # le collecteur les donne
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 40))
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, report = import_sample(catalog, directory)
    assert descriptor.data_origin is DataOrigin.SIMULATED
    assert report.data_origin is DataOrigin.SIMULATED
    assert descriptor.adapter == "histo-xm-csv"
    assert descriptor.account_ref == "sim-histo" and descriptor.price_source == "sim-histo"
    assert descriptor.period_start == datetime(2025, 1, 5, 22, 0, tzinfo=UTC)  # convention déclarée appliquée
    assert "New York +7" in descriptor.time_basis
    assert "7200" in descriptor.notes and "2026-12-21" in descriptor.notes  # écart mesuré par D12, conservé
    assert descriptor.licence is not None and descriptor.licence.checked_by == "OWNER"
    assert {f.path for f in descriptor.source_files} == {"EURUSD_M15.csv", MANIFEST_NAME}
    assert catalog.verify("histo-test-m15", "1.0.0") == []


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"extra": 1}, "clé"),
        ({"entry": {"extra": 1}}, "clé"),
        ({"result": "FAILED"}, "result"),
        ({"data_origin": None}, "origine"),
        ({"data_origin": "EXTERNAL_HISTORICAL"}, "origine"),
        ({"symbol": "GBPUSD"}, "symbole"),
        ({"entry": {"timeframe": "H1"}}, "M15"),
        ({"forming_bar_excluded": False}, "formation"),
        ({"server_utc_offset_seconds": None}, "D12"),
        ({"account_ref": "xm-demo-a"}, "sim-"),  # étiquette XM sur un manifeste simulé
        ({"price_source": "xm-demo"}, "sim-"),
        ({"account_ref": "ext-histo"}, "sim-"),
    ],
)
def test_the_manifest_is_read_by_whitelist(tmp_path: Path, changes: dict[str, Any], message: str) -> None:
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 8), **changes)
    with pytest.raises(LabDataError, match=message):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory)
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


def test_files_must_match_the_manifest_exactly(tmp_path: Path) -> None:
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 8))
    (directory / "EURUSD_H1.csv").write_text(HEADER + "\n", encoding="utf-8")
    with pytest.raises(LabDataError, match=r"EURUSD_H1\.csv"):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory)
    (directory / "EURUSD_H1.csv").unlink()
    (directory / "EURUSD_M15.csv").unlink()
    with pytest.raises(LabDataError, match=r"EURUSD_M15\.csv"):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory)


def test_a_changed_file_refuses_the_import_and_leaves_nothing(tmp_path: Path) -> None:
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 8), entry={"sha256": "0" * 64})
    with pytest.raises(IntegrityError, match=r"EURUSD_M15\.csv"):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory)
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"time_basis": None}, "convention horaire"),
        ({"licence": licence(checked_by="LAB_AGENT")}, "propriétaire"),
        ({"licence": licence(storage=False)}, "conservation"),
    ],
)
def test_time_convention_and_licence_are_required(tmp_path: Path, changes: dict[str, Any], message: str) -> None:
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 8))
    with pytest.raises(LabDataError, match=message):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory, **changes)
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


def test_closure_bars_are_reported_never_removed(tmp_path: Path) -> None:
    friday_evening = datetime(2025, 1, 10, 20, 0)  # noqa: DTZ001 - heure du serveur : vendredi 18:00 UTC
    lines = server_lines(MONDAY, 4 * 24 * 4) + server_lines(friday_evening, 30 * 4, flat_from=2)
    directory = write_histo(tmp_path / "histo", lines)
    descriptor, report = import_sample(DatasetCatalog(tmp_path / "catalog"), directory)
    assert descriptor.row_count == len(lines)
    assert "OUT_OF_SESSION" in {f.check for f in report.findings}


@pytest.mark.parametrize(
    ("account_ref", "price_source"),
    [
        ("sim-histo", "sim-histo"),
        ("sim-histo", "xm-demo-a-bid"),  # étiquettes du compte de démo A
        ("xm-demo-a", "sim-histo"),
    ],
)
def test_an_xm_demo_manifest_with_simulated_labels_is_refused(
    tmp_path: Path, account_ref: str, price_source: str
) -> None:
    directory = write_histo(
        tmp_path / "histo",
        server_lines(MONDAY, 8),
        data_origin="XM_DEMO",
        symbol="EURUSD#",
        account_ref=account_ref,
        price_source=price_source,
    )
    with pytest.raises(LabDataError, match="xm-demo"):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory)
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


# Garde H1 (fiche HISTO-XM v2.1, § 5) : un manifeste XM_DEMO n'est importé que si ses barres M15 prouvent la base
# « New York + 7 h » ; l'écart mesuré par D12 doit égaler celui de la base déclarée à la date de la mesure.

XM_DEMO_LABELS: dict[str, Any] = {
    "data_origin": "XM_DEMO",
    "symbol": "EURUSD#",  # nom déclaré pour ce compte dans config/demo/symbols.yaml
    "account_ref": "xm-demo-a",
    "price_source": "xm-demo-a-bid",
}
H1_PREFIX = "Base horaire prouvée (H1, preuve 1, règle 2.0.0) : "


def week_lines(
    first_monday: datetime, last_friday: datetime, *, earlier: frozenset[datetime] = frozenset()
) -> list[str]:
    """Barres M15 fictives, du lundi 00:00 au vendredi 23:45, heure d'un serveur New York + 7 h, puis le lundi qui suit
    de 00:00 à 09:45 : sans lui la dernière barre serait un vendredi à 23:45 et aucun appel ne serait en séance. Pour
    les semaines dont le dimanche est dans ``earlier``, la session est avancée d'une heure (du dimanche 23:00 au
    vendredi 22:45) : c'est ce que montrerait un serveur à l'heure d'Europe de l'Est pendant une semaine d'écart."""
    lines: list[str] = []
    day, index = first_monday, 0
    while day <= last_friday + timedelta(days=3):
        if day.weekday() < 5:
            sunday = day - timedelta(days=day.weekday() + 1)
            shift = timedelta(hours=1) if sunday in earlier else timedelta(0)
            for slot in range(96 if day <= last_friday else 40):
                moment = day + timedelta(minutes=15 * slot) - shift
                o = 1.03 + 0.0001 * (index % 7)
                c = o + 0.00005
                ticks = new_york_server_ticks(moment)  # le contrôle d'activité de H1 2.0.0 lit ce nombre
                prices = f"{o:.5f},{c + 0.00003:.5f},{o - 0.00003:.5f},{c:.5f}"
                lines.append(f"{moment:%Y-%m-%d %H:%M:%S},{prices},{ticks},12,0")
                index += 1
        day += timedelta(days=1)
    return lines


# Du lundi 26/02/2024 au vendredi 08/11/2024 : semaines d'écart des 10, 17 et 24/03 et du 27/10/2024.
YEAR_2024 = (datetime(2024, 2, 26), datetime(2024, 11, 8))  # noqa: DTZ001 - heure du serveur, sans fuseau
GAP_WEEKS_2024 = frozenset(
    datetime(2024, month, day)  # noqa: DTZ001 - heure du serveur, sans fuseau
    for month, day in ((3, 10), (3, 17), (3, 24), (10, 27))
)


def test_an_xm_demo_import_is_proved_by_its_own_bars(tmp_path: Path) -> None:
    directory = write_histo(tmp_path / "histo", week_lines(*YEAR_2024), **XM_DEMO_LABELS)
    descriptor, report = import_sample(DatasetCatalog(tmp_path / "catalog"), directory, title="Barres M15 fictives")
    assert descriptor.data_origin is DataOrigin.XM_DEMO and report.data_origin is DataOrigin.XM_DEMO
    assert (descriptor.account_ref, descriptor.price_source) == ("xm-demo-a", "xm-demo-a-bid")
    assert H1_PREFIX in descriptor.notes
    for week in ("2024-03-10", "2024-03-17", "2024-03-24", "2024-10-27"):
        assert week in descriptor.notes


@pytest.mark.parametrize(
    "lines",
    [
        pytest.param(week_lines(*YEAR_2024, earlier=GAP_WEEKS_2024), id="eastern-europe-server"),
        pytest.param(server_lines(MONDAY, 40), id="too-short-to-prove"),
    ],
)
def test_an_xm_demo_manifest_can_never_skip_the_h1_proof(tmp_path: Path, lines: list[str]) -> None:
    directory = write_histo(tmp_path / "histo", lines, **XM_DEMO_LABELS)
    with pytest.raises(LabDataError, match=r"base horaire non prouvée \(H1\)"):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory, title="Barres M15 fictives")
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


def test_the_refusal_names_the_first_faulty_week(tmp_path: Path) -> None:
    directory = write_histo(tmp_path / "histo", week_lines(*YEAR_2024, earlier=GAP_WEEKS_2024), **XM_DEMO_LABELS)
    with pytest.raises(LabDataError, match=r"semaine du 2024-03-10.*fautes au total"):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory, title="Barres M15 fictives")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"server_utc_offset_seconds": 10800}, "convention horaire"),  # décembre : New York + 7 attend 7200 s
        ({"server_offset_measured_at": "2026-10-30T10:00:00Z", "server_utc_offset_seconds": 10800}, "fenêtre"),
        ({"server_offset_measured_at": "hier"}, "D12"),
    ],
)
def test_the_declared_basis_must_match_the_measured_offset(
    tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 8), **changes)
    with pytest.raises(LabDataError, match=message):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory)
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


def test_an_xm_demo_import_needs_the_new_york_plus_seven_basis(tmp_path: Path) -> None:
    labels = {**XM_DEMO_LABELS, "server_utc_offset_seconds": 3600}  # cohérent avec New York + 6 en décembre
    directory = write_histo(tmp_path / "histo", week_lines(*YEAR_2024), **labels)
    with pytest.raises(LabDataError, match=r"New York \+ 7"):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory, time_basis=TimeBasis("SERVER_NY_OFFSET", 6))
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


def test_a_manifest_without_m15_is_refused(tmp_path: Path) -> None:
    directory = write_histo(
        tmp_path / "histo", server_lines(MONDAY, 8), entry={"timeframe": "M1", "path": "EURUSD_M1.csv"}
    )
    (directory / "EURUSD_M15.csv").rename(directory / "EURUSD_M1.csv")
    with pytest.raises(LabDataError, match="preuve H1 définie sur M15"):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory, timeframe="M1")
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


def test_a_simulated_import_says_its_basis_is_not_proved(tmp_path: Path) -> None:
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 40))
    descriptor, _ = import_sample(DatasetCatalog(tmp_path / "catalog"), directory)
    assert "Base horaire non prouvée (jeu simulé, jamais une mesure)" in descriptor.notes
    assert H1_PREFIX not in descriptor.notes


def test_a_summer_measurement_of_the_same_basis_is_accepted(tmp_path: Path) -> None:
    """New York + 7 en juillet attend 10800 s : un écart juste d'une autre saison n'est jamais refusé à tort."""
    summer = {"server_offset_measured_at": "2026-07-15T10:00:00Z", "server_utc_offset_seconds": 10800}
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 40), **summer)
    descriptor, _ = import_sample(DatasetCatalog(tmp_path / "catalog"), directory)
    assert "10800" in descriptor.notes and "2026-07-15" in descriptor.notes


def test_a_hand_exported_xm_csv_without_manifest_is_refused(tmp_path: Path) -> None:
    """Décision IMPORT-Q1 du propriétaire : aucun CSV exporté à la main sans manifeste n'est importé."""
    directory = tmp_path / "export"
    directory.mkdir()
    (directory / "EURUSD_M15.csv").write_text("\n".join([HEADER, *server_lines(MONDAY, 40)]) + "\n", encoding="utf-8")
    with pytest.raises(LabDataError, match=f"{MANIFEST_NAME} absent"):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory)
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


SERVER_TIMES = "server_times/EURUSD_M15.parquet"
XM_SERVER_TIMES = "server_times/EURUSD#_M15.parquet"


def server_times(catalog: DatasetCatalog, path: str = SERVER_TIMES) -> Path:
    """Fichier compagnon des heures brutes, hors de ``data/``, listé dans ``companion_files`` (ADR 0053)."""
    return catalog.version_dir("histo-test-m15", "1.0.0") / path


@pytest.mark.parametrize(
    ("lines", "labels", "path"),
    [
        pytest.param(week_lines(*YEAR_2024), XM_DEMO_LABELS, XM_SERVER_TIMES, id="xm-demo-proved"),
        pytest.param(server_lines(MONDAY, 40), {}, SERVER_TIMES, id="simulated"),
    ],
)
def test_raw_server_times_are_kept_beside_utc(
    tmp_path: Path, lines: list[str], labels: dict[str, str], path: str
) -> None:
    """Chaque barre gardée retrouve l'heure brute du serveur, texte lu tel quel, à côté de son heure UTC."""
    catalog = DatasetCatalog(tmp_path / "catalog")
    import_sample(catalog, write_histo(tmp_path / "histo", lines, **labels), title="Barres M15 fictives")
    table = pq.read_table(server_times(catalog, path))
    assert table.column_names == ["open_time_utc", "server_time_raw"]
    kept = dict(
        zip(table.column("server_time_raw").to_pylist(), table.column("open_time_utc").to_pylist(), strict=True)
    )
    expected = {line.split(",")[0]: SERVER.to_utc(datetime.fromisoformat(line.split(",")[0])) for line in lines}
    assert kept == expected


def test_the_descriptor_carries_the_server_times_fingerprint(tmp_path: Path) -> None:
    """ADR 0053 : le compagnon est listé dans ``companion_files`` (chemin, empreinte et taille), hors de ``files``, et
    ``catalog.verify`` le contrôle ; ses notes ne gardent plus l'empreinte."""
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, _ = import_sample(catalog, write_histo(tmp_path / "histo", server_lines(MONDAY, 40)))
    path = server_times(catalog)
    assert SERVER_TIMES not in {item.path for item in descriptor.files}
    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    (companion,) = descriptor.companion_files
    assert (companion.path, companion.sha256, companion.size_bytes) == (SERVER_TIMES, sha256, path.stat().st_size)
    assert catalog.verify("histo-test-m15", "1.0.0") == []


def test_server_times_follow_the_kept_bars_after_deduplication(tmp_path: Path) -> None:
    lines = server_lines(MONDAY, 40)
    directory = write_histo(tmp_path / "histo", [*lines[:10], lines[5], lines[7], *lines[10:]])
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, _ = import_sample(catalog, directory)
    table = pq.read_table(server_times(catalog))
    assert table.num_rows == descriptor.row_count == 40
    store = catalog.market_store("histo-test-m15", "1.0.0", FixedClock(NOW))
    bars = store.as_of("bars", NOW, origins=[DataOrigin.SIMULATED], symbol="EURUSD")
    assert sorted(table.column("open_time_utc").to_pylist()) == sorted(bars.column("open_time_utc").to_pylist())


def test_the_market_store_only_returns_bars_beside_the_server_times(tmp_path: Path) -> None:
    catalog = DatasetCatalog(tmp_path / "catalog")
    import_sample(catalog, write_histo(tmp_path / "histo", server_lines(MONDAY, 40)))
    assert server_times(catalog).is_file()
    store = catalog.market_store("histo-test-m15", "1.0.0", FixedClock(NOW))
    bars = store.as_of("bars", NOW, origins=[DataOrigin.SIMULATED], symbol="EURUSD")
    assert bars.num_rows == 40
    assert "server_time_raw" not in bars.column_names


NOTES_LIMIT = 4000  # LongText du contrat DatasetDescriptor


def test_the_notes_of_a_proved_import_stay_under_the_limit(tmp_path: Path) -> None:
    """Cas le plus long des fixtures : XM_DEMO prouvé, toutes ses notes (base, D12, preuve H1, heures brutes)."""
    directory = write_histo(tmp_path / "histo", week_lines(*YEAR_2024), **XM_DEMO_LABELS)
    descriptor, _ = import_sample(DatasetCatalog(tmp_path / "catalog"), directory, title="Barres M15 fictives")
    assert H1_PREFIX in descriptor.notes and XM_SERVER_TIMES in descriptor.notes
    # La marge est courte pour ce jeu : une année prouvée de plus, la base Europe de l'Est, des semaines trouées à
    # nommer ou une phrase de note plus longue la dépassent. Au-delà de NOTES_LIMIT, l'import refuse (erreur typée)
    # et rien n'est importé : voir l'essai suivant.
    assert len(descriptor.notes) <= NOTES_LIMIT - 2500  # marge : environ 110 caractères par année prouvée


def test_notes_over_the_limit_give_a_typed_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Un historique assez long pour dépasser la limite est refusé par une erreur typée qui le dit, jamais par une
    ``ValidationError`` ; rien n'est enregistré."""
    weeks = tuple(GapWeek(date(1900 + year, 3, 10), "SPRING") for year in range(200))
    long_proof = H1Result(faults=(), concordant=weeks, open_checked_weeks=9999)
    monkeypatch.setattr(histo_xm, "decide", lambda times, declared: H1Verdict(long_proof, None))
    directory = write_histo(tmp_path / "histo", week_lines(*YEAR_2024), **XM_DEMO_LABELS)
    with pytest.raises(LabDataError, match=r"notes du descripteur trop longues : \d+ caractères, 4000 au plus"):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory, title="Barres M15 fictives")
    dataset_dir = tmp_path / "catalog" / "histo-test-m15"
    assert not (dataset_dir / "1.0.0").exists()
    assert not dataset_dir.exists() or not any(dataset_dir.iterdir())
    assert not DatasetCatalog(tmp_path / "catalog").exists("histo-test-m15", "1.0.0")


# Contrôles d'import C1 à C7 (conception v1.2) : de bout en bout, avant toute écriture au catalogue.

LAST_OPEN = datetime.fromisoformat("2024-11-11 09:45:00")  # dernière barre de ``week_lines(*YEAR_2024)``


def _xm(directory: Path, lines: list[str] | None = None, **changes: Any) -> Path:
    return write_histo(directory, lines or week_lines(*YEAR_2024), **{**XM_DEMO_LABELS, **changes})


def _refused_by(tmp_path: Path, directory: Path, code: str, **options: Any) -> str:
    catalog = DatasetCatalog(tmp_path / "catalog")
    with pytest.raises(LabDataError, match=f"contrôle d'import {code} : ") as raised:
        import_sample(catalog, directory, title="Barres M15 fictives", **options)
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()  # rien d'écrit
    return str(raised.value)


def _add_minutes(directory: Path, first: datetime) -> None:
    """Ajoute au dossier un fichier M1 de 30 barres depuis ``first``, lu au même appel que le fichier M15."""
    manifest = json.loads((directory / MANIFEST_NAME).read_text(encoding="utf-8"))
    rows = [
        f"{first + timedelta(minutes=index):%Y-%m-%d %H:%M:%S},1.03000,1.03008,1.02997,1.03005,10,12,0"
        for index in range(30)
    ]
    data = directory / f"{manifest['symbol']}_M1.csv"
    data.write_text("\n".join([HEADER, *rows]) + "\n", encoding="utf-8")
    manifest["files"].append(
        {
            "timeframe": "M1",
            "path": data.name,
            "sha256": hashlib.sha256(data.read_bytes()).hexdigest(),
            "requested": 100000,
            "returned": len(rows),
            "first_bar": rows[0].split(",")[0],
            "last_bar": rows[-1].split(",")[0],
            "window_ms": _call_at(LAST_OPEN + timedelta(minutes=22)),
        }
    )
    (directory / MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")


@pytest.mark.parametrize(
    ("code", "changes"),
    [
        pytest.param("C1", {"price_source": "xm-demo-a-ask"}, id="C1-price-source"),
        pytest.param("C2", {"entry": {"first_bar": "2024-02-26 00:15:00"}}, id="C2-first-bar"),
        pytest.param(
            "C3",
            {"entry": {"window_ms": _call_at(datetime.fromisoformat("2024-11-16 10:00:00"))}},
            id="C3-saturday-call",
        ),
        pytest.param("C4", {"entry": {"window_ms": _call_at(LAST_OPEN + timedelta(minutes=10))}}, id="C4-open-bar"),
        pytest.param("C5", {"entry": {"window_ms": _call_at(LAST_OPEN + timedelta(minutes=60))}}, id="C5-stale-bar"),
        pytest.param("C7", {"quote_time_server": 1_797_854_400 + 3600}, id="C7-quote-after-the-call"),
    ],
)
def test_a_faulty_reading_is_refused_and_nothing_is_written(tmp_path: Path, code: str, changes: dict[str, Any]) -> None:
    _refused_by(tmp_path, _xm(tmp_path / "histo", **changes), code)


def test_weeks_that_open_late_are_refused_with_their_count(tmp_path: Path) -> None:
    """Cinq lundis sans leur barre de 00:00, hors semaines d'écart : la preuve H1 les admet, C6 non."""
    late = {f"2024-04-{day:02d} 00:00:00" for day in (1, 8, 15, 22, 29)}
    lines = [line for line in week_lines(*YEAR_2024) if line.split(",")[0] not in late]
    assert "5 semaine(s) sur" in _refused_by(tmp_path, _xm(tmp_path / "histo", lines), "C6")


@pytest.mark.parametrize(
    ("first_minute", "m15_call", "unit"),
    [
        pytest.param("2024-11-08 09:00:00", 22, "M1", id="stale-M1"),
        pytest.param("2024-11-11 09:31:00", 60, "M15", id="stale-M15"),
    ],
)
def test_an_import_of_the_minutes_judges_both_files(
    tmp_path: Path, first_minute: str, m15_call: int, unit: str
) -> None:
    directory = _xm(tmp_path / "histo", entry={"window_ms": _call_at(LAST_OPEN + timedelta(minutes=m15_call))})
    _add_minutes(directory, datetime.fromisoformat(first_minute))
    assert f"dernière barre {unit} " in _refused_by(tmp_path, directory, "C5", timeframe="M1")


def test_a_file_that_is_not_imported_is_not_judged(tmp_path: Path) -> None:
    directory = _xm(tmp_path / "histo")
    _add_minutes(directory, datetime.fromisoformat("2024-11-08 09:00:00"))  # M1 arrêté trois jours plus tôt
    descriptor, _ = import_sample(DatasetCatalog(tmp_path / "catalog"), directory, title="Barres M15 fictives")
    assert "sur M15." in descriptor.notes


def test_a_coherent_reading_is_admitted_and_says_what_was_checked(tmp_path: Path) -> None:
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, _ = import_sample(catalog, _xm(tmp_path / "histo"), title="Barres M15 fictives")
    assert descriptor.adapter_version == ADAPTER_VERSION
    for said in (
        "Contrôles d'import C1 à C7 passés",
        "sur M15.",
        "C6, sur M15",
        "C7 : heure de cotation dans la fenêtre",
    ):
        assert said in descriptor.notes
    assert catalog.require_quality(dataset_ref(descriptor)).dataset_id == descriptor.dataset_id


def test_the_checks_come_before_the_catalogue_prepares_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_: object) -> None:
        raise AssertionError("le catalogue ne doit rien préparer")

    monkeypatch.setattr(DatasetCatalog, "prepare", never)
    _refused_by(tmp_path, _xm(tmp_path / "histo", price_source="xm-demo-a-ask"), "C1")


def test_a_simulated_dataset_is_not_checked_and_says_so(tmp_path: Path) -> None:
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 40), entry={"window_ms": [1000, 1250]})
    descriptor, _ = import_sample(DatasetCatalog(tmp_path / "catalog"), directory)
    assert "Contrôles d'import C1 à C7 non appliqués : jeu simulé." in descriptor.notes


def test_every_dataset_the_adapter_writes_is_open_to_reading() -> None:
    """La version écrite n'est jamais de celles que le catalogue refuse de relire."""
    assert tuple(int(part) for part in ADAPTER_VERSION.split(".")) >= _HISTO_CHECKED_SINCE
