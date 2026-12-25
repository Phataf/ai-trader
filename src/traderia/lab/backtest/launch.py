"""Lancement d'une exploration : des agrégats à l'écran, tout le reste dans le dossier de sortie du propriétaire.

- **Écran** : une liste fermée de lignes. Jamais une valeur de barre, un trade, une date de trade, un meilleur ou un
  pire trade. Un indicateur absent de ``_result_line`` ne s'affiche pas. Sous 30 trades dans un seul scénario, seuls les
  nombres s'affichent : les scénarios partagent leurs trades, et les autres laisseraient deviner celui qu'on masque.
- **Erreurs** : leur type et la fonction où elles surviennent (``error_without_text``), ni texte, ni cause, ni trace.
  Le texte entier va dans ``erreur.txt``.
- **Sorties** : ``resultat.json``, les journaux de trades, ``erreur.txt`` et ``technique.txt`` (ce que le code a écrit
  par Python sur les deux sorties). L'écran n'en donne que le nom et l'empreinte. Une bibliothèque native qui écrirait
  sans passer par Python n'est pas retenue ici, ni un journal structuré configuré avant l'appel : il garde son flux.
- **Refus** avant tout enregistrement et toute lecture de barre. Les données de marché en font partie, sans option pour
  passer outre : la décision sur les coûts et sur la base qui garde la trace n'est pas prise.
  Une période qui touche les jours scellés a son propre refus, avant celui-là (``lab.research_period``).

Ce module ne choisit ni la base ni les fichiers : l'appelant donne le registre, le catalogue et le dossier.
"""

from __future__ import annotations

import io
import traceback
from collections.abc import Callable, Mapping
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from typing import Final, Literal

from pydantic import JsonValue

from traderia.core.contracts import DataOrigin
from traderia.core.ports import Clock
from traderia.lab.data import DatasetCatalog
from traderia.lab.data.catalog import file_sha256
from traderia.lab.research_period import PERIOD_REFUSALS, PeriodRefusal, on_market_data, period_refusal
from traderia.lab.validation.config import WalkForwardDefaults

from .costs import RunScenario
from .instruments import is_xm_history
from .metrics import summarize, trade_count
from .records import RunOutcome
from .runner import (
    BacktestRequest,
    ExperimentRecorder,
    error_without_text,
    read_window,
    run_backtest_experiment,
)
from .walkforward import WalkForwardRequest

DONE: Final = 0
STOPPED: Final = 1
REFUSED: Final = 2
SCREEN_MIN_TRADES: Final = 30

REFUSALS: Final[Mapping[str, str]] = {
    "MARKET_DATA": "données de marché, et la décision sur les coûts et sur la base qui garde la trace n'est pas prise",
    "CONFIRMATION": "une exploration seulement ; le segment scellé est fermé",
    "OUTPUT_IN_REPOSITORY": "dossier de sortie dans un dépôt",
    "OUTPUT_NOT_EMPTY": "dossier de sortie déjà rempli, ou qui n'est pas un dossier",
    "DATASET": "jeu altéré, différent de celui que cite l'expérience, d'une autre unité, ou plus court que la fenêtre",
    "WALK_FORWARD_SHORT": "découpage plus court que celui du protocole de validation",
    **PERIOD_REFUSALS,
}
COST_NAMES: Final[Mapping[str, str]] = {
    "margin_rate": "marge",
    "spread_floor_points": "plancher de spread",
    "commission_per_lot_per_side": "commission",
    "slippage_points": "glissement",
    "swap_long_points": "swap à l'achat",
    "swap_short_points": "swap à la vente",
    "rollover_utc_minute": "minute des swaps",
    "swap_triple_weekday": "jour du swap triple",
    "liquidity_lots_per_fill": "liquidité",
}
SCENARIO_NAMES: Final[Mapping[RunScenario, str]] = {
    "GROSS": "Sans coûts",
    "REALISTIC": "Coûts réalistes",
    "SPREAD_STRESS": "Spreads majorés",
    "COST_MARKUP": "Coûts majorés",
    "COMBINED_STRESS": "Spreads et coûts majorés",
}


class _RefusedError(Exception):
    """Refus d'un lancement ; son seul contenu est un code de ``REFUSALS``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def launch_backtest(
    request: BacktestRequest,
    *,
    recorder: ExperimentRecorder,
    catalog: DatasetCatalog,
    clock: Clock,
    repository: Path,
    output: Path,
    say: Callable[[str], None],
) -> int:
    """Lance l'exploration et rend 0 (terminée), 1 (arrêtée par une erreur) ou 2 (refusée avant toute lecture)."""
    try:
        _check_request(request, output)
        output.mkdir(parents=True, exist_ok=True)
        code, lines = _run(
            request, recorder=recorder, catalog=catalog, clock=clock, repository=repository, output=output
        )
    except _RefusedError as refusal:
        code, lines = REFUSED, [f"Refus {refusal.code} : {REFUSALS[refusal.code]}. Aucune barre lue, rien au registre."]
    # Frontière de la commande : laisser remonter l'erreur afficherait son texte, qui peut citer un prix.
    except (Exception, KeyboardInterrupt, SystemExit) as error:
        code, lines = STOPPED, [f"Arrêt : {error_without_text(error)}. Fichiers de sortie incomplets."]
    for line in lines:
        say(line)
    return code


def _origins(request: BacktestRequest) -> set[DataOrigin]:
    return {*request.spec.data_origins, *(ref.data_origin for ref in request.spec.datasets)}


def _period_refusal(request: BacktestRequest) -> PeriodRefusal | None:
    origins = _origins(request)
    if not on_market_data(origins):
        return None
    return period_refusal(origins, *read_window(request.spec, request.phase))


def walk_forward_refusal(
    request: WalkForwardRequest, protocol: WalkForwardDefaults
) -> PeriodRefusal | Literal["WALK_FORWARD_SHORT"] | None:
    """Motif qui interdit un walk-forward sur des données de marché : la période, puis un découpage plus court que le
    protocole. Aucun programme ne lance encore de walk-forward ; celui qui viendra appelle cette fonction d'abord."""
    if not on_market_data(_origins(request.backtest)):
        return None
    if refusal := _period_refusal(request.backtest):
        return refusal
    scheme = request.scheme
    asked = (scheme.train_trading_days, scheme.test_trading_days, scheme.embargo_trading_days)
    required = (protocol.train_trading_days, protocol.test_trading_days, protocol.embargo_trading_days)
    short = any(days < least for days, least in zip(asked, required, strict=True))
    return "WALK_FORWARD_SHORT" if short else None


def _check_request(request: BacktestRequest, output: Path) -> None:
    period = _period_refusal(request)
    if period == "SEALED_DAYS":
        raise _RefusedError(period)
    if _origins(request) != {DataOrigin.SIMULATED} or any(
        is_xm_history(parameters, DataOrigin.SIMULATED) for parameters in request.instruments.values()
    ):
        raise _RefusedError("MARKET_DATA")
    if period is not None:  # sans effet tant que ``MARKET_DATA`` refuse tout ; tient le jour où il est levé
        raise _RefusedError(period)
    if request.phase != "EXPLORATION":
        raise _RefusedError("CONFIRMATION")
    target = output.resolve()
    if any((folder / ".git").exists() for folder in (target, *target.parents)):
        raise _RefusedError("OUTPUT_IN_REPOSITORY")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise _RefusedError("OUTPUT_NOT_EMPTY")


def _check_datasets(request: BacktestRequest, catalog: DatasetCatalog) -> None:
    """Contrôles avancés avant l'exposition : un jeu altéré ou mal cité consommerait la période sans rien donner.

    Les barres sont dans l'unité d'exécution, jamais agrégées pour elle. Plusieurs jeux couvrent la fenêtre
    ensemble, sans se recouvrir ; un trou entre eux n'est pas refusé, aucun seuil n'étant décidé."""
    start, end = read_window(request.spec, request.phase)
    periods: dict[str, list[tuple[datetime, datetime]]] = {symbol: [] for symbol in request.instruments}
    for ref in request.spec.datasets:
        found = catalog.get(ref.dataset_id, ref.version)
        same = (found.content_sha256, found.data_origin, found.price_source) == (
            ref.content_sha256,
            ref.data_origin,
            ref.price_source,
        )
        usable = (found.kind, found.timeframe) == ("BARS", request.execution_timeframe)
        if not same or not usable or not set(ref.symbols) <= set(found.symbols):
            raise _RefusedError("DATASET")
        if catalog.verify(ref.dataset_id, ref.version):
            raise _RefusedError("DATASET")
        for symbol in set(ref.symbols) & set(periods):
            periods[symbol].append((found.period_start, found.period_end))
    for covered in periods.values():
        covered.sort()
        overlap = any(later[0] < earlier[1] for earlier, later in pairwise(covered))
        if not covered or overlap or covered[0][0] > start or covered[-1][1] < end:
            raise _RefusedError("DATASET")


def _run(
    request: BacktestRequest,
    *,
    recorder: ExperimentRecorder,
    catalog: DatasetCatalog,
    clock: Clock,
    repository: Path,
    output: Path,
) -> tuple[int, list[str]]:
    heard = io.StringIO()
    lines = _heading(request)
    try:
        with redirect_stdout(heard), redirect_stderr(heard):
            _check_datasets(request, catalog)
            report = run_backtest_experiment(
                request,
                recorder=recorder,
                catalog=catalog,
                clock=clock,
                repository=repository,
                journal_root=output / "trades",
            )
    except _RefusedError:
        raise
    # Même raison ; le texte entier va dans ``erreur.txt``, et le code rendu dit l'arrêt.
    except (Exception, KeyboardInterrupt, SystemExit) as error:
        code = STOPPED
        _write(output / "erreur.txt", "".join(traceback.format_exception(error)))
        lines.append(f"Arrêt : {error_without_text(error)}. Texte entier dans erreur.txt.")
    else:
        code = DONE
        _write(output / "resultat.json", report.result.model_dump_json())
        currency = next(iter(request.instruments.values())).account_currency
        lines += screen_lines(report.outcomes, currency)
    if heard.getvalue():
        _write(output / "technique.txt", heard.getvalue())
    files = sorted(path for path in output.rglob("*") if path.is_file())
    lines += [f"Fichier {path.relative_to(output).as_posix()} : {file_sha256(path)}" for path in files]
    return code, lines


def _write(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8", newline="\n")


def _heading(request: BacktestRequest) -> list[str]:
    spec = request.spec
    start, end = read_window(spec, request.phase)
    origins = ", ".join(sorted(origin.value for origin in spec.data_origins))
    lines = [f"Origine des données : {origins}. Exécution simulée, pas une mesure XM. Non admissible."]
    for symbol, parameters in sorted(request.instruments.items()):
        declared = set(parameters.declared_fields())
        sourced = set(parameters.sourced())
        groups = {"déclarés, non mesurés": declared, "tirés d'une source du courtier": sourced - declared}
        for title, names in groups.items():
            if shown := [label for name, label in COST_NAMES.items() if name in names]:
                lines.append(f"Coûts {symbol} {title} : {', '.join(shown)}.")
        if "liquidity_lots_per_fill" not in sourced:
            lines.append(f"Liquidité {symbol} : illimitée, hypothèse du moteur.")
    lines.append(
        f"Expérience {spec.experiment_id}, stratégie {spec.strategy_id} {spec.strategy_version}, exécution en "
        f"{request.execution_timeframe}."
    )
    lines += [f"Jeu {ref.dataset_id} {ref.version}, empreinte {ref.content_sha256}." for ref in spec.datasets]
    lines.append(f"Période lue (UTC) : {start:%Y-%m-%d} -> {end:%Y-%m-%d}.")
    return lines


def screen_lines(outcomes: Mapping[RunScenario, RunOutcome], currency: str) -> list[str]:
    """Une ligne par scénario : les agrégats, ou le nombre seul dès qu'un scénario compte moins de 30 trades."""
    counts = {name: trade_count(outcomes[name]) for name in SCENARIO_NAMES}
    if min(counts.values()) < SCREEN_MIN_TRADES:
        return [
            *(f"{SCENARIO_NAMES[name]} : {count} trades" for name, count in counts.items()),
            f"Moins de {SCREEN_MIN_TRADES} trades dans un scénario : seuls les nombres s'affichent.",
        ]
    return [
        _result_line(SCENARIO_NAMES[name], count, summarize(outcomes[name]), currency) for name, count in counts.items()
    ]


def _result_line(label: str, count: int, metrics: Mapping[str, JsonValue], currency: str) -> str:
    def number(name: str, digits: int, scale: int = 1) -> str:
        value = metrics[name]
        return "—" if value is None else f"{float(str(value)) * scale:.{digits}f}"

    return (
        f"{label} : {count} trades ; gain net {number('net_pnl', 2)} {currency} ; R moyen {number('mean_r', 3)} ; "
        f"gagnants {number('win_rate', 1, 100)} % ; perte maximale cumulée {number('max_drawdown_r', 2)} R ; "
        f"spread {number('spread_cost', 2)} ; glissement {number('slippage_cost', 2)} ; "
        f"commission {number('commission', 2)} ; swap {number('swap', 2)}"
    )
