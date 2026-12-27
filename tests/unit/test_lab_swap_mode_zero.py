"""Mode de swap 0 au terminal : coût de nuit inconnu, jamais nul. La voie à coûts déclarés l'explore avec un débit
déclaré des deux côtés, au moins aussi lourd que la pire valeur lue ; la voie mesurée le refuse. Rien n'admet une
stratégie. Barres fictives, valeurs de caractéristiques fictives sauf les deux swaps lus le 2026-12-23."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from tests.factories import symbol_spec
from tests.unit.test_lab_backtest_xm import (
    HOURLY,
    measured,
    no_measurement,
    xm_lab,
    xm_request,
)
from tests.unit.test_lab_declared_costs_xm import MENTIONS, assumed, build, characteristics, declared_costs, opened
from tests.unit.test_lab_exploratory import BEFORE, moved
from tests.unit.test_lab_exploratory_file import CLOCK, clean
from tests.unit.test_lab_exploratory_file_xm import filled
from tests.unit.test_lab_gate2 import even, met, spread_over, thirds, weekdays, with_trades
from traderia.core.contracts import DataOrigin
from traderia.lab.backtest import (
    BreakoutWitness,
    InstrumentParameters,
    InstrumentParametersError,
    Sourced,
    cost_assumptions_text,
    declared,
    from_symbol_spec,
)
from traderia.lab.backtest.cost_hypotheses import (
    COSTS_NOTE,
    CostHypothesesError,
    compare_cost_hypotheses,
    hypothesis_request,
    with_declared_costs,
)
from traderia.lab.backtest.exploratory_file import ExploratoryFileError, write_exploratory_file
from traderia.lab.backtest.feed import MarketView
from traderia.lab.backtest.gate2 import assess_gate2
from traderia.lab.backtest.instruments import SWAP_MODE_0_NOTE, SWAP_MODE_0_REFERENCE, from_characteristics
from traderia.lab.backtest.strategy import Action, BookView
from traderia.lab.registry import has_evidence_prudence

pytestmark = pytest.mark.unit

D = Decimal
CALENDAR = weekdays(*BEFORE)
SWAPS = ("swap_long_points", "swap_short_points")
READ = characteristics(swap_mode=0, swap_long=D("-7.69"), swap_short=D("1.55"))
HYPOTHESES = ("-7.69", "-15.38", "-30")  # référence, puis deux débits plus lourds (docs/lab/backtest.md, § 6)


def night(amount: str, source: str = "valeur fictive de test") -> Sourced:
    return declared(amount, f"{SWAP_MODE_0_REFERENCE} {source}")


def zero(long: str = "-7.69", short: str = "-7.69", **changes: Any) -> InstrumentParameters:
    read = dataclasses.replace(READ, **changes)
    return build(declared_costs(swap_long_points=night(long), swap_short_points=night(short)), read)


def test_the_sentences_are_exact() -> None:
    assert SWAP_MODE_0_REFERENCE == "déclaré, non mesuré : swap_mode 0 au terminal, unité supposée en points ;"
    assert SWAP_MODE_0_NOTE == "mode de swap 0 : coût de nuit inconnu, unité supposée en points"


@pytest.mark.parametrize("amount", HYPOTHESES)
def test_a_debit_on_both_sides_is_admitted_and_stays_declared(amount: str) -> None:
    found = zero(amount, amount)
    assert [found.sourced()[name].value for name in SWAPS] == [D(amount)] * 2
    assert all(found.sourced()[name].basis == "DECLARED_ASSUMPTION" for name in SWAPS)
    assert found.swap_triple_weekday.basis == "XM_SYMBOL_SPEC"


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("amount", ["0", "1.55", "-0.01", "-7.68"])
def test_a_debit_softer_than_the_worst_value_read_is_refused(side: int, amount: str) -> None:
    """La vente aussi : sa valeur lue, 1.55, était un crédit, dont rien ne dit qu'il existe."""
    amounts = ["-7.69", "-7.69"]
    amounts[side] = amount
    with pytest.raises(InstrumentParametersError, match=SWAPS[side]):
        zero(*amounts)


def test_the_floor_is_the_worst_side_whichever_it_is() -> None:
    swapped: dict[str, Any] = {"swap_long": D("1.55"), "swap_short": D("-7.69")}
    assert zero(**swapped).swap_long_points.value == D("-7.69")
    with pytest.raises(InstrumentParametersError, match="swap_long_points"):
        zero("-7.68", **swapped)
    assert zero(swap_short=D(0)).swap_short_points.value == D("-7.69")


@pytest.mark.parametrize(("long", "short"), [("0", "0"), ("1", "0"), ("0", "1.55"), ("2", "1.55")])
def test_without_any_debit_read_there_is_no_floor(long: str, short: str) -> None:
    with pytest.raises(InstrumentParametersError, match="aucun plancher"):
        zero("-100", "-100", swap_long=D(long), swap_short=D(short))


@pytest.mark.parametrize("name", SWAPS)
@pytest.mark.parametrize(
    "reference",
    [
        "déclaré, non mesuré : valeur fictive de test",
        SWAP_MODE_0_REFERENCE,
        SWAP_MODE_0_REFERENCE + "   ",
        SWAP_MODE_0_REFERENCE.removesuffix(" ;") + " valeur fictive",
        "déclaré, non mesuré : swap_mode 0 au terminal ; valeur fictive",
    ],
)
def test_the_assumed_unit_is_written_on_each_side_with_a_source(name: str, reference: str) -> None:
    costs = {side: night("-7.69") for side in SWAPS} | {name: declared("-7.69", reference)}
    with pytest.raises(InstrumentParametersError, match=f"{name} : référence attendue"):
        build(declared_costs(**costs), READ)


@pytest.mark.parametrize("name", SWAPS)
def test_in_points_mode_the_sentence_would_be_false(name: str) -> None:
    with pytest.raises(InstrumentParametersError, match=f"{name} : .*swap_mode 1"):
        build(declared_costs(**{name: night("-80")}))


def test_the_points_mode_is_unchanged() -> None:
    """Chaque côté s'y compare à sa propre valeur : un débit presque nul à la vente passe encore."""
    read = characteristics(swap_long=D("-7.69"), swap_short=D("1.55"))
    found = build(declared_costs(swap_long_points=assumed("-7.69"), swap_short_points=assumed("-0.01")), read)
    assert found.swap_short_points.value == D("-0.01")


def test_measured_costs_still_refuse_the_mode() -> None:
    names: dict[str, Any] = {
        "parameters_id": "xau-xm",
        "version": "1.0.0",
        "price_source": "xm-demo-a",
        "account_currency": "USD",
    }
    with pytest.raises(InstrumentParametersError, match="swap_mode 0"):
        from_characteristics(READ, measured(), **names)
    with pytest.raises(InstrumentParametersError, match="swap_mode 0"):
        from_symbol_spec(symbol_spec(data_origin=DataOrigin.XM_DEMO, swap_mode=0), measured(), **names)


@pytest.mark.parametrize("mode", [2, 3, 4, 5, 6, 7, 8, 99])
def test_every_other_mode_stays_refused(mode: int) -> None:
    with pytest.raises(InstrumentParametersError, match=f"swap_mode {mode}"):
        zero(swap_mode=mode)


def test_another_hypothesis_keeps_the_assumed_unit() -> None:
    harder = with_declared_costs(
        zero(), {"swap_long_points": D("-30"), "slippage_points": D(9)}, version="1.1.0", source="débit plus lourd"
    )
    assert harder.swap_long_points.reference == f"{SWAP_MODE_0_REFERENCE} débit plus lourd"
    assert harder.slippage_points.reference == "déclaré, non mesuré : débit plus lourd"


@pytest.mark.parametrize("name", SWAPS)
@pytest.mark.parametrize("amount", ["-7.68", "-0.01"])
@pytest.mark.parametrize("mode", [0, 1])
def test_another_hypothesis_never_softens_a_debit(mode: int, amount: str, name: str) -> None:
    """Sinon le plancher de la première déclaration se contournerait. Les deux modes : l'étiquette n'y change rien."""
    read = characteristics(swap_long=D("-7.69"), swap_short=D("-7.69"))
    points = build(declared_costs(**dict.fromkeys(SWAPS, assumed("-7.69"))), read)
    start = zero() if mode == 0 else points
    with pytest.raises(CostHypothesesError, match=f"débit de nuit plus favorable que celui de départ : {name}$"):
        with_declared_costs(start, {name: D(amount), "slippage_points": D(9)}, version="1.1.0", source="fictive")
    same = with_declared_costs(start, {name: D("-7.69")}, version="1.1.0", source="fictive")
    assert same.sourced()[name].value == D("-7.69")


# --- le résultat ----------------------------------------------------------------------------------------------------


def test_the_result_says_it_everywhere_and_never_admits(tmp_path: Path) -> None:
    """Mêmes trades, tous gagnants, dans les deux modes : la réserve n'apparaît que sous le mode 0, et la porte 2 reste
    fermée dans les deux."""
    descriptor, _, run = xm_lab(tmp_path)
    absent = {"XAUUSD": no_measurement()}
    for parameters, expected in ((zero(), True), (build(), False)):
        report = run(opened(xm_request(descriptor, parameters, absences=absent, claim="MARKET")))
        metrics, periods = report.result.metrics, thirds(report)
        assert metrics["mentions"] == MENTIONS
        assert metrics["admissibility"] == "NOT_ADMISSIBLE"
        assert metrics.get("swap_unit") == ("ASSUMED_POINTS" if expected else None)
        assert (SWAP_MODE_0_NOTE in report.result.analysis) is expected
        gate = assess_gate2(with_trades(report, spread_over(periods, even(150))), periods)
        assert (SWAP_MODE_0_NOTE in gate.text()) is expected
        assert met(gate) == {**dict.fromkeys(met(gate), True), "G5_DATA_SOURCE": False}
        assert not has_evidence_prudence(report.result.model_copy(update={"decision": "SUPPORTED"}))


def test_no_file_for_the_screen_until_it_can_say_it(tmp_path: Path) -> None:
    """Le fichier n'a pas de champ pour la réserve : sous le mode 0, il est refusé et rien n'est écrit."""
    descriptor, _, run = xm_lab(tmp_path)
    folder = tmp_path / "rapports"
    folder.mkdir()
    absent = {"XAUUSD": no_measurement()}
    for number, parameters in enumerate((zero(), build())):
        request = opened(xm_request(descriptor, parameters, absences=absent))
        report = filled(clean(moved(run(request), *BEFORE)), [30, 30, 30])
        if number == 0:
            with pytest.raises(ExploratoryFileError, match="mode de swap 0"):
                write_exploratory_file(request, report, CALENDAR, clock=CLOCK, folder=folder)
            assert not list(folder.iterdir())
        else:
            assert write_exploratory_file(request, report, CALENDAR, clock=CLOCK, folder=folder).is_file()


def test_an_interrupted_run_says_it_too(tmp_path: Path) -> None:
    descriptor, recorder, run = xm_lab(tmp_path)

    class Broken(BreakoutWitness):
        def on_bar(self, view: MarketView, book: BookView) -> Sequence[Action]:
            raise RuntimeError("panne fictive")

    request = opened(xm_request(descriptor, zero(), absences={"XAUUSD": no_measurement()}))
    with pytest.raises(RuntimeError, match="panne fictive"):
        run(dataclasses.replace(request, strategy_factory=lambda seed: Broken(seed, HOURLY)))
    result, _ = recorder.results[-1]
    assert (result.status, result.metrics["swap_unit"]) == ("ABORTED", "ASSUMED_POINTS")


def test_three_hypotheses_share_one_report_and_none_admits(tmp_path: Path) -> None:
    """Les trois hypothèses documentées, de la demande au texte. Le texte garde la réserve et nie toute certitude."""
    descriptor, _, run = xm_lab(tmp_path)
    base = build(declared_costs(swap_long_points=night("-7.69"), swap_short_points=night("-7.69")), READ)
    base = with_declared_costs(base, {"commission_per_lot_per_side": D("3.5")}, version="1.0.1", source="fictive")
    reference = opened(xm_request(descriptor, base, absences={"XAUUSD": no_measurement()}))
    requests = [reference]
    for number, (swap, commission) in enumerate(zip(HYPOTHESES[1:], ("5", "7"), strict=True), start=1):
        costs = {**dict.fromkeys(SWAPS, D(swap)), "commission_per_lot_per_side": D(commission)}
        harder = with_declared_costs(base, costs, version=f"1.{number}.0", source="débit plus lourd")
        requests.append(
            hypothesis_request(
                reference,
                harder,
                experiment_id=uuid4(),
                registered_at=reference.spec.registered_at,
                title="hypothèse de coûts fictive",
            )
        )
    cases = [(request, filled(clean(moved(run(request), *BEFORE)), [30, 30, 30])) for request in requests]
    found = compare_cost_hypotheses(cases, CALENDAR)
    text = found.text()
    assert SWAP_MODE_0_NOTE in text and COSTS_NOTE in text
    assert all(f"{swap} (déclaré, non mesuré)" in text for swap in HYPOTHESES)
    assert (found.admissibility, "Aucune admission" in text) == ("NOT_ADMISSIBLE", True)

    plain = build(declared_costs(**dict.fromkeys(SWAPS, assumed("-60"))), characteristics(swap_long=D(-60)))
    other = dataclasses.replace(cases[1][0], instruments={"XAUUSD": plain})
    spec = other.spec.model_copy(update={"cost_assumptions": cost_assumptions_text([plain], other.server_day)})
    with pytest.raises(CostHypothesesError, match="autre chose que les coûts"):
        compare_cost_hypotheses([cases[0], (dataclasses.replace(other, spec=spec), cases[1][1]), cases[2]], CALENDAR)
