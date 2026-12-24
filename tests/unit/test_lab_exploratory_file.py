"""Rapport exploratoire en fichier (format 1.0.0) : champs exacts, chaînes décimales, en-tête fixe, provenance SIMULATED
seulement, aucun verdict, aucun remplacement. Les trades sont fabriqués par le test : aucune mesure de marché."""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.unit.test_lab_backtest_runner import Lab
from tests.unit.test_lab_exploratory import BEFORE, sample
from traderia.core.contracts import DataOrigin
from traderia.core.ports import FixedClock
from traderia.lab.backtest import BacktestReport, BacktestRequest
from traderia.lab.backtest.exploratory import ExploratoryError
from traderia.lab.backtest.exploratory_file import (
    ExploratoryFileError,
    exploratory_document,
    write_exploratory_file,
)
from traderia.lab.validation import TradingCalendar

pytestmark = pytest.mark.unit

CLOCK = FixedClock(datetime(2026, 12, 22, 12, 0, tzinfo=UTC))
FIELDS = [
    "schema_version",
    "experiment_id",
    "result_id",
    "generated_at",
    "completed_at",
    "status",
    "data_origin",
    "admissibility",
    "header",
    "strategy",
    "start",
    "end",
    "trading_days",
    "trading_days_before_seen",
    "n_trades",
    "n_observations",
    "n_unit",
    "net_realistic",
    "net_spread_stress",
    "spread_multiplier",
    "subperiod_net",
    "mean_r",
    "currency",
    "dataset",
    "code_ref",
]
DECIMAL = re.compile(r"-?\d+(\.\d+)?")
Produced = tuple[BacktestRequest, BacktestReport, TradingCalendar]


def with_result(report: BacktestReport, **changes: Any) -> BacktestReport:
    return dataclasses.replace(report, result=report.result.model_copy(update=changes))


def clean(report: BacktestReport, dirty: bool = False) -> BacktestReport:
    """Le code du test est souvent modifié : l'état du dépôt est fixé ici, dans un sens ou dans l'autre."""
    code = report.result.reproducibility
    assert code is not None
    return with_result(report, reproducibility=code.model_copy(update={"code_dirty": dirty}))


@pytest.fixture(scope="module")
def produced(tmp_path_factory: pytest.TempPathFactory) -> Produced:
    lab = Lab(Path(tmp_path_factory.mktemp("exploratory-file")))
    request = lab.request()
    report, calendar = sample(lab.run(request))
    return request, clean(report), calendar


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    found = tmp_path / "rapports"
    found.mkdir()
    return found


def written(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def test_the_file_holds_exactly_the_agreed_fields(produced: Produced, folder: Path) -> None:
    request, report, calendar = produced
    path = write_exploratory_file(request, report, calendar, clock=CLOCK, folder=folder)
    assert written(folder) == [f"{report.result.result_id}.json"] == [path.name]
    content = path.read_bytes()
    assert b"\r" not in content and content.endswith(b"}\n")
    document = json.loads(content)
    assert list(document) == FIELDS  # ni « decision », ni chemin, ni texte libre
    assert (document["schema_version"], document["admissibility"]) == ("1.0.0", "NOT_ADMISSIBLE")
    assert (document["data_origin"], document["status"], document["n_unit"]) == ("SIMULATED", "COMPLETED", "TRADES")
    assert document["generated_at"] == "2026-12-22T12:00:00Z"
    assert document["start"] == "2024-01-08T00:00:00Z" and document["end"] == "2024-02-07T00:00:00Z"
    assert document["completed_at"].endswith("Z")
    assert document["strategy"] == {
        "strategy_id": request.spec.strategy_id,
        "version": request.spec.strategy_version,
        "timeframe": "M15",
    }
    reference = request.spec.datasets[0]
    assert document["dataset"] == {
        "dataset_id": reference.dataset_id,
        "version": reference.version,
        "content_sha256": reference.content_sha256,
    }
    assert re.fullmatch(r"[0-9a-f]{40}", document["code_ref"]) and document["currency"] == "USD"


def test_the_three_header_lines_are_fixed(produced: Produced) -> None:
    assert exploratory_document(*produced, clock=CLOCK)["header"] == [
        "Provenance des données : SIMULATED (données simulées, preuve technique du circuit, jamais une mesure XM).",
        "Rapport exploratoire, non admissible",
        "Ce rapport ne prouve aucune rentabilité réelle.",
    ]


def test_amounts_are_plain_decimal_strings_and_the_thirds_add_up(produced: Produced) -> None:
    document: dict[str, Any] = exploratory_document(*produced, clock=CLOCK)
    thirds = document["subperiod_net"]
    amounts = [document[name] for name in ("net_realistic", "net_spread_stress", "spread_multiplier", "mean_r")]
    assert all(isinstance(text, str) and DECIMAL.fullmatch(text) for text in [*amounts, *thirds])
    assert len(thirds) == 3 and sum(map(Decimal, thirds)) == Decimal(document["net_realistic"]) == 40
    assert document["n_trades"] == 40


def test_a_large_or_tiny_amount_never_takes_an_exponent(produced: Produced) -> None:
    request, report, calendar = produced
    outcomes = {
        name: dataclasses.replace(
            outcome, trades=tuple(dataclasses.replace(trade, price_pnl=Decimal("1E+3")) for trade in outcome.trades)
        )
        for name, outcome in report.outcomes.items()
    }
    document = exploratory_document(request, dataclasses.replace(report, outcomes=outcomes), calendar, clock=CLOCK)
    assert document["net_realistic"] == "40000"


def test_no_trade_leaves_the_mean_empty_never_zero(produced: Produced) -> None:
    request, report, calendar = produced
    outcomes = {name: dataclasses.replace(outcome, trades=()) for name, outcome in report.outcomes.items()}
    document = exploratory_document(request, dataclasses.replace(report, outcomes=outcomes), calendar, clock=CLOCK)
    assert (document["n_trades"], document["mean_r"]) == (0, None)


REFUSED: list[tuple[str, Callable[[BacktestReport], BacktestReport]]] = [
    ("données SIMULATED seulement", lambda r: with_result(r, data_origins=(DataOrigin.EXTERNAL_HISTORICAL,))),
    (
        "données SIMULATED seulement",
        lambda r: with_result(r, data_origins=(DataOrigin.SIMULATED, DataOrigin.EXTERNAL_HISTORICAL)),
    ),
    ("résultat ABORTED", lambda r: with_result(r, status="ABORTED")),
    ("résultat ABANDONED", lambda r: with_result(r, status="ABANDONED", reproducibility=None)),
    ("code modifié", lambda r: clean(r, dirty=True)),
    ("n'est pas celle qui a produit", lambda r: with_result(r, experiment_id=r.result.result_id)),
]


@pytest.mark.parametrize(("reason", "change"), REFUSED)
def test_a_refusal_writes_nothing(
    produced: Produced, folder: Path, reason: str, change: Callable[[BacktestReport], BacktestReport]
) -> None:
    request, report, calendar = produced
    with pytest.raises(ExploratoryFileError, match=reason):
        write_exploratory_file(request, change(report), calendar, clock=CLOCK, folder=folder)
    assert written(folder) == []


def test_two_datasets_are_refused(produced: Produced) -> None:
    request, report, calendar = produced
    spec = request.spec.model_copy(update={"datasets": request.spec.datasets * 2})
    with pytest.raises(ExploratoryFileError, match="un seul jeu"):
        exploratory_document(dataclasses.replace(request, spec=spec), report, calendar, clock=CLOCK)


def test_the_embargo_of_the_seen_period_holds_for_files(produced: Produced, folder: Path) -> None:
    request, report, calendar = produced
    exposure = report.exposure.model_copy(update={"end": datetime(2025, 2, 3, tzinfo=UTC)})
    assert exposure.start == BEFORE[0]
    with pytest.raises(ExploratoryError, match="embargo"):
        write_exploratory_file(
            request, dataclasses.replace(report, exposure=exposure), calendar, clock=CLOCK, folder=folder
        )
    assert written(folder) == []


def test_a_report_is_never_replaced(produced: Produced, folder: Path) -> None:
    request, report, calendar = produced
    path = write_exploratory_file(request, report, calendar, clock=CLOCK, folder=folder)
    before = path.read_bytes()
    later = FixedClock(datetime(2026, 12, 23, tzinfo=UTC))
    with pytest.raises(ExploratoryFileError, match="déjà écrit"):
        write_exploratory_file(request, report, calendar, clock=later, folder=folder)
    assert path.read_bytes() == before and written(folder) == [path.name]


def test_an_unfinished_file_is_neither_read_nor_replaced(produced: Produced, folder: Path) -> None:
    request, report, calendar = produced
    part = folder / f"{report.result.result_id}.part"
    part.write_text("{", encoding="utf-8")
    with pytest.raises(ExploratoryFileError, match="déjà écrit"):
        write_exploratory_file(request, report, calendar, clock=CLOCK, folder=folder)
    assert written(folder) == [part.name] and part.read_text(encoding="utf-8") == "{"


def test_the_folder_exists_and_belongs_to_no_repository(produced: Produced, folder: Path) -> None:
    request, report, calendar = produced
    with pytest.raises(ExploratoryFileError, match="absent"):
        write_exploratory_file(request, report, calendar, clock=CLOCK, folder=folder / "ailleurs")
    (folder / ".git").mkdir()
    inside = folder / "rapports"
    inside.mkdir()
    with pytest.raises(ExploratoryFileError, match="dans un dépôt"):
        write_exploratory_file(request, report, calendar, clock=CLOCK, folder=inside)
    assert written(inside) == []
