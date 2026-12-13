"""Aucune expérience ne lit un jeu sans preuve de qualité : rapport absent, illisible, d'un autre contenu, ou ``FAIL``.

Le refus vient avant tout effet : ni exécution, ni exposition, ni résultat. Données fictives, provenance SIMULATED."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.lab_backtest_support import dataset_ref, simulated_dataset
from tests.unit import test_lab_backtest_runner as backtest
from tests.unit import test_lab_backtest_walkforward as walk_forward
from traderia.core.contracts.lab import DatasetDescriptor
from traderia.lab.data import DEFAULT_THRESHOLDS, DatasetCatalog, DatasetQualityError

Change = Callable[[Path], object]
FINDING = {"check": "DUPLICATE", "symbol": None, "count": 1, "first_at": None, "last_at": None, "detail": "test"}


def edit(**changes: Any) -> Change:
    def apply(path: Path) -> None:
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **changes}), encoding="utf-8")

    return apply


def thresholds(**changes: Any) -> Change:
    return edit(thresholds={**DEFAULT_THRESHOLDS.as_dict(), **changes})


MISSING = {k: v for k, v in DEFAULT_THRESHOLDS.as_dict().items() if k != "min_weekly_closures"}
REFUSED: dict[str, tuple[Change, str]] = {
    "absent": (Path.unlink, "absent"),
    "illisible": (lambda path: path.write_text("{", encoding="utf-8"), "illisible"),
    "verdict incohérent": (edit(verdict="FAIL"), "illisible"),
    "autre contenu": (edit(content_sha256="0" * 64), "autre contenu"),
    "autre version": (edit(dataset_version="9.9.9"), "autre contenu"),
    "autre provenance": (edit(data_origin="EXTERNAL_HISTORICAL"), "autre contenu"),
    "ancien contrôle": (edit(checker_version="1.0.0"), "contrôle ancien, à refaire"),
    "contrôle inconnu": (edit(checker_version="9.0.0"), "contrôle ancien, à refaire"),
    "seuil assoupli": (thresholds(max_invalid_rate=0.5), "seuils modifiés .*max_invalid_rate"),
    "seuil durci": (thresholds(stale_run_bars=5), "seuils modifiés .*stale_run_bars"),
    "seuil manquant": (edit(thresholds=MISSING), "seuils modifiés .*min_weekly_closures"),
    "seuil inconnu": (thresholds(extra=1), "seuils modifiés .*extra"),
    "sans fermeture de fin de semaine": (thresholds(expect_weekend_closure=False), "seuils modifiés .*weekend"),
    "FAIL": (edit(verdict="FAIL", findings=[{**FINDING, "severity": "ERROR"}]), "FAIL"),
}


def quality_file(catalog: DatasetCatalog, descriptor: DatasetDescriptor) -> Path:
    return catalog.version_dir(descriptor.dataset_id, descriptor.version) / "quality.json"


@pytest.mark.parametrize("case", REFUSED)
def test_a_backtest_refuses_before_any_effect(tmp_path: Path, case: str) -> None:
    change, reason = REFUSED[case]
    lab = backtest.Lab(tmp_path, bars=200)
    request = lab.request()
    change(quality_file(lab.catalog, lab.descriptor))
    with pytest.raises(DatasetQualityError, match=reason):
        lab.run(request)
    assert (lab.recorder.calls, lab.recorder.runs, lab.recorder.exposures, lab.recorder.results) == ([], [], [], [])
    assert not lab.journals.exists()


@pytest.mark.parametrize("baseline", [True, False])
@pytest.mark.parametrize("case", REFUSED)
def test_a_walk_forward_and_its_random_witness_refuse_before_any_effect(
    tmp_path: Path, case: str, baseline: bool
) -> None:
    change, reason = REFUSED[case]
    lab = walk_forward.Lab(tmp_path)
    request = lab.request(baseline=baseline)
    change(quality_file(lab.catalog, lab.descriptor))
    with pytest.raises(DatasetQualityError, match=reason):
        lab.run(request)
    assert (lab.recorder.calls, lab.recorder.runs, lab.recorder.exposures, lab.recorder.results) == ([], [], [], [])


def test_a_warning_does_not_refuse(tmp_path: Path) -> None:
    lab = backtest.Lab(tmp_path)
    request = lab.request()
    edit(verdict="WARN", findings=[{**FINDING, "severity": "WARNING"}])(quality_file(lab.catalog, lab.descriptor))
    assert lab.run(request).result.status == "COMPLETED"


@pytest.mark.parametrize("bad", [0, 1])
def test_every_dataset_of_the_experiment_is_checked(tmp_path: Path, bad: int) -> None:
    lab = backtest.Lab(tmp_path, bars=200)
    both = (lab.descriptor, simulated_dataset(lab.catalog, bars=200, version="1.0.1"))
    request = lab.request(spec=lab.spec(datasets=tuple(dataset_ref(d) for d in both)))
    quality_file(lab.catalog, both[bad]).unlink()
    with pytest.raises(DatasetQualityError, match=rf"{both[bad].version}.*absent"):
        lab.run(request)
    assert (lab.recorder.calls, lab.recorder.runs) == ([], [])
