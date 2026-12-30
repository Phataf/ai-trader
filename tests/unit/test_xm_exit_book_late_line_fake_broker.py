"""Un programme figé est remplacé, se réveille, et écrit au carnet une ligne de trop. Le programme suivant doit pouvoir
relire ce carnet et fermer ce qui est dû.

Même banc que ``test_xm_recovery_fake_broker`` : boucle, sorties, carnet, émetteur et passerelle vrais ; base en
mémoire, courtier factice, résultat ``SIMULATED``. Trois programmes se suivent : le premier se fige, le second ferme et
finit, le premier se réveille, puis le troisième démarre avec une autre position à fermer.

**Pas prouvé ici** : que PostgreSQL accepte la ligne de trop (``tia.exit_journal_append`` ne regarde que ``event_id``),
et que deux programmes puissent vivre ensemble sur un même poste.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path as FsPath

import pytest
from structlog.testing import capture_logs

from tests.unit.test_xm_recovery_fake_broker import ENOUGH, Fault, Moment, Program, World, restarted
from traderia.control import exit_issuance
from traderia.control.exit_book import CommandIssued, ExitDone, ExitEvent
from traderia.control_service.xm_loop import Halt, XmState
from traderia.core.ports import BrokerPosition

pytestmark = pytest.mark.unit

type Sleep = Callable[[World, pytest.MonkeyPatch], Program]


@pytest.fixture
def base(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> World:
    built = World(tmp_path)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: built.signed)
    return built


def replaced(world: World) -> None:
    """Pendant le gel : un autre programme prend le bail, ferme et prouve l'absence."""
    successor = restarted(world)
    assert successor.run(ENOUGH)
    assert world.held() == frozenset() and successor.state is XmState.OPEN


def before_its_note(world: World, _patch: pytest.MonkeyPatch) -> Program:
    """La fermeture est signée ; sa note au carnet va s'écrire."""
    world.faults, world.meanwhile = {Moment.SIGNED: Fault.FROZEN}, {Moment.SIGNED: partial(replaced, world)}
    program = Program(world)
    assert program.until_it_fails()
    return program


def while_reading_the_positions(world: World, patch: pytest.MonkeyPatch) -> Program:
    """Sa propre fermeture est exécutée, et une première lecture ne montre plus la position. Le terminal tarde à rendre
    la suivante ; elle prouve l'absence dès qu'elle arrive, car l'heure se prend à ce moment-là."""
    program = Program(world)
    assert program.until(lambda: not world.held())
    assert program.run(1)
    read, waiting = world.broker.positions, [partial(replaced, world)]

    def slow(
        *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        while waiting:
            waiting.pop()()
        return read(symbol=symbol, magic=magic, comment=comment)

    patch.setattr(world.broker, "positions", slow)
    assert program.run(1) and not waiting
    return program


@pytest.mark.parametrize(
    ("asleep", "late"),
    [
        pytest.param(before_its_note, CommandIssued, id="note-d-une-fermeture"),
        pytest.param(while_reading_the_positions, ExitDone, id="seconde-fin"),
    ],
)
def test_the_next_program_reads_its_book_and_closes_what_is_due(
    base: World, monkeypatch: pytest.MonkeyPatch, asleep: Sleep, late: type[ExitEvent]
) -> None:
    first = base.hold()
    former = asleep(base, monkeypatch)
    *_, end, extra = base.book.events()
    assert isinstance(end, ExitDone) and isinstance(extra, late)  # le banc lui-même : la ligne de trop est écrite
    assert former.run(1)
    ended = former.loop.view.ended
    assert ended is not None and ended.halt is Halt.LEASE_TAKEN

    second, third = base.hold(), restarted(base)
    with capture_logs() as logs:
        assert third.run(ENOUGH)
    assert "exit_journal_unreadable" not in {log["event"] for log in logs}
    assert base.held() == frozenset() and base.closes() == {first: 1, second: 1}
    assert third.state is XmState.OPEN
