"""Motif d'une préparation refusée : le code fixe est conservé, jamais le texte ni une valeur.

Le 23/12, une commande refusée avant l'envoi n'a laissé en base que le nom de l'exception. Tout est ``SIMULATED``.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from tests.dispatch_support import Command, World, closing, entry
from tests.unit.test_mt5_dispatch import dispatcher
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import BrokerDisconnectedError
from traderia.mt5 import prepare
from traderia.mt5.dispatch import REFUSAL_CODE
from traderia.mt5.prepare import PreparationRefusedError

pytestmark = pytest.mark.unit

S = CommandStatus
PREFIX = "préparation impossible : PreparationRefusedError"


def refused_by(error: Exception, make: Callable[[], Command] = entry) -> tuple[World, list[str | None]]:
    """La commande refusée, et le code de chaque ligne du journal technique."""
    world = World(make())

    def refuse() -> None:
        raise error

    world.on_prepare = refuse
    with capture_logs() as logs:
        assert dispatcher(world).dispatch(world.command) is S.REJECTED
    assert [line["event"] for line in logs] == ["dispatch.preparation_failed"]
    return world, [line.get("code") for line in logs]


@pytest.mark.parametrize("make", [entry, closing])
def test_the_fixed_code_is_kept_in_the_reason_and_in_the_log(make: Callable[[], Command]) -> None:
    world, codes = refused_by(PreparationRefusedError("QUOTE_STALE", "cotation de 4540.12 trop ancienne"), make)
    assert world.reasons == [f"{PREFIX} QUOTE_STALE"]
    assert codes == ["QUOTE_STALE"]
    assert world.sends == 0 and world.moves == [(S.PENDING, S.REJECTED)]


@pytest.mark.parametrize("code", ["", "login=12345678", "QUOTE_STALE 4540.12", "quote_stale", "Q" * 41, "PRIX_4540"])
def test_anything_that_is_not_a_fixed_code_is_left_out(code: str) -> None:
    world, codes = refused_by(PreparationRefusedError(code, "texte"))
    assert world.reasons == [PREFIX]
    assert codes == [None]


def test_the_code_of_another_exception_is_never_read() -> None:
    class ForeignError(Exception):
        code = "QUOTE_STALE"

    world, codes = refused_by(ForeignError("login=12345678"))
    assert world.reasons == ["préparation impossible : ForeignError"]
    assert codes == [None]


def test_the_reason_of_a_broker_error_does_not_change() -> None:
    world, codes = refused_by(BrokerDisconnectedError("quota indisponible"))
    assert world.reasons == ["préparation impossible : quota indisponible"]
    assert codes == [None]


def test_every_code_of_the_preparation_has_the_admitted_form() -> None:
    """Un nouveau code hors de la forme admise serait perdu en silence."""
    tree = ast.parse(Path(prepare.__file__).read_text(encoding="utf-8"))
    codes = [
        node.args[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "PreparationRefusedError"
    ]
    assert len(codes) > 20
    for code in codes:
        assert isinstance(code, ast.Constant) and isinstance(code.value, str)
        assert REFUSAL_CODE.fullmatch(code.value), code.value
