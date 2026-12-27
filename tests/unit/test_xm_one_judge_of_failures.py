"""Les étapes, les sorties, les envois et le mandat du service XM partagent un seul ``XmFailures``.

Il dit si une erreur ne regarde que son étape, ou si elle interrompt la boucle. Avec deux objets, ce que l'un retient
échapperait à l'autre, sans aucune erreur : une fermeture qui attend pourrait ne plus être comptée.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.simulation_support import SESSION
from tests.unit.test_xm_assembly import Service, SessionWorld
from traderia.runtime import xm_assembly

pytestmark = pytest.mark.unit


@pytest.fixture
def given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Ce que l'assemblage remet à chaque pièce, par son nom."""
    received: dict[str, Any] = {}

    def noted(name: str) -> Callable[..., Any]:
        made = getattr(xm_assembly, name)

        def make(*parts: Any, **named: Any) -> Any:
            received[name] = made(*parts, **named), named
            return received[name][0]

        return make

    for name in ("XmStepParts", "ExitParts", "XmSend", "XmLastMandate", "ExitRecovery"):
        monkeypatch.setattr(xm_assembly, name, noted(name))
    Service(SessionWorld(tmp_path))
    return received


def test_the_steps_the_exits_and_the_sendings_share_one_judge(given: dict[str, Any]) -> None:
    judge = given["XmStepParts"][1]["failures"]
    assert [given[name][1]["failures"] is judge for name in ("ExitParts", "XmSend", "XmLastMandate")] == [True] * 3


def test_the_exits_are_kept_for_the_account_of_the_service(given: dict[str, Any]) -> None:
    """Un carnet ouvert pour un autre compte refuserait chaque fermeture décidée, à chaque passage."""
    recovery, _ = given["ExitRecovery"]
    assert recovery.keeps(SESSION)
