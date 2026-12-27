"""Segment final scellé : durée minimale vérifiée deux fois, et ouverture fermée tant que rien ne peut y être confirmé.

- **À l'enregistrement** (``check_sealed_length``, appelé par ``PgLabRegistry`` avant toute écriture) : le segment d'une
  confirmation sur données de marché couvre 120 jours au moins, du lundi au vendredi. C'est un majorant : un jour férié
  ne se voit que dans les données.
- **Avant l'exposition** : le compte exact, sur les jours que le jeu montre, sans lire aucun prix.
- **Fermeture** : aucune preuve de marché n'est définie pour ce segment. Une séance ne pourrait donc rien confirmer, et
  elle consommerait le segment. ``run_sealed_session`` refuse toujours, et une confirmation lancée seule sur des données
  de marché aussi, avant tout enregistrement. Aucun paramètre ne lève ce refus.

Barres et historiques fictifs, générés par le test."""

from __future__ import annotations

import ast
import dataclasses
import inspect
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import FunctionType
from typing import Any, cast
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import Engine

from tests.contract.test_lab_contracts import SPLIT, merged
from tests.lab_backtest_support import SIM_SYMBOL, dataset_ref, fx_parameters, repository_root
from tests.unit.test_lab_backtest_runner import BREAKOUT, Lab
from tests.unit.test_lab_backtest_walkforward_witnesses import V2_AT
from tests.unit.test_lab_validation_v2 import confirmation, spec
from tests.unit.test_lab_validation_v2_sealed_session import MeanLike, SealedLab, TrendLike
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import DatasetRef, ExperimentSpec
from traderia.lab.backtest import BacktestError, Finalist, cost_assumptions_text, feed, run_sealed_session, runner
from traderia.lab.backtest import sealed as sealed_module
from traderia.lab.data import DatasetQualityError
from traderia.lab.registry import (
    SEALED_TRADING_DAYS_MIN,
    PgLabRegistry,
    SealedSegmentTooShortError,
    check_sealed_length,
    confirms_on_market_data,
    weekdays_within,
)
from traderia.lab.validation import ValidationRuleError, load_validation_config

SRC = Path(__file__).resolve().parents[2] / "src" / "traderia"
MONDAY = datetime(2025, 1, 6, tzinfo=UTC)
CLOSED = "aucune preuve de marché n'est définie"
CIRCUIT = "_sealed_circuit"


def sealed_spec(weekdays: int, **changes: Any) -> ExperimentSpec:
    """Confirmation dont le segment scellé compte exactement ``weekdays`` jours du lundi au vendredi."""
    weeks, rest = divmod(weekdays, 5)
    split = merged(
        SPLIT,
        start=MONDAY - timedelta(days=100),
        train_end=MONDAY - timedelta(days=50),
        validation_end=MONDAY,
        end=MONDAY + timedelta(days=7 * weeks + rest),
    )
    return confirmation(**{"split": split, **changes})


# --- à l'enregistrement ----------------------------------------------------------------------------------------------


def test_the_minimum_is_the_one_of_the_validation_thresholds() -> None:
    versions = load_validation_config().versions.values()
    frozen = [v.thresholds.frozen for v in versions if v.thresholds.frozen is not None]
    assert {item.sealed_trading_days for item in frozen} == {SEALED_TRADING_DAYS_MIN} == {120}


def test_only_whole_weekdays_count() -> None:
    assert weekdays_within(MONDAY, MONDAY + timedelta(days=7)) == 5
    assert weekdays_within(MONDAY + timedelta(minutes=1), MONDAY + timedelta(days=7)) == 4  # lundi coupé
    assert weekdays_within(MONDAY, MONDAY + timedelta(days=4, hours=23)) == 4  # vendredi coupé
    assert weekdays_within(MONDAY + timedelta(days=5), MONDAY + timedelta(days=7)) == 0  # samedi et dimanche
    assert weekdays_within(MONDAY + timedelta(hours=1), MONDAY + timedelta(hours=2)) == 0


def test_a_sealed_segment_under_the_minimum_is_refused_and_the_minimum_passes() -> None:
    check_sealed_length(sealed_spec(120))
    with pytest.raises(SealedSegmentTooShortError, match=r"119 jours du lundi au vendredi.*120"):
        check_sealed_length(sealed_spec(119))


def test_the_rule_binds_every_market_confirmation_whatever_its_date() -> None:
    check_sealed_length(spec())  # exploration : elle ne lit jamais ce segment
    for registered_at in (datetime(2020, 1, 1, tzinfo=UTC), datetime(2026, 12, 16, tzinfo=UTC), V2_AT):
        with pytest.raises(SealedSegmentTooShortError, match="119"):  # une date reculée ne lève rien
            check_sealed_length(sealed_spec(119, registered_at=registered_at))
    with pytest.raises(SealedSegmentTooShortError):  # une confirmation technique consommerait les mêmes prix
        check_sealed_length(sealed_spec(5, claim="TECHNICAL"))


def test_a_market_confirmation_without_a_sealed_segment_is_refused() -> None:
    """Par le contrat, puis par la règle elle-même et par le registre si une copie sans contrôle lui parvenait."""
    for claim in ("MARKET", "TECHNICAL"):
        with pytest.raises(ValidationError, match="exige un segment scellé"):
            sealed_spec(120, split=None, claim=claim)
        whole = sealed_spec(120, claim=claim, futility_rule="none")
        bare = whole.model_copy(update={"split": None, "spec_sha256": None})
        with pytest.raises(SealedSegmentTooShortError, match="sans segment scellé"):
            check_sealed_length(bare)
        with pytest.raises(SealedSegmentTooShortError, match="sans segment scellé"):
            PgLabRegistry(cast(Engine, NoDatabase())).register_experiment(bare)


def test_a_simulated_confirmation_has_no_minimum(tmp_path: Path) -> None:
    check_sealed_length(Lab(tmp_path).spec(purpose="CONFIRMATORY", registered_at=V2_AT))


class NoDatabase:
    """Toute lecture d'attribut est un échec : le refus précède la base."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"base touchée : {name}")


def test_the_registry_refuses_a_short_segment_before_touching_the_database() -> None:
    registry = PgLabRegistry(cast(Engine, NoDatabase()))
    for registered_at in (datetime(2020, 1, 1, tzinfo=UTC), V2_AT):
        with pytest.raises(SealedSegmentTooShortError, match="119"):
            registry.register_experiment(sealed_spec(119, futility_rule="none", registered_at=registered_at))
    with pytest.raises(AssertionError, match="base touchée"):  # témoin : au minimum, l'enregistrement va à la base
        registry.register_experiment(sealed_spec(120, futility_rule="none"))


# --- compte exact, avant l'exposition --------------------------------------------------------------------------------


@pytest.fixture
def lab(tmp_path: Path) -> SealedLab:
    return SealedLab(tmp_path)


def beyond_the_data(lab: SealedLab, days: int = 400) -> dict[str, Any]:
    """Séparation dont le segment scellé déborde du jeu : 120 jours au calendrier, bien moins dans les données."""
    split = lab.confirmation(TrendLike.name).split
    assert split is not None
    return {"split": split.model_copy(update={"end": split.end + timedelta(days=days)})}


def test_a_segment_short_in_the_data_is_refused_before_any_exposure_and_reads_no_price(
    lab: SealedLab, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_price(*_: Any, **__: Any) -> Any:
        raise AssertionError("prix lus")

    monkeypatch.setattr(runner, "load_dataset_bars", no_price)
    finalist = lab.finalist(TrendLike.name, **beyond_the_data(lab))
    check_sealed_length(finalist.request.spec)  # le calendrier seul ne le voit pas
    with pytest.raises(ValidationRuleError, match=r"\d+ jours de trading dans les données.*120"):
        lab.circuit([finalist])
    assert lab.recorder.exposures == []
    assert "record_session_exposures" not in lab.recorder.calls
    assert [result.status for result, _ in lab.recorder.results] == ["ABORTED"]


def test_the_count_ignores_sundays_and_days_without_a_bar(lab: SealedLab, monkeypatch: pytest.MonkeyPatch) -> None:
    request = lab.confirmation_request(sealed_spec_for(lab))
    split = request.spec.split
    assert split is not None
    first = split.validation_end
    asked = [first + timedelta(days=n, hours=22) for n in range(14) if n != 1]  # mardi sans barre ; dimanches présents
    monkeypatch.setattr(sealed_module, "dataset_open_times", lambda *_, **__: asked)
    assert sealed_module.sealed_trading_days(request, catalog=lab.catalog, clock=lab.clock) == 9


def sealed_spec_for(lab: SealedLab) -> ExperimentSpec:
    first = lab.confirmation(TrendLike.name).split
    assert first is not None
    monday = datetime.combine(first.start.date() + timedelta(days=7 - first.start.weekday()), datetime.min.time(), UTC)
    end = monday + timedelta(days=14)
    split = {"train_end": first.start + timedelta(hours=1), "validation_end": monday, "end": end}
    return lab.confirmation(TrendLike.name, split=first.model_copy(update=split))


def test_the_count_is_the_one_of_the_bars(lab: SealedLab) -> None:
    request = lab.confirmation_request(sealed_spec_for(lab))
    split = request.spec.split
    assert split is not None
    bars = feed.load_dataset_bars(
        lab.catalog, request.spec.datasets[0], start=split.validation_end, end=split.end, clock=lab.clock
    )
    days: set[date] = {b.open_time_utc.astimezone(UTC).date() for b in bars}
    expected = sum(day.weekday() < 5 for day in days)
    assert expected == 10
    assert sealed_module.sealed_trading_days(request, catalog=lab.catalog, clock=lab.clock) == expected


def test_the_opening_times_are_read_without_any_price_column(lab: SealedLab, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []
    real = feed._select

    def spy(*args: Any, columns: str, **kwargs: Any) -> Any:
        asked.append(columns)
        return real(*args, columns=columns, **kwargs)

    monkeypatch.setattr(feed, "_select", spy)
    request = lab.confirmation_request(sealed_spec_for(lab))
    assert sealed_module.sealed_trading_days(request, catalog=lab.catalog, clock=lab.clock) > 0
    assert asked == ["DISTINCT open_time_utc"]


def test_the_circuit_runs_on_a_segment_of_the_minimum_length(tmp_path: Path) -> None:
    """De bout en bout, durée comprise : 120 jours de barres H1 passent, 119 sont refusés avant l'exposition."""
    lab = SealedLab(tmp_path, timeframe="H1", bars=24 * 121)
    hourly = dataclasses.replace(BREAKOUT, timeframe="H1")
    first = lab.descriptor.period_start
    whole = lab.confirmation(TrendLike.name).split
    assert whole is not None

    def finalist(days: int) -> Finalist:
        opening = first + timedelta(days=1)  # un mardi : ``days`` jours de semaine plus loin
        end = opening + timedelta(days=7 * (days // 5) + days % 5)
        split = whole.model_copy(
            update={"train_end": first + timedelta(hours=1), "validation_end": opening, "end": end}
        )
        item = lab.finalist(TrendLike.name, split=split)
        request = dataclasses.replace(
            item.request,
            strategy_factory=lambda seed: TrendLike(seed, hourly),
            strategy_config=hourly.as_config(),
            execution_timeframe="H1",
        )
        return dataclasses.replace(item, request=request)

    with pytest.raises(SealedSegmentTooShortError, match="119"):
        lab.circuit([finalist(119)])
    assert lab.recorder.calls == []
    session = lab.circuit([finalist(120)])
    assert sealed_module.sealed_trading_days(finalist(120).request, catalog=lab.catalog, clock=lab.clock) == 120
    assert [e.role for e in lab.recorder.exposures] == ["CONFIRMATION"]
    assert [r.result.status for r in session.reports] == ["COMPLETED"]
    assert session.decisions[0].decision != "SUPPORTED"


# --- ouverture fermée ------------------------------------------------------------------------------------------------


def test_a_sealed_session_is_always_refused_before_anything_is_recorded(lab: SealedLab) -> None:
    finalists = [lab.finalist(TrendLike.name), lab.finalist(MeanLike.name)]
    context: dict[str, Any] = {"recorder": lab.recorder, "catalog": lab.catalog, "clock": lab.clock}
    for arguments in ((finalists,), ([],), ()):
        with pytest.raises(ValidationRuleError, match=CLOSED):
            run_sealed_session(*arguments, **context)
    assert (lab.recorder.calls, lab.recorder.runs, lab.recorder.exposures) == ([], [], [])
    assert not lab.journals.exists()


def test_a_lone_confirmation_on_market_data_is_refused_before_anything_is_recorded(lab: SealedLab) -> None:
    context: dict[str, Any] = {"recorder": lab.recorder, "catalog": lab.catalog, "clock": lab.clock}
    for claim in ("MARKET", "TECHNICAL"):
        spec_ = lab.confirmation(TrendLike.name, claim=claim)
        for session_id in (None, uuid4()):  # un lot de séance, champ public, ne lève rien
            request = lab.confirmation_request(spec_, session_id=session_id)
            with pytest.raises(BacktestError, match=CLOSED):
                lab.run(request)
            with pytest.raises(BacktestError, match=CLOSED):
                runner.prepare_backtest(request, repository=repository_root(), **context)
    assert (lab.recorder.calls, lab.recorder.runs, lab.recorder.exposures) == ([], [], [])


def test_an_exploration_on_the_same_data_still_runs(lab: SealedLab) -> None:
    report = lab.run(lab.request(spec=lab.spec(data_origins=(DataOrigin.EXTERNAL_HISTORICAL,))))
    assert (report.result.status, report.exposure.role) == ("COMPLETED", "EXPLORATION")


def _names(tree: ast.AST) -> list[str]:
    """Identifiants, attributs, imports et textes : aucun chemin détourné vers la fonction interne n'échappe."""
    found: list[str] = []
    for node in ast.walk(tree):
        match node:
            case ast.Name(id=name) | ast.Attribute(attr=name) | ast.FunctionDef(name=name) | ast.alias(name=name):
                found.append(name)
            case ast.Constant(value=str(value)):
                found.append(value)
    return found


def test_nothing_in_the_product_calls_the_internal_circuit() -> None:
    """Liste fermée : dans ``src``, la fonction interne n'est nommée que par sa définition, une seule fonction consigne
    les expositions d'une séance, et l'ouverture d'une confirmation de marché ne se nomme que dans deux modules."""
    circuit: dict[str, int] = {}
    writers: dict[str, int] = {}
    doors: dict[str, set[str]] = {"_prepare_sealed": set(), "_record_run": set(), "run_prepared": set()}
    for path in SRC.rglob("*.py"):
        name = path.relative_to(SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = _names(tree)
        if count := sum(CIRCUIT in item for item in names):
            circuit[name] = count
        for door, files in doors.items():
            if any(door in item for item in names):
                files.add(name)
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
        if count := sum(cast(ast.Attribute, call.func).attr == "record_session_exposures" for call in calls):
            writers[name] = count
    assert circuit == {"lab/backtest/sealed.py": 1}
    assert writers == {"lab/backtest/sealed.py": 1}
    assert doors == {
        "_prepare_sealed": {"lab/backtest/runner.py", "lab/backtest/sealed.py"},
        "_record_run": {"lab/backtest/runner.py"},
        "run_prepared": {"lab/backtest/runner.py", "lab/backtest/sealed.py"},
    }
    assert CIRCUIT not in sealed_module.__all__


# --- aucune façon d'abaisser le minimum ------------------------------------------------------------------------------


def test_market_data_declared_simulated_is_refused_before_anything_is_recorded(lab: SealedLab) -> None:
    """Déclarer ``SIMULATED`` des données de marché ne lève rien : le contrat, puis le catalogue le contredisent."""
    truth = dataset_ref(lab.descriptor)
    lie = {**truth.model_dump(), "data_origin": DataOrigin.SIMULATED}
    with pytest.raises(ValidationError, match="source de prix SIMULATED"):
        DatasetRef.model_validate(lie)
    forged = DatasetRef.model_validate({**lie, "price_source": "sim-forged-feed"})
    parameters = fx_parameters("sim-forged-feed")
    changes: dict[str, Any] = {
        "claim": "TECHNICAL",
        "datasets": (forged,),
        "cost_assumptions": cost_assumptions_text([parameters]),
    }
    with pytest.raises(ValidationError, match="data_origins"):  # l'origine déclarée est celle des jeux cités
        lab.confirmation(TrendLike.name, **{**changes, "datasets": (truth,)}, data_origins=(DataOrigin.SIMULATED,))
    spec_ = lab.confirmation(TrendLike.name, **changes, data_origins=(DataOrigin.SIMULATED,))
    assert not confirms_on_market_data(spec_)  # le mensonge passe ce filtre ; le catalogue l'arrête
    context: dict[str, Any] = {"recorder": lab.recorder, "catalog": lab.catalog, "clock": lab.clock}
    for session_id in (None, uuid4()):
        request = lab.confirmation_request(spec_, instruments={SIM_SYMBOL: parameters}, session_id=session_id)
        with pytest.raises(DatasetQualityError, match="autre contenu"):
            lab.run(request)
        with pytest.raises(DatasetQualityError, match="autre contenu"):
            runner.prepare_backtest(request, repository=repository_root(), **context)
        with pytest.raises(BacktestError, match="ne correspond pas"):  # le compte des jours non plus
            sealed_module.sealed_trading_days(request, catalog=lab.catalog, clock=lab.clock)
    assert (lab.recorder.calls, lab.recorder.runs, lab.recorder.exposures) == ([], [], [])


def test_a_backdated_finalist_short_in_the_data_is_refused_before_any_exposure(lab: SealedLab) -> None:
    changes = {**beyond_the_data(lab), "registered_at": datetime(2020, 1, 1, tzinfo=UTC)}
    with pytest.raises(ValidationRuleError, match=r"\d+ jours de trading dans les données.*120"):
        lab.circuit([lab.finalist(TrendLike.name, **changes)])
    assert lab.recorder.exposures == []


RUN = ("request", "recorder", "catalog", "clock", "repository")
PARAMETERS: dict[FunctionType, tuple[str, ...]] = {
    cast(FunctionType, function): names
    for function, names in (
        (check_sealed_length, ("spec",)),
        (confirms_on_market_data, ("spec",)),
        (weekdays_within, ("start", "end")),
        (PgLabRegistry.__init__, ("self", "engine")),
        (PgLabRegistry.register_experiment, ("self", "spec")),
        (run_sealed_session, ("_", "__")),
        (sealed_module.sealed_trading_days, ("request", "catalog", "clock")),
        (sealed_module._check_trading_days, ("prepared", "catalog", "clock")),
        (sealed_module._sealed_circuit, ("finalists", *RUN[1:], "journal_root", "bound")),
        (runner.open_run, (*RUN, "config")),
        (runner.prepare_backtest, RUN),
        (runner.run_backtest_experiment, (*RUN, "journal_root", "bound")),
    )
}
"""Liste fermée des paramètres de tout le chemin : aucun ne porte le minimum. ``bound`` porte les seuils de validation,
que le compte des jours ne lit pas ; son type refuse de toute façon moins de 120."""
REQUEST_FIELDS = {
    "spec",
    "strategy_factory",
    "strategy_config",
    "instruments",
    "execution_timeframe",
    "sizing",
    "phase",
    "xm_measurements",
    "xm_measurement_absences",
    "server_day",
    "session_id",
    "declared_xm_costs",
}
MINIMUM = "SEALED_TRADING_DAYS_MIN"
SETTING_READERS = {"os", "environ", "getenv", "yaml", "tomllib", "json", "load_validation_config", "open", "read_text"}


def test_no_parameter_of_the_path_carries_the_minimum() -> None:
    found = {function: tuple(inspect.signature(function).parameters) for function in PARAMETERS}
    assert found == PARAMETERS
    assert {field.name for field in dataclasses.fields(runner.BacktestRequest)} == REQUEST_FIELDS


def test_the_minimum_is_one_literal_that_nothing_reads_from_a_setting() -> None:
    """Dans ``src`` : une seule affectation, un nombre écrit ; trois modules le nomment ; les deux qui l'appliquent ne
    lisent ni environnement, ni fichier, ni configuration."""
    named: set[str] = set()
    values: list[tuple[str, object]] = []
    for path in SRC.rglob("*.py"):
        name = path.relative_to(SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if any(MINIMUM in item for item in _names(tree)):
            named.add(name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == MINIMUM and not isinstance(node.ctx, ast.Load):
                values.append((name, None))
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == MINIMUM:
                assert isinstance(node.value, ast.Constant)
                values.append((name, node.value.value))
    owner, user = "lab/registry/sealed_segment.py", "lab/backtest/sealed.py"
    assert named == {owner, "lab/registry/__init__.py", user}
    assert sorted(values, key=str) == [(owner, 120), (owner, None)]  # la valeur, et sa seule affectation
    for name in (owner, user):
        tree = ast.parse((SRC / name).read_text(encoding="utf-8"))
        modules = {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        assert not SETTING_READERS & {*_names(tree), *modules}
