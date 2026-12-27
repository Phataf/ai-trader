"""La boucle d'un compte XM dit qu'un arrêt demandé est fini, une seule fois.

Sans cette ligne, un lecteur des alertes ne distingue pas un arrêt fini d'une panne pendant l'arrêt : dans les deux cas,
la boucle se tait. Les étapes sont factices.
"""

from __future__ import annotations

from collections.abc import MutableMapping, Sequence
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.unit.test_xm_loop import ENTRY, FLAT, Bench, bench, left, raising, running
from traderia.control_service.xm_loop import (
    BaseLostError,
    Ended,
    EndKind,
    Halt,
    Left,
    LoopEndedError,
    ServiceHaltError,
    TerminalLostError,
)

__all__ = ["bench", "running"]

pytestmark = pytest.mark.unit

type Lines = Sequence[MutableMapping[str, Any]]


def ends(lines: Lines) -> list[MutableMapping[str, Any]]:
    return [line for line in lines if line["event"] == "xm_loop.ended"]


@pytest.mark.parametrize(
    ("remains", "named", "kind"),
    [(FLAT, frozenset[int](), EndKind.FLAT), (left((1, 11), (2,)), frozenset({1, 2}), EndKind.POSITIONS_LEFT)],
)
def test_the_end_of_a_stop_is_the_last_line_and_is_said_once(
    running: Bench, remains: Left, named: frozenset[int], kind: EndKind
) -> None:
    running.steps.remains = remains
    running.loop.allow_left_open(named)
    running.loop.request_stop()
    with capture_logs() as lines:
        assert running.run().ended == Ended(kind=kind)
        with pytest.raises(LoopEndedError):
            running.loop.run_once()
    (line,) = ends(lines)
    assert line == {  # aucun numéro de position
        "event": "xm_loop.ended",
        "log_level": "info",
        "account_ref": "xm-demo-a",
        "kind": kind.value,
    }
    assert lines[-1] is line  # l'état « arrêt demandé » se dit avant


@pytest.mark.parametrize(
    "remains",
    [left(), left((1,)), left(flat=True, resting=(7,)), left(flat=True, unsettled=(ENTRY,))],
    ids=["vide-une-fois", "position", "ordre-en-attente", "entree-sans-issue"],
)
def test_a_stop_not_proven_never_says_it_is_over(running: Bench, remains: Left) -> None:
    """La boucle tourne encore, et ferme encore des positions."""
    running.steps.remains = remains
    running.loop.request_stop()
    with capture_logs() as lines:
        for _ in range(5):
            assert running.run().ended is None
        assert ends(lines) == []
        running.steps.remains = FLAT
        running.run()
    assert len(ends(lines)) == 1


@pytest.mark.parametrize("error", [BaseLostError("base perdue"), TerminalLostError("terminal perdu")])
@pytest.mark.parametrize("step", ["beat", "left", "after_whole_pass"])
def test_a_cut_on_the_last_pass_is_not_an_end(running: Bench, step: str, error: Exception) -> None:
    """Tout est à plat, mais le passage est interrompu : la fin attend une reprise entière."""
    running.loop.request_stop()
    running.steps.does[step] = raising(error)
    with capture_logs() as lines:
        assert running.run().ended is None
        assert ends(lines) == []
        del running.steps.does[step]
        assert running.run().ended == Ended(kind=EndKind.FLAT)
    assert len(ends(lines)) == 1


@pytest.mark.parametrize("asked", [False, True], ids=["en-marche", "arret-demande"])
@pytest.mark.parametrize("halt", list(Halt))
def test_a_halt_has_only_its_own_line(running: Bench, halt: Halt, asked: bool) -> None:
    if asked:
        running.loop.request_stop()
    running.steps.does["after_whole_pass"] = raising(ServiceHaltError(halt))
    with capture_logs() as lines:
        assert running.run().ended == Ended(kind=EndKind.HALTED, halt=halt)
    assert ends(lines) == []
    assert [line["event"] for line in lines if line["log_level"] == "critical"] == ["xm_loop.halted"]


def test_a_loop_that_works_never_says_it(running: Bench) -> None:
    with capture_logs() as lines:
        for _ in range(5):
            running.run()
    assert ends(lines) == []
