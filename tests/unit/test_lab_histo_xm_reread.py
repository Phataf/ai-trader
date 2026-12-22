"""Relecture d'un jeu HISTO-XM importé avant les contrôles d'import (conception v1.2, § 3) : un jeu ``XM_DEMO`` de
l'adaptateur ``histo-xm-csv`` antérieur à 1.3.0 ne s'ouvre ni pour un backtest ni pour une lecture de barres, avant
toute consignation d'exposition ; la liste du catalogue et la vérification d'intégrité répondent toujours.

Données fictives : l'étiquette XM_DEMO est construite ici pour éprouver ce refus (liste fermée de
``test_xm_label_guard.py``)."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from tests.lab_backtest_support import CLOCK_START, SIM_SYMBOL, backtest_spec, dataset_ref, simulated_dataset
from tests.unit.test_lab_backtest_xm import xm_dataset, xm_lab, xm_parameters, xm_request
from tests.unit.test_lab_validation_v2_sealed_session import MeanLike, SealedLab, TrendLike
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import DatasetDescriptor
from traderia.core.ports import FixedClock
from traderia.lab.backtest import BacktestRequest, BreakoutWitness, cost_assumptions_text
from traderia.lab.data import CsvSource, DatasetCatalog, LabDataError, TimeBasis, import_mt5_csv
from traderia.lab.data.recheck import recheck_dataset

pytestmark = pytest.mark.unit

HISTO = "histo-xm-csv"
REFUSAL = "1\\.3\\.0"


def imported_by(catalog: DatasetCatalog, descriptor: DatasetDescriptor, adapter: str, version: str) -> None:
    """Réécrit ``dataset.json`` comme l'aurait écrit cet adaptateur : aucune empreinte ne porte sur ces deux champs."""
    path = catalog.version_dir(descriptor.dataset_id, descriptor.version) / "dataset.json"
    written = json.loads(path.read_text(encoding="utf-8"))
    written |= {"adapter": adapter, "adapter_version": version}
    path.write_text(json.dumps(written), encoding="utf-8")


@pytest.mark.parametrize("version", ["1.0.0", "1.1.0", "1.2.0", "1.2.9"])
def test_a_dataset_imported_before_the_checks_cannot_be_opened(tmp_path: Path, version: str) -> None:
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor = xm_dataset(catalog)
    imported_by(catalog, descriptor, HISTO, version)
    with pytest.raises(LabDataError, match=REFUSAL):
        catalog.require_quality(dataset_ref(descriptor))
    with pytest.raises(LabDataError, match=REFUSAL):
        catalog.market_store(descriptor.dataset_id, descriptor.version, FixedClock(CLOCK_START))


def test_the_catalogue_still_answers_about_a_refused_dataset(tmp_path: Path) -> None:
    catalog = DatasetCatalog(tmp_path / "catalog")
    old = xm_dataset(catalog)
    imported_by(catalog, old, HISTO, "1.2.0")
    other = simulated_dataset(catalog, bars=200)
    assert [d.dataset_id for d in catalog.entries()] == sorted([old.dataset_id, other.dataset_id])
    assert catalog.get(old.dataset_id, old.version).adapter_version == "1.2.0"
    assert catalog.verify(old.dataset_id, old.version) == []


@pytest.mark.parametrize(
    ("origin", "adapter", "version"),
    [
        (DataOrigin.XM_DEMO, HISTO, "1.3.0"),
        (DataOrigin.XM_DEMO, HISTO, "1.10.0"),  # versions comparées en nombres
        (DataOrigin.XM_DEMO, HISTO, "2.0.0"),
        (DataOrigin.XM_DEMO, "market-store-snapshot", "1.0.0"),
        (DataOrigin.SIMULATED, HISTO, "1.2.0"),
    ],
)
def test_other_datasets_open_as_before(tmp_path: Path, origin: DataOrigin, adapter: str, version: str) -> None:
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor = xm_dataset(catalog, origin, "sim-feed" if origin is DataOrigin.SIMULATED else "xm-demo-a")
    imported_by(catalog, descriptor, adapter, version)
    assert catalog.require_quality(dataset_ref(descriptor)).dataset_id == descriptor.dataset_id
    catalog.market_store(descriptor.dataset_id, descriptor.version, FixedClock(CLOCK_START))


def test_a_refused_dataset_cannot_be_rechecked_and_gets_no_new_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Un recontrôle ne répare pas un import sans contrôles : il lit les barres, donc il refuse, sans rien écrire."""
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor = xm_dataset(catalog)
    imported_by(catalog, descriptor, HISTO, "1.2.0")
    version_dir = catalog.version_dir(descriptor.dataset_id, descriptor.version)
    before = sorted(path.relative_to(version_dir) for path in version_dir.rglob("*"))
    monkeypatch.setattr("traderia.lab.data.recheck.CHECKER_VERSION", "9.9.9")  # un recontrôle serait dû
    with pytest.raises(LabDataError, match=REFUSAL):
        recheck_dataset(catalog, descriptor.dataset_id, descriptor.version, clock=FixedClock(CLOCK_START))
    assert sorted(path.relative_to(version_dir) for path in version_dir.rglob("*")) == before


def test_a_dataset_without_its_descriptor_is_refused_clearly(tmp_path: Path) -> None:
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor = xm_dataset(catalog)
    (catalog.version_dir(descriptor.dataset_id, descriptor.version) / "dataset.json").unlink()
    with pytest.raises(LabDataError, match="inconnu"):
        catalog.require_quality(dataset_ref(descriptor))


def confirmation(request: BacktestRequest, descriptor: DatasetDescriptor) -> BacktestRequest:
    parameters = request.instruments["XAUUSD"]
    spec = backtest_spec(
        descriptor,
        [parameters],
        strategy_id=BreakoutWitness.name,
        data_origins=(DataOrigin.XM_DEMO,),
        purpose="CONFIRMATORY",
        cost_assumptions=cost_assumptions_text([parameters]),
    )
    return dataclasses.replace(request, spec=spec, phase="CONFIRMATION")


def second_version(lab: SealedLab, root: Path) -> DatasetDescriptor:
    """Les mêmes barres fictives, inscrites une seconde fois sous la version 1.0.1."""
    first = lab.descriptor
    assert first.licence is not None
    descriptor, _ = import_mt5_csv(
        lab.catalog,
        [CsvSource(root / "raw" / f"{SIM_SYMBOL}_m15.csv", SIM_SYMBOL)],
        dataset_id=first.dataset_id,
        version="1.0.1",
        title=first.title,
        timeframe="M15",
        account_ref=first.account_ref,
        price_source=first.price_source,
        time_basis=TimeBasis("UTC"),
        licence=first.licence,
        source_ref=first.source_ref,
        clock=FixedClock(CLOCK_START),
    )
    return descriptor


@pytest.mark.parametrize("phase", ["EXPLORATION", "CONFIRMATION"])
def test_a_backtest_is_refused_before_anything_is_recorded(tmp_path: Path, phase: str) -> None:
    descriptor, recorder, run = xm_lab(tmp_path)
    request = xm_request(descriptor, xm_parameters())
    if phase == "CONFIRMATION":
        request = confirmation(request, descriptor)
    imported_by(recorder.catalog, descriptor, HISTO, "1.2.0")
    with pytest.raises(LabDataError, match=REFUSAL):
        run(request)
    assert recorder.calls == []  # ni exécution ouverte, ni exposition : le segment scellé reste fermé


def test_a_sealed_session_stops_at_a_refused_dataset_and_opens_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le second finaliste lit un jeu qu'un ancien importeur aurait écrit : l'exécution du premier, déjà ouverte, se
    clôt en ``ABORTED`` ; aucune exposition n'est consignée. Les finalistes de ce montage lisent un historique externe :
    le descripteur du second jeu est donc remplacé à la lecture."""
    lab = SealedLab(tmp_path)
    first = lab.finalist(TrendLike.name)
    lab.descriptor = second_version(lab, tmp_path)
    second = lab.finalist(MeanLike.name)
    real_get = lab.catalog.get

    def get(dataset_id: str, version: str) -> DatasetDescriptor:
        descriptor = real_get(dataset_id, version)
        if version != lab.descriptor.version:
            return descriptor
        old = {"adapter": HISTO, "adapter_version": "1.2.0", "data_origin": DataOrigin.XM_DEMO}
        return descriptor.model_copy(update=old)

    monkeypatch.setattr(lab.catalog, "get", get)
    with pytest.raises(LabDataError, match=REFUSAL):
        lab.session([first, second])
    assert lab.recorder.exposures == []
    assert [run.experiment_id for run in lab.recorder.runs] == [first.request.spec.experiment_id]
    ((result, _),) = lab.recorder.results
    assert (result.status, result.experiment_id) == ("ABORTED", first.request.spec.experiment_id)
