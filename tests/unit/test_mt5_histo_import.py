"""Le dossier écrit par HISTO-XM est accepté tel quel par l'importeur du laboratoire (``import_histo_xm``) : même
manifeste, mêmes fichiers, sans retouche. Paquet simulé et barres inventées : jeu ``SIMULATED``, catalogue temporaire.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.unit.test_lab_histo_xm_import import import_sample
from tests.unit.test_mt5_histo_launch import M1, T0, Launch
from traderia.core.contracts.enums import DataOrigin
from traderia.core.ports import FixedClock
from traderia.lab.data import DatasetCatalog
from traderia.lab.data.external.histo_xm import FILE_KEYS, MANIFEST_KEYS

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("with_m1", [True, False], ids=["both-units", "m15-alone"])
def test_the_importer_reads_the_folder_as_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], with_m1: bool
) -> None:
    launch = Launch(tmp_path, monkeypatch, capsys)
    if not with_m1:
        launch.module.bars[M1] = None
    assert launch.run()[0] == 0
    manifest = launch.manifest()
    assert set(manifest) == MANIFEST_KEYS and all(set(entry) == FILE_KEYS for entry in manifest["files"])
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, _ = import_sample(catalog, launch.folder, clock=FixedClock(T0))
    assert descriptor.data_origin is DataOrigin.SIMULATED
    assert (descriptor.account_ref, descriptor.price_source) == ("sim-histo-a", "sim-histo-a-bid")
    assert descriptor.period_start == datetime(
        2026, 12, 20, 22, 0, tzinfo=UTC
    )  # lundi 00:00 du serveur, New York + 7 h
    assert catalog.verify("histo-test-m15", "1.0.0") == []
