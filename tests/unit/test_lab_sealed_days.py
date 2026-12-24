"""Jours scellés : aucune recherche sur des données de marché après le 2026-06-24 à 00:00 UTC, ni au registre, ni à la
lecture des prix, ni au catalogue. Barres et étiquettes fictives, fabriquées ici ; aucune donnée réelle."""

from __future__ import annotations

import ast
import dataclasses
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from typer.testing import CliRunner

from tests.lab_backtest_support import bar, repository_root
from tests.unit.test_cli_lab_import_histo_xm import arguments, licence_file
from tests.unit.test_lab_backtest_runner import Lab
from tests.unit.test_lab_histo_xm_import import XM_DEMO_LABELS, week_lines, write_histo
from tests.unit.test_lab_xm_snapshot import bar as minute_bar
from tests.unit.test_lab_xm_snapshot import simulation_store
from traderia.cli.app import app
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.enums import XM_ORIGINS
from traderia.core.contracts.lab import DatasetLicence, DatasetRef
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.lab import research_period
from traderia.lab.backtest import BacktestError, BacktestRequest, WalkForwardRequest, launch
from traderia.lab.backtest.feed import dataset_open_times, load_dataset_bars
from traderia.lab.backtest.launch import REFUSED, launch_backtest, walk_forward_refusal
from traderia.lab.data import (
    CsvSource,
    DatasetCatalog,
    LabDataError,
    TimeBasis,
    generate_simulated,
    import_mt5_csv,
    xm_snapshot,
)
from traderia.lab.data.simulated import SimulationParameters, VolatilityRegime
from traderia.lab.registry import DataExposure, EquivalenceIndex, ExposureRefusedError, check_exposure
from traderia.lab.registry.exposure import InstrumentEquivalence
from traderia.lab.registry.sealed_segment import weekdays_within
from traderia.lab.validation import WalkForwardScheme, load_validation_config

pytestmark = pytest.mark.unit

SRC = Path(__file__).resolve().parents[2] / "src" / "traderia"
LIMIT = datetime(2026, 6, 24, tzinfo=UTC)
SECOND = timedelta(seconds=1)
DAY = timedelta(days=1)
MARKET = [origin for origin in DataOrigin if origin is not DataOrigin.SIMULATED]
NOW = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)


# --- dates décidées ---------------------------------------------------------------------------------------------------


def test_the_dates_are_the_decided_ones_and_are_written_once() -> None:
    first, last = research_period.FIRST_SEALED
    assert datetime(2026, 5, 25, tzinfo=UTC) == research_period.RESEARCH_START
    assert research_period.RESEARCH_END == LIMIT
    assert (first, last) == (datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 12, 23, tzinfo=UTC))
    assert datetime(2027, 1, 1, tzinfo=UTC) == research_period.SECOND_SEALED_START
    assert weekdays_within(research_period.RESEARCH_START, LIMIT) == 22
    assert weekdays_within(LIMIT, first) == 5
    assert weekdays_within(first, last) == 125


@pytest.mark.parametrize("origin", MARKET)
@pytest.mark.parametrize(
    ("start", "end", "refused"),
    [
        (datetime(2026, 5, 25, tzinfo=UTC), LIMIT, None),
        (datetime(2026, 5, 25, tzinfo=UTC), LIMIT + SECOND, "SEALED_DAYS"),
        (datetime(2026, 5, 25, tzinfo=UTC), datetime(2026, 7, 2, tzinfo=UTC), "SEALED_DAYS"),  # un seul jour scellé
        (datetime(2027, 1, 4, tzinfo=UTC), datetime(2027, 2, 1, tzinfo=UTC), "SEALED_DAYS"),
        (datetime(2026, 5, 25, tzinfo=UTC) - SECOND, LIMIT, "CLOSED_PERIOD"),
        (datetime(2023, 1, 2, tzinfo=UTC), datetime(2024, 12, 31, tzinfo=UTC), "CLOSED_PERIOD"),  # réservée
    ],
)
def test_a_launch_reads_the_open_period_only(
    origin: DataOrigin, start: datetime, end: datetime, refused: str | None
) -> None:
    assert research_period.period_refusal((origin,), start, end) == refused
    assert research_period.period_refusal((DataOrigin.SIMULATED, origin), start, end) == refused  # la plus exigeante
    assert research_period.period_refusal((DataOrigin.SIMULATED,), start, end) is None


# --- lancements -------------------------------------------------------------------------------------------------------


def market_request(lab: Lab, start: datetime, end: datetime, origin: DataOrigin, **changes: Any) -> BacktestRequest:
    """Exploration étiquetée marché, qui lit ``[start, end)`` et déclare un segment scellé jusqu'au 2026-12-23."""
    split = lab.spec().split
    assert split is not None
    period = {"start": start, "train_end": start + (end - start) / 2, "validation_end": end}
    moved = split.model_copy(update={**period, "end": max(end + DAY, datetime(2026, 12, 23, tzinfo=UTC))})
    spec = lab.spec().model_copy(update={"split": moved, "data_origins": (origin,)})
    return lab.request(spec, **changes)


def launched(lab: Lab, request: BacktestRequest, output: Path) -> tuple[int, str]:
    lines: list[str] = []
    code = launch_backtest(
        request,
        recorder=lab.recorder,
        catalog=lab.catalog,
        clock=lab.clock,
        repository=repository_root(),
        output=output,
        say=lines.append,
    )
    return code, "\n".join(lines)


START = research_period.RESEARCH_START


@pytest.mark.parametrize("origin", MARKET)
@pytest.mark.parametrize("end", [LIMIT + SECOND, LIMIT + DAY, datetime(2026, 7, 2, tzinfo=UTC)])
def test_a_launch_that_reads_a_sealed_day_leaves_no_trace(tmp_path: Path, origin: DataOrigin, end: datetime) -> None:
    lab, output = Lab(tmp_path / "labo"), tmp_path / "sortie"
    code, screen = launched(lab, market_request(lab, START, end, origin), output)
    assert code == REFUSED and screen.startswith("Refus SEALED_DAYS : jours scellés")
    assert lab.recorder.calls == [] and not output.exists()


def test_a_market_dataset_counts_even_under_a_simulated_experiment(tmp_path: Path) -> None:
    lab = Lab(tmp_path / "labo")
    late = market_request(lab, START, LIMIT + SECOND, DataOrigin.SIMULATED)
    market = late.spec.datasets[0].model_copy(update={"data_origin": DataOrigin.EXTERNAL_HISTORICAL})
    hidden = dataclasses.replace(late, spec=late.spec.model_copy(update={"datasets": (market,)}))
    assert launch._period_refusal(late) is None
    assert launch._period_refusal(hidden) == "SEALED_DAYS"


def test_the_open_period_with_a_declared_seal_is_not_a_sealed_day(tmp_path: Path) -> None:
    """À la limite, seul reste le refus de toute donnée de marché, tant que cette voie n'est pas ouverte."""
    lab = Lab(tmp_path / "labo")
    inside = market_request(lab, START, LIMIT, DataOrigin.EXTERNAL_HISTORICAL)
    code, screen = launched(lab, inside, tmp_path / "sortie")
    assert code == REFUSED and screen.startswith("Refus MARKET_DATA")
    assert launch._period_refusal(inside) is None
    early = market_request(lab, START - SECOND, LIMIT, DataOrigin.EXTERNAL_HISTORICAL)
    assert launch._period_refusal(early) == "CLOSED_PERIOD"


def test_the_closed_period_is_still_refused_the_day_market_data_are_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``MARKET_DATA`` cache ce refus aujourd'hui : une demande simulée, jugée hors période, l'atteint."""
    lab, output = Lab(tmp_path / "labo"), tmp_path / "sortie"
    monkeypatch.setattr(launch, "_period_refusal", lambda _: "CLOSED_PERIOD")
    code, screen = launched(lab, lab.request(), output)
    assert code == REFUSED and screen.startswith("Refus CLOSED_PERIOD : période fermée")
    assert lab.recorder.calls == [] and not output.exists()


@pytest.mark.parametrize(
    ("start", "end", "days", "refused"),
    [
        (START, LIMIT, (250, 60, 5), None),
        (START, LIMIT, (400, 90, 10), None),
        (START, LIMIT, (249, 60, 5), "WALK_FORWARD_SHORT"),
        (START, LIMIT, (250, 59, 5), "WALK_FORWARD_SHORT"),
        (START, LIMIT, (250, 60, 4), "WALK_FORWARD_SHORT"),
        (START, LIMIT + SECOND, (250, 60, 5), "SEALED_DAYS"),
        (START - SECOND, LIMIT, (250, 60, 5), "CLOSED_PERIOD"),
    ],
)
def test_a_walk_forward_keeps_the_period_and_the_protocol(
    tmp_path: Path, start: datetime, end: datetime, days: tuple[int, int, int], refused: str | None
) -> None:
    lab = Lab(tmp_path)
    protocol = load_validation_config().for_registration(NOW).thresholds.walk_forward
    train, test, embargo = days
    scheme = WalkForwardScheme(
        mode="ANCHORED", train_trading_days=train, test_trading_days=test, embargo_trading_days=embargo
    )
    request = WalkForwardRequest(market_request(lab, start, end, DataOrigin.EXTERNAL_HISTORICAL), scheme)
    assert walk_forward_refusal(request, protocol) == refused
    simulated = WalkForwardRequest(lab.request(), WalkForwardScheme("ANCHORED", 8, 5))
    assert walk_forward_refusal(simulated, protocol) is None


# --- registre ---------------------------------------------------------------------------------------------------------

INDEX = EquivalenceIndex(
    [
        InstrumentEquivalence.model_validate(
            {
                "price_source": "ext-broker-b",
                "symbol": "EURUSD",
                "revision": 1,
                "underlying": "fx:EUR/USD",
                "declared_by": "LAB_AGENT",
                "declared_at": NOW,
                "evidence_kind": "SYMBOL_SPEC",
                "evidence_ref": "ext-broker-b/EURUSD",
                "evidence_fields": {"currency_base": "EUR", "currency_profit": "USD"},
                "justification": "instrument fictif",
            }
        )
    ]
)


def exposure(end: datetime, **changes: Any) -> DataExposure:
    base: dict[str, Any] = {
        "exposure_id": uuid4(),
        "exposed_at": NOW,
        "role": "EXPLORATION",
        "experiment_id": uuid4(),
        "run_id": uuid4(),
        "instruments": ({"price_source": "ext-broker-b", "symbol": "EURUSD"},),
        "start": datetime(2026, 5, 25, tzinfo=UTC),
        "end": end,
        "data_origins": (DataOrigin.EXTERNAL_HISTORICAL,),
    }
    return DataExposure.model_validate({**base, **changes})


READINGS = [
    *((role, origin) for role in ("EXPLORATION", "SELECTION") for origin in MARKET),
    *(("PROSPECTIVE", origin) for origin in MARKET if origin in XM_ORIGINS),
]


@pytest.mark.parametrize(("role", "origin"), READINGS)
def test_the_registry_refuses_a_reading_past_the_limit(role: str, origin: DataOrigin) -> None:
    changes: dict[str, Any] = {"role": role, "data_origins": (origin,)}
    check_exposure(exposure(LIMIT, **changes), [], INDEX)
    for end in (LIMIT + SECOND, datetime(2027, 1, 15, tzinfo=UTC)):  # la période demandée compte, pas les barres
        with pytest.raises(ExposureRefusedError, match="jours scellés"):
            check_exposure(exposure(end, **changes), [], INDEX)


def test_an_accidental_view_and_a_costs_only_study_are_still_recorded() -> None:
    late = datetime(2027, 1, 15, tzinfo=UTC)
    seen = exposure(late, role="DECLARED", experiment_id=None, run_id=None, evidence="période vue par accident")
    check_exposure(seen, [], INDEX)
    check_exposure(exposure(late, scope="COSTS_ONLY", claim="TECHNICAL"), [], INDEX)
    with pytest.raises(ExposureRefusedError, match="SAME_MARKET"):  # la période déclarée vue n'est plus vierge
        check_exposure(exposure(late, role="CONFIRMATION"), [seen], INDEX)


def test_simulated_data_have_no_sealed_day() -> None:
    late = exposure(datetime(2027, 6, 1, tzinfo=UTC), data_origins=(DataOrigin.SIMULATED,), claim="SYNTHETIC")
    check_exposure(late, [], INDEX)


# --- lecture des prix -------------------------------------------------------------------------------------------------


class ReachedError(Exception):
    """Le catalogue a été consulté."""


class Untouched(DatasetCatalog):
    def get(self, dataset_id: str, version: str) -> Any:
        raise ReachedError(dataset_id)


def ref(origin: DataOrigin) -> DatasetRef:
    source = f"{origin.value.lower().replace('_', '-')}-fictif" if origin in XM_ORIGINS else "ext-broker-b"
    return DatasetRef(
        dataset_id="fictitious-fx",
        version="1.0.0",
        content_sha256="a" * 64,
        data_origin=origin,
        price_source=source,
        symbols=("EURUSD",),
    )


@pytest.mark.parametrize("origin", MARKET)
def test_prices_past_the_limit_are_refused_before_the_catalogue_is_touched(tmp_path: Path, origin: DataOrigin) -> None:
    catalog, clock, start = Untouched(tmp_path), FixedClock(NOW), LIMIT - DAY
    with pytest.raises(BacktestError, match="jours scellés"):
        load_dataset_bars(catalog, ref(origin), start=start, end=LIMIT + SECOND, clock=clock)
    with pytest.raises(ReachedError):  # témoin : à la limite, la lecture suit son cours
        load_dataset_bars(catalog, ref(origin), start=start, end=LIMIT, clock=clock)
    with pytest.raises(ReachedError):  # compter les jours d'un scellé ne lit aucun prix
        dataset_open_times(catalog, ref(origin), start=start, end=NOW, clock=clock, symbol="EURUSD")


# --- catalogue --------------------------------------------------------------------------------------------------------


def import_until(catalog: DatasetCatalog, directory: Path, end: datetime) -> Any:
    """Import d'un historique externe fictif en M15, dont la dernière barre finit à ``end``."""
    directory.mkdir()
    first = end.replace(tzinfo=None) - timedelta(hours=10)
    moments = [first + timedelta(minutes=15 * index) for index in range(40)]
    lines = [f"{moment:%Y-%m-%d %H:%M:%S},1.03000,1.03010,1.02990,1.03005,10,12" for moment in moments]
    path = directory / "EURUSD_m15.csv"
    path.write_text("\n".join(["datetime,open,high,low,close,volume,spread", *lines]) + "\n", encoding="utf-8")
    licence = DatasetLicence.model_validate(
        {
            "licence": "données fictives de test",
            "evidence": "tests/unit/test_lab_sealed_days.py",
            "checked_at": NOW,
            "checked_by": "OWNER",
            "research_use": True,
            "storage": True,
        }
    )
    return import_mt5_csv(
        catalog,
        [CsvSource(path, "EURUSD")],
        dataset_id="ext-test-m15",
        version="1.0.0",
        title="Barres M15 fictives",
        timeframe="M15",
        account_ref="ext-test",
        price_source="ext-broker-b",
        time_basis=TimeBasis("UTC"),
        licence=licence,
        source_ref="fichier fictif généré par le test",
        clock=FixedClock(NOW),
    )


def test_a_market_dataset_past_the_limit_never_enters_the_catalogue(tmp_path: Path) -> None:
    catalog = DatasetCatalog(tmp_path / "catalogue")
    with pytest.raises(LabDataError, match="jours scellés"):
        import_until(catalog, tmp_path / "tard", LIMIT + timedelta(minutes=15))
    assert catalog.entries() == []
    assert list((tmp_path / "catalogue").rglob("*.parquet")) == []  # aucune barre laissée derrière
    descriptor, _ = import_until(catalog, tmp_path / "limite", LIMIT)
    assert descriptor.period_end == LIMIT and len(catalog.entries()) == 1


def snapshot_until(catalog: DatasetCatalog, store: Path, end: datetime) -> None:
    """Instantané étiqueté compte de démo, d'un magasin fictif."""
    operational = xm_snapshot.ROOT_ORIGIN[EnvironmentKind.OPERATIONAL]
    xm_snapshot.snapshot_xm_demo(
        catalog,
        store,
        dataset_id="fictitious-fx",
        version="1.0.0",
        title="barres fictives",
        account_ref=f"{xm_snapshot.LABEL_PREFIX[operational]}fictif",
        symbols=("EURUSD",),
        timeframe="H1",
        period=(LIMIT - DAY, end),
        price_source=f"{xm_snapshot.SOURCE_PREFIX[operational]}-fictif",
        clock=FixedClock(NOW),
    )


def test_a_snapshot_past_the_limit_leaves_nothing_in_the_catalogue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Magasin sans fichier de barres : le catalogue refuse seul."""
    operational = xm_snapshot.ROOT_ORIGIN[EnvironmentKind.OPERATIONAL]
    account = f"{xm_snapshot.LABEL_PREFIX[operational]}fictif"
    seen = bar(LIMIT - DAY, "1.1", "1.2", "1.0", "1.1", symbol="EURUSD")
    fictitious = seen.model_copy(update={"account_ref": account, "data_origin": operational})
    monkeypatch.setattr(xm_snapshot, "_origin", lambda _: operational)
    monkeypatch.setattr(xm_snapshot, "_read_bars", lambda *_, **__: [fictitious])
    catalog = DatasetCatalog(tmp_path / "catalogue")
    with pytest.raises(LabDataError, match="jours scellés"):
        snapshot_until(catalog, tmp_path / "magasin", LIMIT + SECOND)
    assert catalog.entries() == [] and list(tmp_path.rglob("*.parquet")) == []
    snapshot_until(catalog, tmp_path / "magasin", LIMIT)  # témoin : à la limite, le même instantané est enregistré
    assert len(catalog.entries()) == 1


def test_a_snapshot_past_the_limit_never_opens_a_store_that_holds_bars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = simulation_store(tmp_path / "magasin", [minute_bar(0)])  # vrai rangement du magasin, barre fictive

    def opened(*_: Any, **__: Any) -> None:
        raise ReachedError("magasin ouvert")

    monkeypatch.setattr(xm_snapshot, "_origin", lambda _: xm_snapshot.ROOT_ORIGIN[EnvironmentKind.OPERATIONAL])
    monkeypatch.setattr(xm_snapshot, "MarketStore", opened)
    catalog = DatasetCatalog(tmp_path / "catalogue")
    with pytest.raises(LabDataError, match="jours scellés"):
        snapshot_until(catalog, store, LIMIT + SECOND)
    assert catalog.entries() == []
    with pytest.raises(ReachedError):  # témoin : à la limite, le magasin est ouvert
        snapshot_until(catalog, store, LIMIT)


def demo_reading(tmp_path: Path, last_open: str) -> None:
    """Dossier fictif d'une lecture du compte de démo, sans borne de fin, jusqu'à la barre ouverte à ``last_open``
    (heure du serveur, UTC + 3 h en juin). La base horaire est prouvée : octobre 2025 et mars 2026."""
    monday, friday = datetime.fromisoformat("2025-10-06"), datetime.fromisoformat("2026-06-26")
    lines = [line for line in week_lines(monday, friday) if line.split(",", maxsplit=1)[0] <= last_open]
    assert lines[-1].startswith(last_open)
    licence_file(tmp_path)
    write_histo(tmp_path / "histo", lines, **XM_DEMO_LABELS)


def files_of(folder: Path) -> list[str]:
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file())


@pytest.mark.parametrize("extra", [[], ["--dry-run"]], ids=["import", "dry-run"])
def test_a_history_read_without_an_end_is_refused_and_leaves_nothing(tmp_path: Path, extra: list[str]) -> None:
    """L'oubli de la borne de fin, par la commande d'import : ni barre, ni compagnon des heures du serveur."""
    demo_reading(tmp_path, "2026-06-24 03:00:00")  # une seule barre de trop
    before = files_of(tmp_path)
    result = CliRunner().invoke(app, [*arguments(tmp_path), *extra])
    assert result.exit_code == 1, result.output
    assert result.output.startswith("Refus : jours scellés")
    assert files_of(tmp_path) == before
    assert DatasetCatalog(tmp_path / "catalog").entries() == []


def test_a_history_that_ends_at_the_limit_is_imported(tmp_path: Path) -> None:
    demo_reading(tmp_path, "2026-06-24 02:45:00")
    result = CliRunner().invoke(app, arguments(tmp_path))
    assert result.exit_code == 0, result.output
    (descriptor,) = DatasetCatalog(tmp_path / "catalog").entries()
    assert descriptor.period_end == LIMIT and len(descriptor.companion_files) == 1


def test_a_simulated_dataset_of_2027_is_registered(tmp_path: Path) -> None:
    catalog = DatasetCatalog(tmp_path / "catalogue")
    regime = VolatilityRegime(label="calm", annual_volatility=0.06, mean_duration_bars=400)
    parameters = SimulationParameters(
        symbol="SIMFX",
        timeframe="H1",
        start=datetime(2027, 1, 4, tzinfo=UTC),
        bars=48,
        initial_price="1.10000",
        digits=5,
        spread_points=12,
        regimes=(regime,),
    )
    descriptor, _ = generate_simulated(
        catalog,
        parameters,
        seed=7,
        dataset_id="sim-late",
        version="1.0.0",
        title="barres simulées",
        clock=FixedClock(NOW),
    )
    assert descriptor.period_end > LIMIT


# --- chemins fermés ---------------------------------------------------------------------------------------------------


def callers(name: str) -> set[str]:
    """Fichiers de ``src`` qui appellent ``name``, directement ou comme méthode."""
    found = set()
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                if called == name:
                    found.add(path.relative_to(SRC).as_posix())
    return found


@pytest.mark.parametrize(
    ("name", "allowed"),
    [
        ("run_backtest_experiment", {"lab/backtest/launch.py"}),
        ("run_walk_forward_experiment", set()),  # aucun lancement : il appellera ``walk_forward_refusal``
        ("run_prepared", {"lab/backtest/runner.py", "lab/backtest/sealed.py"}),
        ("market_store", {"lab/backtest/feed.py", "lab/data/recheck.py"}),  # seules lectures des barres du catalogue
    ],
)
def test_no_other_code_starts_a_research_or_reads_the_catalogue(name: str, allowed: set[str]) -> None:
    """La borne de début ne tient qu'au lancement : un nouvel appelant doit d'abord
    passer par ``period_refusal``."""
    assert callers(name) == allowed
