"""Provenance de la lecture HISTO-XM (règle absolue 8) : ``XM_DEMO`` et les étiquettes du compte de démo A pour le seul
paquet officiel, ``SIMULATED`` et des étiquettes ``sim-…`` pour tout autre module. Les barres du test sont inventées et
ne sont jamais présentées comme une mesure ; seule la provenance est en cause ici.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.test_mt5_histo_launch import Launch
from traderia.core.contracts.enums import DataOrigin
from traderia.mt5 import histo_launch as histo

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("official", "expected"),
    [
        (True, (DataOrigin.XM_DEMO, "xm-demo-a", "xm-demo-a-bid")),
        (False, (DataOrigin.SIMULATED, "sim-histo-a", "sim-histo-a-bid")),
    ],
    ids=["official", "simulated"],
)
def test_the_origin_and_the_labels_follow_the_official_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    official: bool,
    expected: tuple[DataOrigin, str, str],
) -> None:
    launch = Launch(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(histo, "is_official_module", lambda _module: official)
    code, report = launch.run()
    manifest = launch.manifest()
    assert code == 0
    assert report["data_origin"] == manifest["data_origin"]
    assert (DataOrigin(manifest["data_origin"]), manifest["account_ref"], manifest["price_source"]) == expected
