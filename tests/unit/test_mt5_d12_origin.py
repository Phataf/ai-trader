"""Provenance du rapport D12 (règle absolue 8 ; relecture du chantier 6, D12-1) : ``XM_DEMO`` pour le seul paquet
officiel, ``SIMULATED`` pour tout autre module. Le rapport du test est fictif et n'est jamais présenté comme une
mesure ; seule la provenance est en cause ici.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.test_mt5_d12_launch import Launch
from traderia.core.contracts.enums import DataOrigin
from traderia.mt5 import d12_launch as d12

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(("official", "origin"), [(True, DataOrigin.XM_DEMO), (False, DataOrigin.SIMULATED)])
def test_the_origin_follows_the_official_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    official: bool,
    origin: DataOrigin,
) -> None:
    launch = Launch(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(d12, "is_official_module", lambda _module: official)
    code, report, _ = launch.run()
    assert code == 0 and report["data_origin"] == origin.value


def test_a_refusal_before_the_package_has_no_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    launch = Launch(tmp_path, monkeypatch, capsys)
    launch.accounts.write_text(json.dumps({"accounts": []}), encoding="utf-8")
    code, report, _ = launch.run()
    assert code == 1 and report["data_origin"] is None  # aucune provenance inventée avant de connaître le module
