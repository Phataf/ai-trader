"""Trois gardes des preuves d'admission (ADR 0036, amendement 1), dans un fichier à part.

- Le cas ``XM_DEMO`` de bout en bout : barres fictives, vrai backtest, mesure, porte 2, admission, blocage des entrées.
- Le texte exact d'un montant du journal, exposant compris.
- La liste fermée des fichiers qui vérifient le journal des statuts.

Les barres sont inventées : l'étiquette ``XM_DEMO`` y est en cause, jamais une mesure chez XM. Elles ne couvrent que
quelques semaines. Les trades de l'admission complète sont donc fabriqués sur trois ans, à la place de ceux du backtest.
"""

from __future__ import annotations

import ast
import io
import tokenize
from collections import Counter
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.contract.test_lab_contracts import REF, merged
from tests.unit.test_lab_admission import JUSTIFIED, World, named
from tests.unit.test_lab_backtest_xm import SOURCE, daily_request, fictitious_day, xm_lab
from tests.unit.test_lab_gate2 import even, spread_over, weekdays, with_trades
from tests.unit.test_lab_gate2_record import END, REGION, START
from traderia.core.contracts import DataOrigin, ValidationStatus
from traderia.lab.backtest import BacktestReport
from traderia.lab.backtest.gate2 import gate2_subperiods
from traderia.lab.backtest.gate2_measure import gate2_metrics
from traderia.lab.registry.gate2_record import gate2_refusals, region_text, rounded_money

pytestmark = pytest.mark.unit

XM = DataOrigin.XM_DEMO
MIXED = (XM, DataOrigin.SIMULATED)
PACKAGE = Path(__file__).resolve().parents[2] / "src" / "traderia"


# --- XM_DEMO, de bout en bout -----------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def produced(tmp_path_factory: pytest.TempPathFactory) -> BacktestReport:
    """Backtest réel sur des barres fictives ; les coûts et le jour du serveur dits mesurés sont inventés aussi."""
    descriptor, _, run = xm_lab(tmp_path_factory.mktemp("admission-guards"))
    return run(daily_request(descriptor, fictitious_day()))


def test_the_gate_never_blames_the_source_of_an_xm_run(produced: BacktestReport) -> None:
    """Le résultat du backtest, tel quel : refusé pour sa période trop courte, jamais pour sa provenance."""
    exposed = [(region_text(produced.exposure.start), region_text(produced.exposure.end))]
    assert produced.result.data_origins == (XM,)
    (reason,) = gate2_refusals(produced.result, exposed)
    assert "profondeur" in reason and "G5" not in reason
    mixed = produced.result.model_copy(update={"data_origins": MIXED})
    (reason,) = gate2_refusals(mixed, exposed)
    assert "profondeur" in reason and "G5" in reason


@pytest.fixture
def metrics(produced: BacktestReport) -> dict[str, Any]:
    """Indicateurs du backtest ; seule la porte 2 est mesurée de nouveau, sur 150 trades fabriqués avant 2025."""
    calendar = weekdays(START, END)
    thirds = gate2_subperiods(calendar, START, END)
    longer = with_trades(produced, spread_over(thirds, even(150, "0.2")), spread_over(thirds, even(150, "0.07")))
    return {**produced.result.metrics, **gate2_metrics(longer.outcomes, START, END, calendar)}


@pytest.fixture
def world(metrics: dict[str, Any]) -> World:
    """Le parcours recevable, dont chaque expérience et chaque résultat portent ``XM_DEMO``."""
    preregistered: dict[str, Any] = {
        "data_origins": (XM,),
        "datasets": (merged(REF, data_origin=XM, price_source=SOURCE),),
    }
    it = World()
    it.explored = it.experiment(**preregistered)
    it.result(it.explored, metrics, data_origins=(XM,), exposed=REGION)
    it.confirmed = it.experiment("CONFIRMATORY", **preregistered)
    it.decide(it.result(it.confirmed, JUSTIFIED, data_origins=(XM,)), data_origins=(XM,))
    it.move(ValidationStatus.DRAFT, by="LAB_AGENT")
    it.move(ValidationStatus.LAB_CANDIDATE, it.confirmed, by="LAB_AGENT")
    return it


def test_an_xm_run_is_admitted_then_blocked_when_its_proof_falls(world: World) -> None:
    assert {origin for spec in world.specs.values() for origin in spec.data_origins} == {XM}
    assert {origin for item in world.results for origin in item.result.data_origins} == {XM}
    world.admit()  # aucun refus, puis aucun blocage
    fallen = world.results[0].result
    world.invalidate(fallen)
    assert named(world.block(), world.explored, f"résultat {fallen.result_id} invalidé depuis l'admission")


@pytest.mark.parametrize(
    ("extra", "origins", "shown"),
    [
        ({}, MIXED, ("données simulées", "(G5)")),
        ({"costs_basis": "DECLARED_NOT_MEASURED"}, (XM,), ("coûts déclarés", "(G5)")),
    ],
    ids=["mêlé au simulé", "coûts déclarés"],
)
def test_the_xm_label_excuses_neither_simulated_data_nor_declared_costs(
    world: World,
    metrics: dict[str, Any],
    extra: dict[str, Any],
    origins: tuple[DataOrigin, ...],
    shown: tuple[str, ...],
) -> None:
    assert world.refusals() == []
    world.result(world.explored, {**metrics, **extra}, data_origins=origins)
    refusals = world.refusals()
    assert all(named(refusals, world.explored, text) for text in shown), refusals


# --- texte exact d'un montant -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "written"),
    [
        ("0.000000005", "0E-8"),
        ("0.000000015", "2E-8"),
        ("-0.000000025", "-2E-8"),
        ("-0.000000001", "-0E-8"),
        ("0.0000001", "1.0E-7"),
        ("0.00000123", "0.00000123"),
        ("30", "30.00000000"),
        ("-1234.5", "-1234.50000000"),
    ],
)
def test_the_text_of_an_amount_is_fixed_to_the_character(value: str, written: str) -> None:
    """Huit décimales, demi vers le pair ; un montant minuscule porte un exposant. Les résultats
    enregistrés sont écrits ainsi : avec un autre texte, le même backtest aurait une autre empreinte."""
    assert rounded_money(Decimal(value)) == written


# --- qui vérifie le journal des statuts -------------------------------------------------------------------------------

CHECK = "verify_status_journal"
NAMED_IN = {
    "core/status_journal.py",  # la définit
    "lab/registry/__init__.py",  # la réexporte
    "lab/registry/status.py",  # la réexporte
    "lab/registry/store.py",  # l'appelle
    "storage/db/strategy_status.py",  # l'appelle pour le service de contrôle et remplit ``entry_block``
}


def sources() -> Iterator[tuple[str, str]]:
    for file in sorted(PACKAGE.rglob("*.py")):
        yield file.relative_to(PACKAGE).as_posix(), file.read_text(encoding="utf-8")


def test_the_files_that_check_the_status_journal_form_a_closed_list() -> None:
    """La vérification seule laisse ``entry_block`` vide : un appelant qui ne le remplit pas laisserait entrer une
    stratégie dont la preuve est tombée. La règle de ``test_exit_while_admission_withdrawn.py`` dit ce qu'un appelant
    doit écrire ; cette liste oblige à regarder chaque nouvel appelant avant de l'admettre."""
    named_in: set[str] = set()
    calls: Counter[str] = Counter()
    fills: Counter[str] = Counter()
    for name, source in sources():
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        if any(token.type == tokenize.NAME and token.string == CHECK for token in tokens):
            named_in.add(name)
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.keyword) and node.arg == "entry_block":
                fills[name] += 1
            if isinstance(node, ast.Call) and CHECK in (
                getattr(node.func, "id", None),
                getattr(node.func, "attr", None),
            ):
                calls[name] += 1
    assert named_in == NAMED_IN
    assert calls == {"lab/registry/store.py": 1, "storage/db/strategy_status.py": 1}
    assert fills == {"lab/registry/store.py": 1, "storage/db/strategy_status.py": 1}
