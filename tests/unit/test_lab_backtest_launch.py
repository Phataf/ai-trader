"""Lancement d'une exploration : des agrégats à l'écran, jamais un prix ni un trade ; le reste dans des fichiers.

Données ``SIMULATED``, prix fictifs, registre en mémoire. La sortie standard et la sortie d'erreur sont contrôlées comme
les lignes rendues : une stratégie bavarde n'y écrit rien."""

from __future__ import annotations

import dataclasses
import inspect
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, get_args

import pyarrow.parquet as pq
import pytest

from tests.lab_backtest_support import SIM_SYMBOL, dataset_ref, repository_root
from tests.unit.test_lab_aborted_result_text import PRICE, RefusedValue, refuse_the_price
from tests.unit.test_lab_backtest_runner import Exploding, Lab
from tests.unit.test_lab_gate2 import trade
from traderia.core.contracts import DataOrigin
from traderia.lab.backtest import BacktestReport, BacktestRequest, RunScenario, feed, load_dataset_bars
from traderia.lab.backtest.instruments import COST_FIELDS
from traderia.lab.backtest.launch import (
    COST_NAMES,
    DONE,
    REFUSALS,
    REFUSED,
    SCENARIO_NAMES,
    SCREEN_MIN_TRADES,
    STOPPED,
    launch_backtest,
    screen_lines,
)
from traderia.lab.data import generate_simulated
from traderia.lab.data.simulated import SimulationParameters, VolatilityRegime

MONEY = r"-?\d+\.\d{2}"
RATIO = r"(-?\d+\.\d{1,3}|—)"
SCREEN = re.compile(
    "|".join(
        (
            r"Origine des données : SIMULATED\. Exécution simulée, pas une mesure XM\. Non admissible\.",
            r"Coûts SIMFX déclarés, non mesurés : [a-zàéè' ,]+\.",
            r"Liquidité SIMFX : illimitée, hypothèse du moteur\.",
            r"Expérience [0-9a-f-]{36}, stratégie [a-z0-9-]+ \d+\.\d+\.\d+, exécution en M15\.",
            r"Jeu [a-z0-9-]+ \d+\.\d+\.\d+, empreinte [0-9a-f]{64}\.",
            r"Période lue \(UTC\) : \d{4}-\d{2}-\d{2} -> \d{4}-\d{2}-\d{2}\.",
            rf"[A-Z][a-zéû ]+ : \d+ trades( ; gain net {MONEY} USD ; R moyen {RATIO} ; gagnants {RATIO} % ; "
            rf"perte maximale cumulée {RATIO} R ; spread {MONEY} ; glissement {MONEY} ; commission {MONEY} ; "
            rf"swap {MONEY})?",
            r"Moins de 30 trades dans un scénario : seuls les nombres s'affichent\.",
            r"Fichier [A-Za-z0-9/_.-]+ : [0-9a-f]{64}",
        )
    )
)
CLOSED_AT = datetime(2026, 1, 5, 12, 0, tzinfo=UTC)


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return Lab(tmp_path / "lab")


def launch(lab: Lab, request: BacktestRequest, output: Path) -> tuple[int, list[str]]:
    lines: list[str] = []
    code = launch_backtest(
        request,
        recorder=lab.recorder,
        catalog=lab.catalog,
        clock=lab.clock,
        repository=repository_root(),
        output=output,
        say=lines.append,
    )
    return code, lines


def refusal(code: str) -> str:
    return f"Refus {code} : {REFUSALS[code]}. Aucune barre lue, rien au registre."


def silent(capfd: pytest.CaptureFixture[str]) -> bool:
    captured = capfd.readouterr()
    return (captured.out, captured.err) == ("", "")


# --- écran d'un lancement terminé ------------------------------------------------------------------------------------


def test_a_finished_launch_shows_the_closed_list_and_no_price(
    lab: Lab, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "sortie"
    code, lines = launch(lab, lab.request(), output)
    assert code == DONE and silent(capfd)
    assert [line for line in lines if not SCREEN.fullmatch(line)] == []
    assert lines[0].startswith("Origine des données : SIMULATED")  # les mentions d'abord

    journals = sorted(output.rglob("*-trades.parquet"))
    assert len(journals) == len(get_args(RunScenario))
    seen = {str(row[name]) for path in journals for row in pq.read_table(path).to_pylist() for name in row}
    ref, split = lab.spec().datasets[0], lab.spec().split
    assert split is not None
    bars = load_dataset_bars(
        lab.catalog, ref, start=split.start, end=split.validation_end, clock=lab.clock, symbols=[SIM_SYMBOL]
    )
    seen |= {str(value) for bar in bars for value in (bar.open, bar.high, bar.low, bar.close)}
    precise = {value for value in seen if re.fullmatch(r"-?\d+\.\d{4,}", value)}
    assert precise  # témoin : il y a bien des prix à cacher
    screen = "\n".join(lines)
    assert [value for value in precise if value in screen] == []


def test_the_full_result_and_the_journals_go_to_files_named_with_their_digest(lab: Lab, tmp_path: Path) -> None:
    output = tmp_path / "sortie"
    _, lines = launch(lab, lab.request(), output)
    ((result, _),) = lab.recorder.results
    assert (output / "resultat.json").read_text(encoding="utf-8") == result.model_dump_json()
    files = {path.relative_to(output).as_posix() for path in output.rglob("*") if path.is_file()}
    assert {line.split(" ")[1] for line in lines if line.startswith("Fichier ")} == files


class Talking(Exploding):
    """Stratégie bavarde : elle écrit un prix sur les deux sorties."""

    def on_bar(self, view: Any, book: Any) -> Any:
        sys.stdout.write(f"sortie {PRICE}\n")
        sys.stderr.write(f"erreur {PRICE}\n")
        return self.inner.on_bar(view, book)


def test_what_a_library_or_a_strategy_prints_never_reaches_the_screen(
    lab: Lab, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    code, lines = launch(lab, lab.request(factory=Talking), tmp_path / "sortie")
    assert code == DONE and silent(capfd)
    assert PRICE not in "\n".join(lines)
    heard = (tmp_path / "sortie" / "technique.txt").read_text(encoding="utf-8")
    assert f"sortie {PRICE}" in heard and f"erreur {PRICE}" in heard


# --- seuil de 30 trades ----------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def report(tmp_path_factory: pytest.TempPathFactory) -> BacktestReport:
    world = Lab(Path(tmp_path_factory.mktemp("launch")))
    return world.run(world.request())


def with_counts(report: BacktestReport, counts: dict[RunScenario, int]) -> dict[RunScenario, Any]:
    return {
        name: dataclasses.replace(
            outcome, trades=tuple(trade(i, CLOSED_AT + timedelta(hours=i), "1") for i in range(counts.get(name, 40)))
        )
        for name, outcome in report.outcomes.items()
    }


def test_thirty_trades_everywhere_show_the_aggregates(report: BacktestReport) -> None:
    assert SCREEN_MIN_TRADES == 30
    lines = screen_lines(with_counts(report, dict.fromkeys(get_args(RunScenario), 30)), "USD")
    assert lines[1] == (
        "Coûts réalistes : 30 trades ; gain net 30.00 USD ; R moyen 0.100 ; gagnants 100.0 % ; perte maximale "
        "cumulée 0.00 R ; spread 0.00 ; glissement 0.00 ; commission 0.00 ; swap 0.00"
    )
    assert len(lines) == len(get_args(RunScenario))


@pytest.mark.parametrize("short", get_args(RunScenario))
def test_one_scenario_under_thirty_trades_leaves_only_the_counts(report: BacktestReport, short: RunScenario) -> None:
    """Les scénarios partagent leurs trades : montrer les autres laisserait deviner celui qu'on masque."""
    lines = screen_lines(with_counts(report, {short: 29}), "USD")
    assert lines[:-1] == [f"{label} : {29 if name == short else 40} trades" for name, label in SCENARIO_NAMES.items()]
    assert lines[-1] == "Moins de 30 trades dans un scénario : seuls les nombres s'affichent."


# --- erreurs ---------------------------------------------------------------------------------------------------------


def test_an_error_shows_its_type_and_its_place_only(
    lab: Lab, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "sortie"
    code, lines = launch(lab, lab.request(factory=RefusedValue), output)
    assert code == STOPPED and silent(capfd)
    screen = "\n".join(lines)
    assert "Arrêt : ValidationError (traderia.lab.backtest.engine, " in screen
    assert PRICE not in screen and "Traceback" not in screen
    assert PRICE in (output / "erreur.txt").read_text(encoding="utf-8")  # le propriétaire garde le texte entier
    ((result, _),) = lab.recorder.results
    assert result.status == "ABORTED" and PRICE not in result.model_dump_json()


def test_an_unreadable_quality_report_never_shows_its_content(
    lab: Lab, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    folder = lab.catalog.version_dir(lab.descriptor.dataset_id, lab.descriptor.version)
    (folder / "quality.json").write_text(f'"{PRICE}"', encoding="utf-8")
    code, lines = launch(lab, lab.request(), tmp_path / "sortie")
    assert code == STOPPED and silent(capfd)
    screen = "\n".join(lines)
    assert "Arrêt : DatasetQualityError (" in screen and PRICE not in screen
    assert PRICE in (tmp_path / "sortie" / "erreur.txt").read_text(encoding="utf-8")
    assert lab.recorder.calls == []  # rien n'a été enregistré ni lu


def test_a_bar_that_does_not_validate_never_shows_its_values(
    lab: Lab, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(feed, "Bar", lambda **_: refuse_the_price())
    code, lines = launch(lab, lab.request(), tmp_path / "sortie")
    assert code == STOPPED and silent(capfd)
    screen = "\n".join(lines)
    assert "Arrêt : ValidationError (traderia.lab.backtest.feed, " in screen and PRICE not in screen
    ((result, _),) = lab.recorder.results
    assert PRICE not in result.model_dump_json()


class Interrupted(Exploding):
    def on_bar(self, view: Any, book: Any) -> Any:
        raise KeyboardInterrupt(PRICE)


def test_a_keyboard_interruption_leaves_no_trace_on_the_screen(
    lab: Lab, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    code, lines = launch(lab, lab.request(factory=Interrupted), tmp_path / "sortie")
    assert code == STOPPED and silent(capfd)
    assert any(line.startswith("Arrêt : KeyboardInterrupt (") for line in lines) and PRICE not in "\n".join(lines)


class Leaving(Exploding):
    """Python écrit lui-même le message d'un ``SystemExit`` qui remonte jusqu'en haut."""

    def on_bar(self, view: Any, book: Any) -> Any:
        raise SystemExit(PRICE)


def test_a_program_exit_never_shows_its_message(lab: Lab, tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    code, lines = launch(lab, lab.request(factory=Leaving), tmp_path / "sortie")
    assert code == STOPPED and silent(capfd)
    assert any(line.startswith("Arrêt : SystemExit (") for line in lines) and PRICE not in "\n".join(lines)


@pytest.mark.parametrize("kind", [OSError, KeyboardInterrupt, SystemExit])
def test_a_failure_of_the_launch_itself_shows_no_text(
    lab: Lab,
    tmp_path: Path,
    kind: type[BaseException],
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    def refuse(*_: Any, **__: Any) -> None:
        raise kind(PRICE)

    monkeypatch.setattr(Path, "write_text", refuse)
    code, lines = launch(lab, lab.request(), tmp_path / "sortie")
    assert code == STOPPED and silent(capfd)
    assert f"Arrêt : {kind.__name__} (" in lines[-1] and PRICE not in "\n".join(lines)


# --- refus avant toute lecture ---------------------------------------------------------------------------------------


def of_market(origin: DataOrigin) -> Callable[[BacktestRequest], BacktestRequest]:
    return lambda r: dataclasses.replace(r, spec=r.spec.model_copy(update={"data_origins": (origin,)}))


def market_dataset(request: BacktestRequest) -> BacktestRequest:
    ref = request.spec.datasets[0].model_copy(update={"data_origin": DataOrigin.EXTERNAL_HISTORICAL})
    return dataclasses.replace(request, spec=request.spec.model_copy(update={"datasets": (ref,)}))


def broker_prices(request: BacktestRequest) -> BacktestRequest:
    instrument = request.instruments[SIM_SYMBOL].model_copy(update={"price_source": "xm-fictive-bid"})
    return dataclasses.replace(request, instruments={SIM_SYMBOL: instrument})


@pytest.mark.parametrize(
    ("change", "code"),
    [
        *((of_market(origin), "MARKET_DATA") for origin in DataOrigin if origin is not DataOrigin.SIMULATED),
        (market_dataset, "MARKET_DATA"),
        (broker_prices, "MARKET_DATA"),
        (lambda r: dataclasses.replace(r, phase="CONFIRMATION"), "CONFIRMATION"),
    ],
)
def test_a_refused_request_reads_and_writes_nothing(
    lab: Lab, tmp_path: Path, change: Callable[[BacktestRequest], BacktestRequest], code: str
) -> None:
    """Données de marché : refusées tant que la décision sur les coûts n'est pas prise."""
    output = tmp_path / "sortie"
    assert launch(lab, change(lab.request()), output) == (REFUSED, [refusal(code)])
    assert lab.recorder.calls == [] and not output.exists()


def test_the_output_folder_is_empty_and_outside_every_repository(lab: Lab, tmp_path: Path) -> None:
    (tmp_path / "depot" / ".git").mkdir(parents=True)
    (tmp_path / "plein").mkdir()
    (tmp_path / "plein" / "note.txt").write_text("déjà là", encoding="utf-8")
    (tmp_path / "fichier").write_text("un fichier", encoding="utf-8")
    for output, code in (
        (tmp_path / "depot" / "a" / "b", "OUTPUT_IN_REPOSITORY"),
        (tmp_path / "plein", "OUTPUT_NOT_EMPTY"),
        (tmp_path / "fichier", "OUTPUT_NOT_EMPTY"),
    ):
        status, lines = launch(lab, lab.request(), output)
        assert status == REFUSED and lines == [refusal(code)]
    assert lab.recorder.calls == [] and not (tmp_path / "depot" / "a").exists()


def cited(request: BacktestRequest, **changes: Any) -> BacktestRequest:
    ref = request.spec.datasets[0].model_copy(update=changes)
    return dataclasses.replace(request, spec=request.spec.model_copy(update={"datasets": (ref,)}))


def too_long(request: BacktestRequest) -> BacktestRequest:
    split = request.spec.split
    assert split is not None
    longer = split.model_copy(update={"start": split.start - timedelta(days=1)})
    return dataclasses.replace(request, spec=request.spec.model_copy(update={"split": longer}))


@pytest.mark.parametrize(
    "change",
    [
        lambda r: cited(r, content_sha256="0" * 64),
        lambda r: cited(r, price_source="sim-autre"),
        lambda r: cited(r, symbols=(SIM_SYMBOL, "AUTRE")),
        too_long,
        lambda r: dataclasses.replace(r, execution_timeframe="M5"),
        lambda r: dataclasses.replace(r, execution_timeframe="H1"),
    ],
    ids=["content", "source", "symbol", "window", "coarser", "finer"],
)
def test_a_dataset_that_is_not_the_one_cited_is_refused_before_the_registry(
    lab: Lab, tmp_path: Path, change: Callable[[BacktestRequest], BacktestRequest]
) -> None:
    """Le moteur verrait l'écart après l'exposition, ou pas du tout : période consommée pour rien."""
    code, lines = launch(lab, change(lab.request()), tmp_path / "sortie")
    assert code == REFUSED and lines == [refusal("DATASET")]
    assert lab.recorder.calls == []


@pytest.mark.parametrize(("earlier", "expected"), [(timedelta(0), DONE), (timedelta(days=1), REFUSED)])
def test_two_datasets_cover_the_window_together_without_overlapping(
    lab: Lab, tmp_path: Path, earlier: timedelta, expected: int
) -> None:
    first = lab.descriptor
    params = SimulationParameters(
        symbol=SIM_SYMBOL,
        timeframe="M15",
        start=first.period_end - earlier,
        bars=1000,
        initial_price=Decimal("1.10000"),
        digits=5,
        spread_points=12,
        regimes=(VolatilityRegime(label="calm", annual_volatility=0.06, mean_duration_bars=400),),
    )
    second, _ = generate_simulated(
        lab.catalog, params, seed=7, dataset_id="sim-backtest-next", version="1.0.0", title="suite", clock=lab.clock
    )
    assert second.price_source == first.price_source
    split = lab.spec().split
    assert split is not None
    half = second.period_start + (second.period_end - second.period_start) / 2
    both = split.model_copy(update={"validation_end": half, "end": second.period_end})
    spec = lab.spec(datasets=(dataset_ref(first), dataset_ref(second)), split=both)
    code, lines = launch(lab, lab.request(spec), tmp_path / "sortie")
    assert code == expected
    if expected == DONE:
        assert sum(line.startswith("Jeu ") for line in lines) == 2
    else:
        assert lines == [refusal("DATASET")] and lab.recorder.calls == []


def test_an_altered_dataset_is_refused_before_the_registry(lab: Lab, tmp_path: Path) -> None:
    data = lab.catalog.data_dir(lab.descriptor.dataset_id, lab.descriptor.version)
    altered = next(iter(sorted(data.rglob("*.parquet"))))
    altered.write_bytes(altered.read_bytes() + b"0")
    code, lines = launch(lab, lab.request(), tmp_path / "sortie")
    assert code == REFUSED and lines == [refusal("DATASET")]
    assert lab.recorder.calls == []


# --- rien ne se règle ------------------------------------------------------------------------------------------------


def test_no_parameter_forces_a_cost_a_threshold_or_a_refusal() -> None:
    names = ["request", "recorder", "catalog", "clock", "repository", "output", "say"]
    assert list(inspect.signature(launch_backtest).parameters) == names
    assert list(inspect.signature(screen_lines).parameters) == ["outcomes", "currency"]


def test_every_cost_and_every_scenario_has_a_name_on_the_screen() -> None:
    assert set(COST_NAMES) == {*COST_FIELDS, "liquidity_lots_per_fill"}
    assert tuple(SCENARIO_NAMES) == get_args(RunScenario)
