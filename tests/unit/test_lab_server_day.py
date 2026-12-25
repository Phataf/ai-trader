"""Début de journée des backtests. Test 1 : la journée par défaut, de 0 h à 24 h UTC, redonne exactement les résultats
d'avant (``docs/lab/debut-de-journee-conception.md``, § 8).

Les empreintes ci-dessous ont été mesurées avant tout changement du moteur, sur l'arbre e4bc17d (``main`` 1117159 et la
pile de qualité des jeux, fusionnée depuis). La stratégie témoin lit des barres ``D1`` : sans cela, le découpage des
journées pourrait changer sans qu'aucun résultat ne bouge. Les nombres à virgule sont arrondis à dix chiffres, pour que
Windows et Linux donnent la même empreinte.

Les trades se hachent sous une forme sans fuseau (``canonical_trade``) : leurs heures arrivent dans le fuseau de session
DuckDB, qui est celui de la machine, et une représentation brute en porterait le nom. Chaque champ de chaque trade
compte ; une heure garde son décalage, donc une machine décalée de l'UTC échoue toujours. Les empreintes
``trades-*`` ont été remesurées sous cette forme sur ``main`` (df2922c, base de la PR) et sur e4bc17d, avec
l'environnement verrouillé et toutes les options, sous trois fuseaux de session (celui de la machine, ``UTC`` et
``Etc/UTC``) : identiques."""

from __future__ import annotations

import dataclasses
import enum
import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Final
from uuid import UUID

import pytest

from tests.lab_backtest_support import CLOCK_START, D, MemoryRecorder, fx_parameters, simulated_dataset
from tests.unit import test_lab_backtest_runner as backtest
from tests.unit import test_lab_backtest_walkforward as walk_forward
from traderia.core.contracts import ExperimentResult
from traderia.core.ports import FixedClock
from traderia.lab.backtest import BreakoutParameters, BreakoutWitness, aggregate
from traderia.lab.backtest.feed import BarSeries, load_dataset_bars
from traderia.lab.backtest.records import TradeRecord
from traderia.lab.data import DatasetCatalog
from traderia.lab.registry.reproducibility import RESULT_IDENTITY_FIELDS

EXPERIMENT: Final = UUID("01234567-89ab-7def-8123-456789abcdef")
DAILY: Final = BreakoutParameters(
    timeframe="M15", lookback=16, trend_timeframe="D1", trend_lookback=3, target_ranges=D(3)
)
GOLDEN: Final[dict[str, str]] = {
    "days-7": "26ecc3d8e7841e27",
    "trades-7": "fa4c38e7f35a7188",
    "result-7": "a33456129bbe417a",
    "config-7": "427c7e56a9b0e83a",
    "cost_assumptions-7": "376b7930afd4d7a1",
    "days-8": "263f83c2863f316f",
    "trades-8": "d97ecc5c45851e92",
    "result-8": "88150ecf0d450c28",
    "config-8": "7e2357f98ffe072b",
    "cost_assumptions-8": "4a23f3d931283c39",
    "days-9": "9b555d891f3e85ec",
    "trades-9": "9958b37ba35aef3a",
    "result-9": "70732fa92cd25b29",
    "config-9": "88a1005589e89515",
    "cost_assumptions-9": "ce7f59f1ee495c86",
    "result-walk": "9d20427e06a93767",
    "config-walk": "65f7bcc86aee1c00",
}


def rounded(value: object) -> object:
    if isinstance(value, float):
        return f"{value:.10g}"
    if isinstance(value, dict):
        return {key: rounded(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [rounded(item) for item in value]
    return value


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(rounded(value), sort_keys=True, default=str).encode()).hexdigest()[:16]


def canonical_value(value: object) -> object:
    """Forme sans fuseau d'un champ de trade ; tout type non prévu lève ``TypeError``, rien n'est accepté en silence."""
    if isinstance(value, enum.Enum):
        return canonical_value(value.value)
    if isinstance(value, datetime):
        offset = value.utcoffset()
        if offset is None:
            raise TypeError("heure sans fuseau dans un trade")
        return [value.astimezone(UTC).isoformat(), offset.total_seconds()]
    if isinstance(value, Decimal | UUID):
        return str(value)  # un ``Decimal`` garde son exposant
    if value is None or isinstance(value, bool | int | str):
        return value
    raise TypeError(f"type non prévu dans un trade : {type(value).__name__}")


def canonical_trade(trade: TradeRecord) -> dict[str, object]:
    """Tous les champs de ``TradeRecord``, y compris ceux qui s'y ajouteront."""
    return {field.name: canonical_value(getattr(trade, field.name)) for field in dataclasses.fields(TradeRecord)}


def trades_digest(trades: dict[str, list[dict[str, object]]]) -> str:
    """Sans ``default=str`` : une valeur que JSON ne sait pas écrire fait échouer le test."""
    return hashlib.sha256(json.dumps(trades, sort_keys=True).encode()).hexdigest()[:16]


def numbers(result: ExperimentResult) -> str:
    """Tout le résultat, sauf ce qui change à chaque exécution, ``server_day_measured`` et ``data_quality_resolved`` :
    ces clés, écrites explicitement depuis qu'elles sont obligatoires, sont vérifiées à part (vraies : jour par défaut
    hors historique XM, aucun défaut de données ouvert) ; ``gate2``, écrite depuis l'ADR 0036, amendement 1, l'est dans
    ``test_lab_gate2_record.py`` ; tout le reste doit égaler ``main``."""
    assert result.metrics["server_day_measured"] is True
    assert result.metrics["data_quality_resolved"] is True
    written = {"server_day_measured", "data_quality_resolved", "gate2"}
    document: dict[str, Any] = result.model_dump(mode="json")
    document["metrics"] = {key: value for key, value in document["metrics"].items() if key not in written}
    return digest({key: value for key, value in document.items() if key not in RESULT_IDENTITY_FIELDS})


def configuration(result: ExperimentResult) -> str:
    """Empreinte de la configuration exécutée. La version du moteur y figure ; un walk-forward ne l'écrit que là."""
    assert result.reproducibility is not None
    return result.reproducibility.config_sha256[:16]


def exploration(root: Path, seed: int) -> dict[str, str]:
    lab = backtest.Lab.__new__(backtest.Lab)
    lab.catalog = DatasetCatalog(root / "catalog")
    lab.descriptor = simulated_dataset(lab.catalog, seed=seed, bars=4000)
    lab.instrument = fx_parameters(lab.descriptor.price_source)
    lab.recorder = MemoryRecorder(lab.catalog)
    lab.journals = root / "journals"
    lab.clock = FixedClock(CLOCK_START)
    request = lab.request(
        spec=lab.spec(experiment_id=EXPERIMENT),
        factory=lambda value: BreakoutWitness(value, DAILY),
        strategy_config=DAILY.as_config(),
    )
    report = lab.run(request)
    assert request.spec.split is not None
    bars = load_dataset_bars(
        lab.catalog,
        request.spec.datasets[0],
        start=request.spec.split.start,
        end=request.spec.split.end,
        clock=lab.clock,
    )
    days = aggregate(BarSeries(bars), "D1")
    return {
        "days": digest([b.model_dump(mode="json") for b in days.bars]),
        "trades": trades_digest(
            {name: [canonical_trade(t) for t in outcome.trades] for name, outcome in report.outcomes.items()}
        ),
        "result": numbers(report.result),
        "config": configuration(report.result),
        "cost_assumptions": digest(request.spec.cost_assumptions),
    }


@pytest.mark.parametrize("seed", [7, 8, 9])
def test_the_default_day_gives_the_backtest_of_main(tmp_path: Path, seed: int) -> None:
    found = {f"{name}-{seed}": value for name, value in exploration(tmp_path, seed).items()}
    assert found == {key: value for key, value in GOLDEN.items() if key.endswith(f"-{seed}")}


def walk(root: Path) -> dict[str, str]:
    lab = walk_forward.Lab(root)
    report = lab.run(
        lab.request(
            spec=lab.spec(experiment_id=EXPERIMENT),
            strategy_factory=lambda seed: BreakoutWitness(seed, DAILY),
            strategy_config=DAILY.as_config(),
        )
    )
    return {"result-walk": numbers(report.result), "config-walk": configuration(report.result)}


def test_the_default_day_gives_the_walk_forward_of_main(tmp_path: Path) -> None:
    assert walk(tmp_path) == {key: value for key, value in GOLDEN.items() if key.endswith("-walk")}
