"""Instantané du magasin de marché dans le catalogue du laboratoire (``snapshot_xm_demo``, point 12 du propriétaire).

La provenance du jeu est celle du type de la racine : ``OPERATIONAL`` donne ``XM_DEMO``, ``SIMULATION`` donne
``SIMULATED``. Ces tests n'écrivent que des barres ``SIMULATED`` dans une racine ``SIMULATION`` ; une racine
``OPERATIONAL`` n'y est ouverte que vide, pour prouver ses refus. Aucune donnée n'est une mesure XM.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.lab import GeneratorSpec
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.lab.data import DatasetCatalog, LabDataError
from traderia.lab.data.xm_snapshot import FIRST_SYMBOLS, snapshot_xm_demo
from traderia.storage.market import MarketStore, initialize_root

pytestmark = pytest.mark.unit

START = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)  # lundi
WRITTEN = START + timedelta(hours=2)  # écriture par la collecte simulée
LATER = START + timedelta(hours=3)  # instantané
ACCOUNT = "sim-collect"
GENERATOR = GeneratorSpec(generator="fake-broker", generator_version="1.0.0", seed=7, parameters={})


def bar(minute: int, **changes: Any) -> Bar:
    base: dict[str, Any] = {
        "account_ref": ACCOUNT,
        "symbol": "EURUSD",
        "timeframe": "M1",
        "open_time_utc": START + timedelta(minutes=minute),
        "open": Decimal("1.10000"),
        "high": Decimal("1.10020"),
        "low": Decimal("1.09990"),
        "close": Decimal("1.10010"),
        "tick_volume": 12,
        "spread_points": 9,
        "data_origin": DataOrigin.SIMULATED,
    }
    return Bar.model_validate({**base, **changes})


def simulation_store(root: Path, bars: list[Bar], *, written: datetime = WRITTEN) -> Path:
    initialize_root(root, EnvironmentKind.SIMULATION, FixedClock(START))
    MarketStore(root, FixedClock(written), kind=EnvironmentKind.SIMULATION).write("bars", bars)
    return root


def snapshot(catalog: DatasetCatalog, root: Path, **changes: Any) -> Any:
    arguments: dict[str, Any] = {
        "dataset_id": "eurusd-m1-collect",
        "version": "1.0.0",
        "title": "EURUSD M1, instantané du magasin",
        "account_ref": ACCOUNT,
        "symbols": ("EURUSD",),
        "timeframe": "M1",
        "period": (START, START + timedelta(minutes=60)),
        "price_source": "sim-fake-broker-seed-7",
        "clock": FixedClock(LATER),
        "generator": GENERATOR,
    }
    arguments.update(changes)
    return snapshot_xm_demo(catalog, root, **arguments)


def test_first_symbols_are_eurusd_only() -> None:
    assert frozenset({"EURUSD"}) == FIRST_SYMBOLS


def test_a_simulation_root_gives_a_simulated_dataset_readable_back(tmp_path: Path) -> None:
    bars = [bar(minute) for minute in range(60)]
    root = simulation_store(tmp_path / "store", bars)
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, report = snapshot(catalog, root)
    assert descriptor.data_origin is DataOrigin.SIMULATED
    assert report.data_origin is DataOrigin.SIMULATED
    assert (descriptor.kind, descriptor.symbols, descriptor.timeframe) == ("BARS", ("EURUSD",), "M1")
    assert (descriptor.period_start, descriptor.period_end) == (START, START + timedelta(minutes=60))
    assert descriptor.acquired_at == LATER
    assert descriptor.row_count == 60
    assert descriptor.generator == GENERATOR
    assert descriptor.licence is None
    assert catalog.verify("eurusd-m1-collect", "1.0.0") == []
    copy = catalog.market_store("eurusd-m1-collect", "1.0.0", FixedClock(LATER))
    table = copy.as_of("bars", LATER, origins=[DataOrigin.SIMULATED], symbol="EURUSD")
    assert table.num_rows == 60
    assert set(table.column("data_origin").to_pylist()) == {"SIMULATED"}


def test_only_rows_of_the_account_timeframe_and_period_are_kept(tmp_path: Path) -> None:
    bars = [bar(minute) for minute in range(-5, 70)]
    bars += [bar(minute, account_ref="sim-other") for minute in range(10)]
    bars += [bar(minute * 5, timeframe="M5") for minute in range(12)]
    root = simulation_store(tmp_path / "store", bars)
    descriptor, _ = snapshot(DatasetCatalog(tmp_path / "catalog"), root)
    assert descriptor.row_count == 60  # minutes 0 à 59 : la barre de 10 h 00 ferme après la période


def test_rows_ingested_after_the_snapshot_instant_are_not_known(tmp_path: Path) -> None:
    root = simulation_store(tmp_path / "store", [bar(minute) for minute in range(60)], written=LATER + timedelta(1))
    with pytest.raises(LabDataError, match="aucune barre"):
        snapshot(DatasetCatalog(tmp_path / "catalog"), root)


def test_a_gap_is_reported_by_the_quality_check(tmp_path: Path) -> None:
    bars = [bar(minute) for minute in range(60) if not 20 <= minute < 30]
    root = simulation_store(tmp_path / "store", bars)
    descriptor, report = snapshot(DatasetCatalog(tmp_path / "catalog"), root)
    assert descriptor.row_count == 50
    assert report.findings  # trou de dix minutes au milieu de la période demandée


def test_a_root_without_marker_is_refused(tmp_path: Path) -> None:
    (tmp_path / "store").mkdir()
    with pytest.raises(LabDataError, match="marqueur"):
        snapshot(DatasetCatalog(tmp_path / "catalog"), tmp_path / "store")


@pytest.mark.parametrize("symbol", ["US500", "XAUUSD", "GOLD", "eurusd"])
def test_symbols_outside_the_first_scope_are_refused(tmp_path: Path, symbol: str) -> None:
    root = simulation_store(tmp_path / "store", [bar(0)])
    with pytest.raises(LabDataError, match="symbole"):
        snapshot(DatasetCatalog(tmp_path / "catalog"), root, symbols=("EURUSD", symbol))


def test_no_symbol_or_a_duplicate_symbol_is_refused(tmp_path: Path) -> None:
    root = simulation_store(tmp_path / "store", [bar(0)])
    for symbols in ((), ("EURUSD", "EURUSD")):
        with pytest.raises(LabDataError, match="symbole"):
            snapshot(DatasetCatalog(tmp_path / "catalog"), root, symbols=symbols)


def test_a_period_not_yet_closed_or_empty_is_refused(tmp_path: Path) -> None:
    root = simulation_store(tmp_path / "store", [bar(0)])
    catalog = DatasetCatalog(tmp_path / "catalog")
    with pytest.raises(LabDataError, match="période"):
        snapshot(catalog, root, period=(START, LATER + timedelta(minutes=1)))
    with pytest.raises(LabDataError, match="période"):
        snapshot(catalog, root, period=(START, START))


def test_a_simulation_root_needs_sim_labels_and_its_generator(tmp_path: Path) -> None:
    root = simulation_store(tmp_path / "store", [bar(0)])
    catalog = DatasetCatalog(tmp_path / "catalog")
    with pytest.raises(LabDataError, match="sim-"):
        snapshot(catalog, root, account_ref="xm-demo-a")
    with pytest.raises(LabDataError, match="sim-"):
        snapshot(catalog, root, price_source="xm-demo-feed")
    with pytest.raises(LabDataError, match="générateur"):
        snapshot(catalog, root, generator=None)


def test_an_operational_root_needs_xm_demo_labels_and_no_generator(tmp_path: Path) -> None:
    root = tmp_path / "store"
    initialize_root(root, EnvironmentKind.OPERATIONAL, FixedClock(START))
    catalog = DatasetCatalog(tmp_path / "catalog")
    with pytest.raises(LabDataError, match="xm-demo-"):
        snapshot(catalog, root, generator=None)  # étiquettes sim-… sur une racine opérationnelle
    with pytest.raises(LabDataError, match="générateur"):
        snapshot(catalog, root, account_ref="xm-demo-a", price_source="xm-demo-feed")
    with pytest.raises(LabDataError, match="aucune barre"):  # racine vide : rien d'inventé
        snapshot(catalog, root, account_ref="xm-demo-a", price_source="xm-demo-feed", generator=None)
    assert catalog.entries() == []


def test_a_registered_version_is_never_replaced(tmp_path: Path) -> None:
    root = simulation_store(tmp_path / "store", [bar(minute) for minute in range(60)])
    catalog = DatasetCatalog(tmp_path / "catalog")
    snapshot(catalog, root)
    with pytest.raises(LabDataError, match="déjà enregistrée"):
        snapshot(catalog, root)
    assert len(catalog.entries()) == 1


def test_a_synthetic_dataset_is_never_labelled_or_read_as_xm(tmp_path: Path) -> None:
    """E5c : un jeu synthétique porte ``SIMULATED`` partout et aucune de ses étiquettes ne nomme XM."""
    root = simulation_store(tmp_path / "store", [bar(minute) for minute in range(60)])
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, report = snapshot(catalog, root)
    assert {entry.data_origin for entry in catalog.entries()} == {DataOrigin.SIMULATED}
    assert report.data_origin is DataOrigin.SIMULATED
    fields = descriptor.model_dump(mode="json", exclude={"notes"})
    labels = [str(value) for value in fields.values() if isinstance(value, str)]
    labels += [descriptor.generator.generator] if descriptor.generator else []
    assert not [label for label in labels if "xm" in label.lower()]
    assert descriptor.notes == "Instantané d'un magasin simulé : jamais une preuve ni une mesure XM."
    others = [origin for origin in DataOrigin if origin is not DataOrigin.SIMULATED]
    copy = catalog.market_store("eurusd-m1-collect", "1.0.0", FixedClock(LATER))
    assert copy.as_of("bars", LATER, origins=others, symbol="EURUSD").num_rows == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"dataset_id": "eurusd-xm-m1"},
        {"title": "EURUSD M1 relevé sur XM"},
        {"title": "eurusd Xm_demo"},
        {"notes": "Barres du compte de démo XM"},
        {"account_ref": "sim-xm-demo-a"},
        {"price_source": "sim-xm-feed"},
        {"generator": GeneratorSpec(generator="xm-replay", generator_version="1.0.0", seed=7, parameters={})},
    ],
)
def test_a_synthetic_dataset_presented_as_coming_from_xm_is_refused(tmp_path: Path, changes: dict[str, Any]) -> None:
    root = simulation_store(tmp_path / "store", [bar(minute) for minute in range(60)])
    catalog = DatasetCatalog(tmp_path / "catalog")
    with pytest.raises(LabDataError, match="présenté comme venant de XM"):
        snapshot(catalog, root, **changes)
    assert catalog.entries() == []


def test_a_word_that_merely_contains_xm_letters_is_not_a_claim(tmp_path: Path) -> None:
    root = simulation_store(tmp_path / "store", [bar(minute) for minute in range(60)])
    descriptor, _ = snapshot(DatasetCatalog(tmp_path / "catalog"), root, title="EURUSD M1, export xml simulé")
    assert descriptor.data_origin is DataOrigin.SIMULATED
