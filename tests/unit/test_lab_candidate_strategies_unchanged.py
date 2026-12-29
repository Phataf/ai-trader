"""Les deux stratégies candidates restent telles que leur note d'origine les décrit.

Retouchées par un modèle qui connaît le marché après le 2026-06-30, elles ne pourraient plus être jugées sur le premier
segment scellé. Un composant partagé compte pour les deux (``docs/lab/validation.md`` § 5).

**Si cet essai est rouge**, ne pas recopier la nouvelle empreinte : une retouche, même de sûreté, demande d'abord une
décision du propriétaire qui nomme la stratégie et accepte cette conséquence. Ensuite viennent la note d'origine, puis
l'empreinte ici.

L'empreinte est calculée ici, sans ``source_sha256`` : cette fonction vit dans l'un des fichiers gardés."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

STRATEGIES = Path(__file__).resolve().parents[2] / "src" / "traderia" / "strategies"
KEPT = {
    "trend_breakout.py": "753b7ba6a54bab75c10651d379d4a990b4361a77082795c7de752b994c9e8e3f",
    "mean_reversion.py": "1c3cd90aab228755036be9babdddf87c0d1095cd070fe7e6719791ad6175ecfe",
    "components.py": "9794d4e8c762ca82c0dafda5e495d1dce7f58edc425ee3b9ac960f6379bcb79c",
    "composition.py": "fa52085ec1e48d338baf7292cb73df7a957a4d87dbce34d64333eb7f2764a91b",
}


@pytest.mark.parametrize("name", sorted(KEPT))
def test_a_candidate_strategy_does_not_change_without_a_decision_that_names_it(name: str) -> None:
    content = (STRATEGIES / name).read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(content).hexdigest() == KEPT[name], (
        f"{name} a changé : décision du propriétaire qui nomme la stratégie et accepte le second segment, "
        "puis note d'origine, puis cette empreinte"
    )
