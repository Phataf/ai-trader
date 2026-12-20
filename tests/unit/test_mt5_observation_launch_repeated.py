"""Lanceur Python inchangé, exécuté N fois comme le fera la boucle (OBS-CODE, réserves 2 et 4).

Liste de tests du chantier 5, v5 : C19, C20, C22, C25, C27. Chaque passage de la boucle est un nouveau processus du
lanceur : on l'imite par N appels de ``observation_launch.main`` sur un module officiel simulé neuf à chaque fois,
dont des refus et des échecs. Aucun terminal ; données ``SIMULATED``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.unit.test_mt5_observation import Module, Spy
from tests.unit.test_mt5_observation_launch import Launch
from traderia.mt5.observation import MARKET_FUNCTIONS, SESSION_FUNCTIONS, STATE_FUNCTIONS

pytestmark = pytest.mark.unit

SENTINEL = Decimal("98765.43")
AMOUNT_KEYS = ("balance", "equity", "margin", "profit")
# Écritures et calculs de négociation (C20) ; les lectures d'état (``positions_get``…) sont dans STATE_FUNCTIONS.
TRADING = (
    "order_check",
    "order_send",
    "order_calc_margin",
    "order_calc_profit",
    "symbol_select",
    "market_book_add",
    "login",
    "Buy",
    "Sell",
    "Close",
)


class TrapSpy(Spy):
    """Note tout nom demandé ; un nom de négociation lève une erreur et reste noté."""

    def __init__(self, module: Module) -> None:
        super().__init__(module)
        self.trapped: list[str] = []

    def __getattr__(self, name: str) -> Any:
        if name in TRADING:
            self.trapped.append(name)
            raise AssertionError(f"fonction de négociation demandée : {name}")
        return super().__getattr__(name)


def _success(launch: Launch) -> None:
    del launch


def _refused_tier(launch: Launch) -> None:
    launch.bench.machine.ports = (22345,)  # refus de palier avant ``initialize``


def _initialize_false(launch: Launch) -> None:
    launch.bench.module.refuse_initialize(-10005)


def _initialize_raises(launch: Launch) -> None:
    launch.bench.module.raising = "initialize"


def _api_trading_on(launch: Launch) -> None:
    launch.bench.module.terminal["tradeapi_disabled"] = False  # refus après ``initialize``


SCENARIOS: dict[str, Callable[[Launch], None]] = {
    "reussite": _success,
    "refus_de_palier": _refused_tier,
    "initialize_faux": _initialize_false,
    "initialize_leve": _initialize_raises,
    "refus_apres_rattachement": _api_trading_on,
}


def _launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    scenario: str,
    rank: int,
    *,
    sentinel: bool = False,
) -> tuple[Launch, int, dict[str, Any], str]:
    folder = tmp_path / f"passage-{rank}"
    folder.mkdir()
    launch = Launch(folder, monkeypatch, capsys)
    if sentinel:  # solde, équité et marge libre du faux compte valent la sentinelle
        broker = launch.bench.module.broker
        broker._account = dataclasses.replace(broker._account, balance=SENTINEL)
    trap = TrapSpy(launch.bench.module)
    launch.bench.spy = trap
    monkeypatch.setattr("traderia.mt5.observation_launch.load_official_module", lambda: trap)
    SCENARIOS[scenario](launch)
    code, report, output = launch.run()
    return launch, code, report, output


def _calls(launch: Launch) -> set[str]:
    return set(launch.bench.module.calls)


@pytest.mark.parametrize("scenario", list(SCENARIOS))
def test_repeated_launches_call_only_d11_functions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], scenario: str
) -> None:
    allowed = set(SESSION_FUNCTIONS) | set(STATE_FUNCTIONS)
    for rank in range(3):
        launch, _, _, _ = _launch(tmp_path, monkeypatch, capsys, scenario, rank)
        spy = launch.bench.spy
        assert isinstance(spy, TrapSpy)
        assert spy.asked <= allowed | set(MARKET_FUNCTIONS)  # liste fermée du module, rien d'autre n'est demandé
        calls = _calls(launch)
        assert calls <= allowed, calls - allowed
        assert not calls & set(MARKET_FUNCTIONS)  # connues du module, jamais appelées par D11


def test_n_launches_call_the_same_set_as_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sets = [_calls(_launch(tmp_path, monkeypatch, capsys, "reussite", rank)[0]) for rank in range(4)]
    assert all(calls == sets[0] for calls in sets)  # aucune lecture ne s'ajoute au fil des passages


@pytest.mark.parametrize("scenario", list(SCENARIOS))
def test_no_trading_function_is_reached_even_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], scenario: str
) -> None:
    launch, _, _, _ = _launch(tmp_path, monkeypatch, capsys, scenario, 0)
    spy = launch.bench.spy
    assert isinstance(spy, TrapSpy)
    assert spy.trapped == []


@pytest.mark.parametrize("scenario", list(SCENARIOS))
def test_each_pass_closes_its_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], scenario: str
) -> None:
    for rank in range(2):
        launch, code, _, _ = _launch(tmp_path, monkeypatch, capsys, scenario, rank)
        calls = launch.bench.module.calls
        assert calls.count("initialize") <= 1
        if "initialize" in calls:
            assert calls.count("shutdown") == 1 and calls.index("shutdown") > calls.index("initialize")
        else:
            assert calls.count("shutdown") == 0 and code != 0  # refus avant le rattachement : arrêt de la boucle


@pytest.mark.parametrize("scenario", list(SCENARIOS))
def test_no_amount_reaches_the_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], scenario: str
) -> None:
    launch, _, report, output = _launch(tmp_path, monkeypatch, capsys, scenario, 0, sentinel=True)
    assert launch.bench.module.broker._account.balance == SENTINEL
    for text in (output, repr(launch.logs)):
        assert "98765" not in text
        for key in AMOUNT_KEYS:
            assert f'"{key}"' not in text and f"'{key}'" not in text
    assert not set(_keys(report)) & set(AMOUNT_KEYS)


def _keys(value: object) -> list[str]:
    if isinstance(value, dict):
        return [str(k) for k in value] + [k for v in value.values() for k in _keys(v)]
    if isinstance(value, list):
        return [k for v in value for k in _keys(v)]
    return []
