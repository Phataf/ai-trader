"""L'arrêt d'une session demande une confirmation ; l'arrêt d'urgence, jamais."""

from __future__ import annotations

from typing import NoReturn

import pytest
import typer

from tests.unit.test_cli_kill_switch_simulation import FIRST, SECOND, Desk, desk
from traderia.core.contracts.enums import KillSwitchLevel

pytestmark = pytest.mark.unit

__all__ = ["desk"]


@pytest.mark.parametrize("target", [(), ("--account", FIRST)], ids=["every-session", "one-session"])
@pytest.mark.parametrize("level", ["pause", "close-all"])
def test_the_emergency_stop_never_waits_for_an_answer(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, level: str, target: tuple[str, ...]
) -> None:
    def asked(*_: object, **__: object) -> NoReturn:
        raise AssertionError("l'arrêt d'urgence ne demande rien")

    for name in ("prompt", "confirm"):
        monkeypatch.setattr(typer, name, asked)
    monkeypatch.setattr("builtins.input", asked)
    assert desk.simulated("init")[0] == 0
    assert desk.simulated("engage", "--level", level, *target)[0] == 0
    assert desk.level(FIRST) not in {None, KillSwitchLevel.NONE}
    assert (desk.level(SECOND) is KillSwitchLevel.NONE) is bool(target)
