"""Un Ctrl-C ou une sortie du programme clôt l'exécution au registre, avec le type seul, puis repart tel quel.

Restée ouverte, elle bloquerait tout nouvel essai de la même expérience. L'exposition reste comptée : les données ont pu
être lues. Prix fictif, données ``SIMULATED``, registre en mémoire."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.lab_backtest_support import MemoryRecorder
from tests.unit.test_lab_aborted_result_text import PRICE
from tests.unit.test_lab_backtest_runner import Exploding, Lab
from tests.unit.test_lab_backtest_walkforward import Lab as WalkForwardLab
from traderia.lab.backtest import runner, walkforward
from traderia.lab.registry import DataExposure

Start = Callable[[Callable[[int], Exploding] | None], object]

INTERRUPTIONS = pytest.mark.parametrize("error", [KeyboardInterrupt(PRICE), SystemExit(PRICE)], ids=["ctrl-c", "exit"])
CIRCUITS = pytest.mark.parametrize("circuit", ["runner", "walkforward"])


def prepared(circuit: str, root: Path) -> tuple[MemoryRecorder, Start]:
    if circuit == "runner":
        lab = Lab(root)
        return lab.recorder, lambda strategy: lab.run(lab.request(factory=strategy))
    walk = WalkForwardLab(root)
    return walk.recorder, lambda strategy: walk.run(
        walk.request(**({} if strategy is None else {"strategy_factory": strategy}))
    )


def assert_closed(recorder: MemoryRecorder, error: BaseException, *, exposed: bool) -> None:
    ((result, run_id),) = recorder.results
    assert run_id == recorder.runs[0].run_id
    assert (result.status, result.decision) == ("ABORTED", "INCONCLUSIVE")
    assert result.metrics["error"] == type(error).__name__
    assert PRICE not in result.model_dump_json()
    assert [exposure.run_id for exposure in recorder.exposures] == ([run_id] if exposed else [])


@INTERRUPTIONS
@CIRCUITS
def test_an_interruption_during_the_simulation_closes_the_run_and_keeps_the_exposure(
    tmp_path: Path, circuit: str, error: BaseException
) -> None:
    class Interrupted(Exploding):
        def on_bar(self, view: Any, book: Any) -> Any:
            raise error

    recorder, start = prepared(circuit, tmp_path)
    with pytest.raises(type(error)) as caught:
        start(Interrupted)
    assert caught.value is error  # repart telle quelle
    assert_closed(recorder, error, exposed=True)


@INTERRUPTIONS
@CIRCUITS
def test_an_interruption_while_the_result_is_computed_closes_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, circuit: str, error: BaseException
) -> None:
    """Le test principal peut durer : l'interruption tombe aussi après la simulation."""

    def interrupted(*_: Any, **__: Any) -> Any:
        raise error

    recorder, start = prepared(circuit, tmp_path)
    monkeypatch.setattr({"runner": runner, "walkforward": walkforward}[circuit], "_result", interrupted)
    with pytest.raises(type(error)) as caught:
        start(None)
    assert caught.value is error
    assert_closed(recorder, error, exposed=True)


@INTERRUPTIONS
@CIRCUITS
@pytest.mark.parametrize("written", [False, True], ids=["before-the-write", "after-the-write"])
def test_an_interruption_while_the_exposure_is_recorded_closes_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, circuit: str, error: BaseException, written: bool
) -> None:
    """Une exposition écrite juste avant l'interruption reste comptée, même si rien n'a été lu."""
    recorder, start = prepared(circuit, tmp_path)
    record = recorder.record_exposure

    def interrupted(exposure: DataExposure) -> None:
        if written:
            record(exposure)
        raise error

    monkeypatch.setattr(recorder, "record_exposure", interrupted)
    with pytest.raises(type(error)) as caught:
        start(None)
    assert caught.value is error
    assert_closed(recorder, error, exposed=written)


@pytest.mark.parametrize("error", [ZeroDivisionError(PRICE), KeyboardInterrupt(PRICE)], ids=["error", "ctrl-c"])
@CIRCUITS
@pytest.mark.parametrize("step", ["exposure", "simulation"])
def test_the_first_error_stays_chained_when_the_aborted_result_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, circuit: str, step: str, error: BaseException
) -> None:
    """L'exécution reste alors ouverte, comme après une coupure du poste ; la cause, elle, ne disparaît pas."""

    def interrupted(*_: Any) -> Any:
        raise error

    class Interrupted(Exploding):
        def on_bar(self, view: Any, book: Any) -> Any:
            raise error

    def unreachable(*_: Any) -> None:
        raise ConnectionError("registre injoignable")

    recorder, start = prepared(circuit, tmp_path)
    monkeypatch.setattr(recorder, "record_result", unreachable)
    if step == "exposure":
        monkeypatch.setattr(recorder, "record_exposure", interrupted)
    with pytest.raises(ConnectionError, match="registre injoignable") as caught:
        start(Interrupted)
    assert caught.value.__context__ is error and not caught.value.__suppress_context__
    assert recorder.results == []
