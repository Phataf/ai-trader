"""Une demande d'arrêt posée avant le début : la session ne commence pas, et rien d'elle n'est consommé (ADR 0044)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.simulated_service_support import Bench
from tests.simulation_support import SESSION
from tests.unit.test_simulated_session import FIRST, NEXT, end, session
from tests.unit.test_simulated_start import Base, refused
from traderia.control.stop_request import StopRequest
from traderia.control_service.simulated_run import Phase
from traderia.control_service.simulated_start import StartRefusedError

pytestmark = pytest.mark.unit

LEFT_OVER = "demande d'arrêt déjà présente"


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bench:
    return Bench(monkeypatch, tmp_path)


def test_a_stop_file_already_there_refuses_the_start_and_uses_nothing_up(bench: Bench) -> None:
    bench.sign(SESSION)
    left_over = bench.directory / f"{SESSION}.stop"
    StopRequest(bench.directory, SESSION).ask()
    assert left_over.is_file()
    with pytest.raises(StartRefusedError, match=LEFT_OVER) as caught:
        bench.service().start(SESSION)
    (reason,) = caught.value.refusals
    assert left_over.name in reason and "Rien n'est consommé" in reason and "relancez" in reason
    assert bench.sessions() == () and bench.base.commands_ == {} and bench.base.entries_ == {}
    assert (bench.base.locked_by, bench.base.leases) == (None, set())

    left_over.unlink()
    running = bench.service().start(SESSION)  # même compte, même mandat
    assert bench.run(running, 3)[-1].phase is Phase.RUNNING
    running.close()


def test_the_stop_file_of_another_session_refuses_nothing(bench: Bench) -> None:
    bench.sign(SESSION)
    StopRequest(bench.directory, "sim-s02").ask()
    bench.service().start(SESSION).close()


def test_the_reason_is_told_with_the_others() -> None:
    found = refused(Base(mandate=None, stop_asked=True))
    assert len(found.refusals) == 2 and LEFT_OVER in str(found)


def test_a_session_already_run_is_not_told_to_remove_its_own_stop() -> None:
    """Son fichier est la trace de son arrêt : le retirer ne la ferait pas repartir."""
    found = refused(Base(session(end(), name=NEXT), session(end(), name=FIRST), stop_asked=True))
    assert "ce compte a déjà eu une session" in str(found) and LEFT_OVER not in str(found)
