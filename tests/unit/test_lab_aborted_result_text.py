"""Une exécution interrompue garde le type de l'erreur et l'endroit du code, jamais le texte : il peut citer un prix.

Le texte d'une erreur de validation cite la valeur refusée. Consigné tel quel, il ferait entrer un prix dans un
résultat, donc dans la base et à l'écran. L'erreur d'origine remonte toujours entière à l'appelant. Prix fictif, données
``SIMULATED``, registre en mémoire."""

from __future__ import annotations

import ast
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from tests.lab_backtest_support import repository_root
from tests.unit.test_lab_backtest_runner import Exploding, Lab
from tests.unit.test_lab_backtest_walkforward import Lab as WalkForwardLab
from traderia.core.contracts.lab import ExperimentResult
from traderia.lab.backtest import BacktestError
from traderia.lab.backtest.runner import error_without_text

PRICE = "9.87654"
ENGINE = "traderia.lab.backtest.engine"


def refuse_the_price() -> None:
    TypeAdapter(int).validate_python(PRICE)


class RefusedValue(Exploding):
    """Erreur de validation : son texte cite la valeur refusée."""

    def on_bar(self, view: Any, book: Any) -> Any:
        refuse_the_price()


class RefusedValueRetold(Exploding):
    """Erreur du laboratoire qui recopie le texte de sa cause."""

    def on_bar(self, view: Any, book: Any) -> Any:
        try:
            refuse_the_price()
        except ValidationError as error:
            raise BacktestError(f"barre refusée : {error}") from error


FAILURES = pytest.mark.parametrize(
    ("strategy", "expected"),
    [(RefusedValue, ValidationError), (RefusedValueRetold, BacktestError)],
    ids=["value", "retold"],
)


def assert_no_text(result: ExperimentResult, *, kind: str, place: str, secret: str) -> None:
    assert (result.status, result.decision, result.metrics["error"]) == ("ABORTED", "INCONCLUSIVE", kind)
    assert f"Interrompu : {kind} ({place}, " in result.analysis
    assert secret not in result.model_dump_json()


@FAILURES
def test_an_interrupted_backtest_never_records_the_text_of_its_error(
    tmp_path: Path, strategy: Callable[[int], Exploding], expected: type[Exception]
) -> None:
    lab = Lab(tmp_path)
    with pytest.raises(expected, match=PRICE):  # l'appelant reçoit l'erreur entière
        lab.run(lab.request(factory=strategy))
    ((result, _),) = lab.recorder.results
    assert_no_text(result, kind=expected.__name__, place=ENGINE, secret=PRICE)


@FAILURES
def test_an_interrupted_walk_forward_never_records_the_text_of_its_error(
    tmp_path: Path, strategy: Callable[[int], Exploding], expected: type[Exception]
) -> None:
    lab = WalkForwardLab(tmp_path)
    with pytest.raises(expected, match=PRICE):
        lab.run(lab.request(strategy_factory=strategy))
    ((result, _),) = lab.recorder.results
    assert_no_text(result, kind=expected.__name__, place=ENGINE, secret=PRICE)


def test_a_refused_exposure_never_records_the_text_of_its_error(tmp_path: Path) -> None:
    backtest, walk_forward = Lab(tmp_path / "backtest"), WalkForwardLab(tmp_path / "walk-forward")
    backtest.recorder.refuse_exposure = walk_forward.recorder.refuse_exposure = True
    with pytest.raises(RuntimeError, match="exposition refusée"):
        backtest.run(backtest.request())
    with pytest.raises(RuntimeError, match="exposition refusée"):
        walk_forward.run(walk_forward.request())
    for recorder, module in ((backtest.recorder, "runner"), (walk_forward.recorder, "walkforward")):
        ((result, _),) = recorder.results
        assert_no_text(
            result, kind="RuntimeError", place=f"traderia.lab.backtest.{module}", secret="exposition refusée"
        )


def test_an_error_raised_outside_the_product_has_no_place_and_no_text() -> None:
    assert error_without_text(ValueError(PRICE)) == "ValueError (hors de traderia)"
    try:
        refuse_the_price()
    except ValidationError as error:
        assert error_without_text(error) == "ValidationError (hors de traderia)"


def test_one_function_of_the_laboratory_writes_every_interrupted_result() -> None:
    """Un second endroit pourrait recopier le texte de l'erreur : cette liste fermée oblige à le relire."""
    lab = repository_root() / "src" / "traderia" / "lab"
    found = [
        (path.relative_to(lab).as_posix(), function.name)
        for path in sorted(lab.rglob("*.py"))
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(function, ast.FunctionDef)
        for node in ast.walk(function)
        if isinstance(node, ast.Constant) and node.value == "ABORTED"
    ]
    assert found == [("backtest/runner.py", "aborted_result")]
