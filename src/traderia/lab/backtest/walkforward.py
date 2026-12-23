"""Walk-forward d'une stratégie sur la région de développement (jalon 2.4, incrément 5).

Ordre imposé : demande vérifiée (comme ``run_backtest_experiment``) ; exécution consignée ; **une** exposition
``EXPLORATION`` de toute la région de développement ``[split.start, split.validation_end)`` consignée avant toute
lecture (le calendrier des jours de trading se lit dans les barres : H-VAL-01) ; fenêtres de ``validation.splits``,
embargo de fin de région compris, jamais sur la période du segment scellé ; chaque fenêtre lit ses seules barres
``[train.start, test.end)`` et ne trade que dans son test ; purge ; résultat consigné, quel qu'il soit.

- **Entraînement** : la stratégie est déterministe et ses paramètres sont préenregistrés ; la partie d'entraînement
  sert d'historique (indicateurs) et n'ajuste rien. L'optimisation de variantes relève du jalon 2.5.
- **Positions** : une position compte une fois (fermetures partielles regroupées), en R net. Une position fermée par
  la fin des barres de la fenêtre (``END_OF_DATA``) n'est pas terminée : sa détention atteint la fin du test, elle est
  purgée et comptée comme telle, jamais lue comme un résultat.
- **Témoin aléatoire** : ``baseline_factory`` (``RandomWitness`` à la graine de l'expérience) est exécuté sur les
  mêmes fenêtres, les mêmes barres et les mêmes scénarios de coûts ; sa moyenne hors échantillon est la référence de
  ``decision.MarketEvidence``.
- **Distribution du témoin** (version 2 des seuils, N13-bis) : ``seeds`` témoins (199), aux graines dérivées de celle
  de l'expérience (``validation.witness_seeds``), tournent sur les mêmes fenêtres et les mêmes barres, au seul scénario
  ``REALISTIC``, sous la même purge ; leurs moyennes hors échantillon (``WalkForwardReport.witness_means``) forment la
  distribution du témoin de ``MarketEvidence.witness_means``. En version 1, rien ne change. En version 2, une
  spécification hors du protocole est refusée avant toute consignation.
- **Test principal** : sur toutes les positions hors échantillon du scénario ``REALISTIC``, dans l'ordre de leur
  fermeture ; un test refusé (échantillon trop petit, variance nulle) donne ``p_value = None`` et sa raison.
- **Critères de rejet R1 à R7** (version 2) : ``WalkForwardReport.closed_trades`` rend les trades du test principal
  (sens, sortie au stop, fenêtre) ; ``rejection_report`` les juge, avec les années civiles UTC de la région comme
  sous-périodes (R2) et le témoin déclaré dans ``failure_criteria`` (R7, ``validation.declaration``).
- **Fenêtres déjà exposées** : une fenêtre de test qui chevauche l'exposition antérieure d'une autre expérience de
  la famille, ou un usage déclaré, sur un même instrument ou un même sous-jacent déclaré (ADR 0035, § 7), est comptée
  à part (``previously_exposed_windows``) ; une conclusion ``MARKET`` est alors refusée. Une telle exposition
  antérieure, sur données réelles, dont un instrument n'a pas de sous-jacent déclaré, fait refuser l'exécution avant
  la consignation de l'exposition, donc avant toute lecture.

Le résultat reste ``INCONCLUSIVE`` : la décision demande la famille complète (``validation.decision``). Rien ici
n'autorise un trading ni ne qualifie une stratégie.
"""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Final, Literal
from uuid import UUID

from pydantic import JsonValue

from traderia.core.contracts import Bar, Side
from traderia.core.contracts.lab import CostScenarioResult, ExperimentResult, ExperimentSpec
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.lab.data import DatasetCatalog
from traderia.lab.registry import DataExposure, EquivalenceIndex
from traderia.lab.validation.config import BoundThresholds
from traderia.lab.validation.decision import MarketEvidence
from traderia.lab.validation.declaration import read_witness_declaration, witness_config_strings
from traderia.lab.validation.errors import ValidationRuleError
from traderia.lab.validation.protocol import protocol_refusals, witness_seeds
from traderia.lab.validation.rejection import REJECTION_FAMILIES, ClosedTrade, RejectionReport, rejection_criteria
from traderia.lab.validation.splits import (
    TradingCalendar,
    WalkForwardScheme,
    WalkForwardWindow,
    walk_forward_for_split,
    yearly_subperiods,
)
from traderia.lab.validation.walkforward import WalkForwardResult, family_exposure_check, run_walk_forward

from .costs import RunScenario, ScenarioCosts, scenarios
from .engine import BacktestEngine
from .errors import BacktestError
from .feed import build_series
from .instruments import execution_costs_status
from .metrics import trades_digest
from .records import TradeRecord
from .runner import (
    EXECUTION_KIND,
    HYPOTHESES,
    BacktestRequest,
    ExecutionPrudence,
    ExperimentRecorder,
    OpenedRun,
    aborted_result,
    data_defects,
    data_quality_record,
    declared_costs_record,
    declared_costs_text,
    execution_prudence,
    load_request_bars,
    open_run,
    primary_test_metrics,
    run_config,
    server_day_measured,
    server_day_record,
    target_rule_for,
)
from .strategy import StrategyFactory
from .witnesses import RandomWitness

Arm = Literal["STRATEGY", "BASELINE", "WITNESS"]
CALENDAR_ASSUMPTION: Final = "H-VAL-01"
WALK_FORWARD_VERSION: Final = "1.0.0"
_STRESS: Final = ("SPREAD_STRESS", "COST_MARKUP", "COMBINED_STRESS")


@dataclass(frozen=True, slots=True)
class PositionObservation:
    """Une position d'une fenêtre : détention, R net, scénario et bras (stratégie ou témoin)."""

    arm: Arm
    scenario: RunScenario
    window: int
    ticket: int
    opened_at: datetime
    closed_at: datetime
    value: float
    truncated: bool  # fermée par la fin des barres de la fenêtre : détention prolongée jusqu'à la fin du test
    side: Side
    stopped: bool  # dernière sortie au stop serveur (critère R3)
    witness: int | None = None  # rang de la graine du témoin (bras WITNESS, version 2), sinon aucun


def position_observations(
    trades: Sequence[TradeRecord],
    *,
    arm: Arm,
    scenario: RunScenario,
    window: WalkForwardWindow,
    witness: int | None = None,
) -> list[PositionObservation]:
    grouped: dict[int, list[TradeRecord]] = defaultdict(list)
    for trade in trades:
        grouped[trade.ticket].append(trade)
    observations = []
    for ticket, items in grouped.items():
        risk = sum((t.risk_money for t in items), start=items[0].risk_money * 0)
        if risk <= 0:
            raise BacktestError(f"position {ticket} sans risque initial : R indéfini")
        net = sum((t.net_pnl for t in items), start=items[0].net_pnl * 0)
        truncated = any(t.exit_reason == "END_OF_DATA" for t in items)
        last = max(items, key=lambda t: t.closed_at)
        observations.append(
            PositionObservation(
                arm=arm,
                scenario=scenario,
                window=window.index,
                ticket=ticket,
                opened_at=min(t.opened_at for t in items),
                closed_at=window.test.end if truncated else max(t.closed_at for t in items),
                value=float(net / risk),
                truncated=truncated,
                side=items[0].side,
                stopped=last.exit_reason == "STOP",
                witness=witness,
            )
        )
    return sorted(observations, key=lambda o: (o.closed_at, o.ticket))


@dataclass(frozen=True, slots=True)
class WalkForwardRequest:
    backtest: BacktestRequest
    scheme: WalkForwardScheme
    baseline_factory: StrategyFactory | None = None
    """Témoin aléatoire à la graine de l'expérience ; absent, une conclusion ``MARKET`` est refusée."""


@dataclass(frozen=True, slots=True)
class WalkForwardReport:
    result: ExperimentResult
    exposure: DataExposure
    windows: tuple[WalkForwardWindow, ...]
    walk_forward: WalkForwardResult[PositionObservation]
    execution_prudence: ExecutionPrudence
    server_day_measured: bool
    data_quality_resolved: bool
    evaluated: Mapping[tuple[Arm, RunScenario], int] = field(default_factory=dict)
    witness_seeds: tuple[int, ...] = ()  # version 2 : graines des témoins, dans leur ordre ; vide sinon
    calendar: TradingCalendar | None = None  # jours de trading de la région, lus dans les barres (H-VAL-01)
    witness_config: Mapping[str, str] | None = None  # paramètres du témoin aléatoire employé (critère R7)

    def closed_trades(self) -> tuple[ClosedTrade, ...]:
        """Les trades du test principal (stratégie, ``REALISTIC``, hors échantillon), dans l'ordre de fermeture."""
        return tuple(
            ClosedTrade(closed_at=o.closed_at, side=o.side, r=o.value, stopped=o.stopped, window=o.window)
            for o in self.walk_forward.out_of_sample
            if (o.arm, o.scenario) == ("STRATEGY", "REALISTIC")
        )

    def values(self, arm: Arm = "STRATEGY", scenario: RunScenario = "REALISTIC") -> list[float]:
        """R hors échantillon, dans l'ordre de fermeture (fenêtres successives)."""
        return oos_values(self.walk_forward, arm, scenario)

    def witness_means(self) -> tuple[float, ...] | None:
        """R moyen hors échantillon de chaque témoin, dans l'ordre des graines ; aucun si la distribution n'a pas été
        produite ou si un témoin n'a gardé aucune position (distribution incomplète, jamais complétée)."""
        return witness_means(self.walk_forward, len(self.witness_seeds))


def oos_values(
    outcome: WalkForwardResult[PositionObservation], arm: Arm = "STRATEGY", scenario: RunScenario = "REALISTIC"
) -> list[float]:
    return [o.value for o in outcome.out_of_sample if (o.arm, o.scenario) == (arm, scenario)]


def witness_means(outcome: WalkForwardResult[PositionObservation], count: int) -> tuple[float, ...] | None:
    if count < 1:
        return None
    by_witness: dict[int, list[float]] = defaultdict(list)
    for o in outcome.out_of_sample:
        if (o.arm, o.scenario) == ("WITNESS", "REALISTIC") and o.witness is not None:
            by_witness[o.witness].append(o.value)
    if set(by_witness) != set(range(count)):
        return None
    return tuple(math.fsum(by_witness[index]) / len(by_witness[index]) for index in range(count))


def _mean(values: Sequence[float]) -> float | None:
    return math.fsum(values) / len(values) if values else None


class _WindowEvaluator:
    def __init__(self, request: WalkForwardRequest, bars: Sequence[Bar], witness_seeds: Sequence[int] = ()) -> None:
        backtest = request.backtest
        if backtest.spec.cost_stress is None:
            raise BacktestError("scénarios de coûts majorés absents de la spécification")
        self.request = request
        self.bars = sorted(bars, key=lambda b: b.open_time_utc)
        self.scenarios: tuple[ScenarioCosts, ...] = tuple(scenarios(backtest.spec.cost_stress))
        self.evaluated: dict[tuple[Arm, RunScenario], int] = defaultdict(int)
        self.digests: dict[str, JsonValue] = {}
        self.witness_seeds = tuple(witness_seeds)

    def arms(self) -> list[tuple[Arm, StrategyFactory]]:
        arms: list[tuple[Arm, StrategyFactory]] = [("STRATEGY", self.request.backtest.strategy_factory)]
        if self.request.baseline_factory is not None:
            arms.append(("BASELINE", self.request.baseline_factory))
        return arms

    def __call__(self, window: WalkForwardWindow) -> list[PositionObservation]:
        backtest = self.request.backtest
        seed = backtest.spec.seed
        start, end = window.train.start, window.test.end
        bars = [b for b in self.bars if start <= b.open_time_utc < end]
        if not bars:
            raise BacktestError(f"fenêtre {window.index} sans barre")
        observations: list[PositionObservation] = []
        for arm, factory in self.arms():
            series = build_series(bars, factory(seed).timeframes, backtest.server_day)
            engine = BacktestEngine(
                series,
                backtest.instruments,
                execution_timeframe=backtest.execution_timeframe,
                target_rule=target_rule_for(backtest.spec.registered_at),
            )
            for scenario in self.scenarios:
                outcome = engine.run(
                    factory(seed),
                    scenario=scenario,
                    sizing=backtest.sizing,
                    trading_start=window.test.start,
                    trading_end=window.test.end,
                )
                found = position_observations(outcome.trades, arm=arm, scenario=scenario.name, window=window)
                self.evaluated[arm, scenario.name] += len(found)
                self.digests[f"{window.index}:{arm}:{scenario.name}"] = trades_digest(outcome.trades)
                observations.extend(found)
        observations.extend(self._witnesses(window, bars))
        return observations

    def _witnesses(self, window: WalkForwardWindow, bars: Sequence[Bar]) -> list[PositionObservation]:
        """Version 2 : chaque graine de témoin sur la fenêtre, au scénario ``REALISTIC`` ; une empreinte par fenêtre
        couvre tous les témoins, dans l'ordre des graines."""
        factory = self.request.baseline_factory
        if not self.witness_seeds or factory is None:
            return []
        backtest = self.request.backtest
        realistic = next(item for item in self.scenarios if item.name == "REALISTIC")
        series = build_series(bars, factory(self.witness_seeds[0]).timeframes, backtest.server_day)
        engine = BacktestEngine(
            series,
            backtest.instruments,
            execution_timeframe=backtest.execution_timeframe,
            target_rule=target_rule_for(backtest.spec.registered_at),
        )
        observations: list[PositionObservation] = []
        digests: list[str] = []
        for index, seed in enumerate(self.witness_seeds):
            outcome = engine.run(
                factory(seed),
                scenario=realistic,
                sizing=backtest.sizing,
                trading_start=window.test.start,
                trading_end=window.test.end,
            )
            found = position_observations(
                outcome.trades, arm="WITNESS", scenario=realistic.name, window=window, witness=index
            )
            self.evaluated["WITNESS", realistic.name] += len(found)
            digests.append(trades_digest(outcome.trades))
            observations.extend(found)
        joined = hashlib.sha256("".join(digests).encode()).hexdigest()
        self.digests[f"{window.index}:WITNESS:{realistic.name}"] = joined
        return observations


def run_walk_forward_experiment(
    request: WalkForwardRequest,
    *,
    recorder: ExperimentRecorder,
    catalog: DatasetCatalog,
    clock: Clock,
    repository: Path,
    bound: BoundThresholds,
    prior_exposures: Sequence[DataExposure],
    family_experiment_ids: Sequence[UUID],
    equivalences: EquivalenceIndex,
) -> WalkForwardReport:
    """``prior_exposures``, ``family_experiment_ids`` et ``equivalences`` : lus au registre avant l'appel (expositions
    antérieures, essais enregistrés de la famille, sous-jacents déclarés), pour repérer les fenêtres déjà exposées.
    Sans valeur par défaut : un oubli ferait passer une période exposée pour vierge.

    Ordre : contrôle des expositions de la famille (refus d'un usage antérieur sur un sous-jacent non déclaré), puis
    consignation de l'exposition (refus d'un instrument lu sans sous-jacent déclaré), puis seulement la lecture."""
    backtest = request.backtest
    spec = backtest.spec
    if backtest.phase != "EXPLORATION" or spec.purpose == "CONFIRMATORY":
        raise BacktestError("le walk-forward lit la seule région de développement, jamais le segment scellé")
    if spec.split is None:
        raise BacktestError("un walk-forward préenregistre sa séparation chronologique")
    sealed = spec.sealed_segment()
    if sealed is None:  # pragma: no cover (séparation présente)
        raise BacktestError("segment scellé introuvable")
    refusals = protocol_refusals(spec, bound)
    if refusals:
        raise BacktestError(f"spécification hors du protocole de la version {bound.version} : {' ; '.join(refusals)}")
    baseline = bound.thresholds.random_baseline
    seeds: tuple[int, ...] = ()
    if baseline.seeds is not None and request.baseline_factory is not None:
        seeds = witness_seeds(spec.seed, baseline.seeds)
    start, end = spec.split.start, spec.split.validation_end
    config: dict[str, JsonValue] = {
        **run_config(backtest, start, end),
        "walk_forward_version": WALK_FORWARD_VERSION,
        "scheme": _scheme_config(request.scheme),
        "baseline": None if request.baseline_factory is None else request.baseline_factory(spec.seed).ref.strategy_id,
        "validation_config": f"{bound.version} sha256:{bound.sha256}",
    }
    if seeds:
        config["witnesses"] = len(seeds)
    opened = open_run(backtest, recorder=recorder, catalog=catalog, clock=clock, repository=repository, config=config)
    run = opened.run
    exposure = DataExposure(
        exposure_id=uuid7(),
        exposed_at=clock.now(),
        role="EXPLORATION",
        scope="PRICES",
        claim=spec.claim,
        experiment_id=spec.experiment_id,
        run_id=run.run_id,
        datasets=opened.datasets,
        instruments=opened.instruments,
        start=start,
        end=end,
        data_origins=spec.data_origins,
    )
    try:
        check = family_exposure_check(  # refuse un usage antérieur sur un sous-jacent non déclaré, avant tout
            prior_exposures,
            experiment_id=spec.experiment_id,
            family_experiment_ids=family_experiment_ids,
            instruments=opened.instruments,
            equivalences=equivalences,
        )
        recorder.record_exposure(exposure)  # avant toute lecture, calendrier compris
    except (Exception, KeyboardInterrupt, SystemExit) as error:  # même raison que dans ``run_prepared``
        recorder.record_result(aborted_result(backtest, opened, None, clock, error), run.run_id)
        raise
    try:
        bars = load_request_bars(backtest, catalog=catalog, clock=clock, start=start, end=end)
        calendar = TradingCalendar.from_timestamps(b.open_time_utc for b in bars)
        windows = walk_forward_for_split(spec.split, calendar, request.scheme, sealed)
        evaluator = _WindowEvaluator(request, bars, seeds)

        def before_read(window: WalkForwardWindow) -> None:
            if not (start <= window.train.start and window.test.end <= end):
                raise BacktestError(f"fenêtre {window.index} hors de la région exposée")

        outcome = run_walk_forward(windows, before_read=before_read, evaluate=evaluator, previously_exposed=check)
        result = _result(request, outcome, evaluator=evaluator, opened=opened, clock=clock, bound=bound)
    except (Exception, KeyboardInterrupt, SystemExit) as error:  # même raison que dans ``run_prepared``
        recorder.record_result(aborted_result(backtest, opened, None, clock, error), run.run_id)
        raise
    recorder.record_result(result, run.run_id)
    return WalkForwardReport(
        result=result,
        exposure=exposure,
        windows=windows,
        walk_forward=outcome,
        execution_prudence=execution_prudence(backtest),
        server_day_measured=server_day_measured(backtest),
        data_quality_resolved=not data_defects(spec, opened.quality),
        evaluated=dict(evaluator.evaluated),
        witness_seeds=seeds,
        calendar=calendar,
        witness_config=_witness_config(request.baseline_factory, spec.seed),
    )


def _witness_config(factory: StrategyFactory | None, seed: int) -> dict[str, str] | None:
    if factory is None:
        return None
    witness = factory(seed)
    return witness_config_strings(witness.config) if isinstance(witness, RandomWitness) else None


def rejection_report(report: WalkForwardReport, spec: ExperimentSpec, bound: BoundThresholds) -> RejectionReport:
    """Critères R1 à R7 de la version 2 sur les trades du test principal ; R8 reste « segment scellé pas encore lu ».

    Sous-périodes : années civiles UTC de la région de développement (règle approuvée). Témoin : la déclaration lue
    selon l'ADR 0047 (``read_witness_declaration``) ; absente, illisible ou déclarée deux fois différemment, R7 rejette
    avec sa raison. Un témoin employé qui n'est pas un
    ``RandomWitness`` n'a aucune configuration comparable : R7 rejette aussi."""
    family = spec.strategy_id
    if family is None or family not in REJECTION_FAMILIES:
        raise ValidationRuleError(f"famille {family} hors des critères R1 à R8")
    if spec.split is None or report.calendar is None:
        raise ValidationRuleError("critères R1 à R8 : séparation chronologique et calendrier du walk-forward requis")
    reading = read_witness_declaration(spec)  # ADR 0047 : forme structurée, ligne, ou les deux concordantes
    return rejection_criteria(
        report.closed_trades(),
        family=family,
        subperiods=yearly_subperiods(report.calendar, spec.split.start, spec.split.validation_end),
        witness_declared=reading.config,
        witness_used=dict(report.witness_config or {}),
        sealed_mean=None,
        bound=bound,
        seed=spec.seed,
        witness_problem=reading.problem,
    )


def _scheme_config(scheme: WalkForwardScheme) -> dict[str, JsonValue]:
    return {
        "mode": scheme.mode,
        "train_trading_days": scheme.train_trading_days,
        "test_trading_days": scheme.test_trading_days,
        "step_trading_days": scheme.step_trading_days,
        "embargo_trading_days": scheme.embargo_trading_days,
    }


def _scenario_results(
    outcome: WalkForwardResult[PositionObservation], evaluator: _WindowEvaluator
) -> tuple[CostScenarioResult, ...]:
    results = []
    for scenario in evaluator.scenarios:
        if scenario.contract_scenario is None:
            continue
        values = oos_values(outcome, "STRATEGY", scenario.name)
        results.append(
            CostScenarioResult(
                scenario=scenario.contract_scenario,
                spread_multiplier=scenario.spread_multiplier,
                cost_markup=scenario.cost_markup,
                n_observations=len(values),
                metrics={"mean_r": _mean(values), "total_r": math.fsum(values), "n_positions": len(values)},
            )
        )
    return tuple(results)


def _window_metrics(outcome: WalkForwardResult[PositionObservation]) -> list[JsonValue]:
    rows: list[JsonValue] = []
    for item in outcome.windows:
        kept = [o for o in item.kept if (o.arm, o.scenario) == ("STRATEGY", "REALISTIC")]
        rows.append(
            {
                "index": item.window.index,
                "train": [item.window.train.start.isoformat(), item.window.train.end.isoformat()],
                "test": [item.window.test.start.isoformat(), item.window.test.end.isoformat()],
                "train_trading_days": item.window.train.trading_days,
                "test_trading_days": item.window.test.trading_days,
                "kept_realistic": len(kept),
                "purged_all_arms_and_scenarios": item.purged,
                "previously_exposed": item.previously_exposed,
            }
        )
    return rows


def _result(
    request: WalkForwardRequest,
    outcome: WalkForwardResult[PositionObservation],
    *,
    evaluator: _WindowEvaluator,
    opened: OpenedRun,
    clock: Clock,
    bound: BoundThresholds,
) -> ExperimentResult:
    spec = request.backtest.spec
    realistic = oos_values(outcome)
    primary = primary_test_metrics(spec, realistic, bound)
    kept = {key: len(oos_values(outcome, *key)) for key in sorted(evaluator.evaluated)}
    baseline: dict[str, JsonValue] | None = None
    if request.baseline_factory is not None:
        baseline = {name: _mean(oos_values(outcome, "BASELINE", name)) for name in ("REALISTIC", *_STRESS)}
    metrics: dict[str, JsonValue] = {
        "execution_kind": EXECUTION_KIND,
        "market_data_origins": [origin.value for origin in spec.data_origins],
        "phase": "EXPLORATION",
        "hypotheses": [*HYPOTHESES, CALENDAR_ASSUMPTION],
        "walk_forward_version": WALK_FORWARD_VERSION,
        "scheme": _scheme_config(request.scheme),
        "windows": _window_metrics(outcome),
        "out_of_sample_positions": {f"{arm}:{scenario}": count for (arm, scenario), count in kept.items()},
        "purged_positions": {
            f"{arm}:{scenario}": evaluator.evaluated[arm, scenario] - count for (arm, scenario), count in kept.items()
        },
        "previously_exposed_windows": outcome.previously_exposed_windows,
        "virgin_out_of_sample_realistic": sum(
            1 for o in outcome.virgin_out_of_sample if (o.arm, o.scenario) == ("STRATEGY", "REALISTIC")
        ),
        "mean_r_realistic": _mean(realistic),
        "random_baseline_mean_r": baseline,
        "primary_test": primary,
        "execution_costs": execution_costs_status(request.backtest.instruments.values()),
        "execution_prudence": execution_prudence(request.backtest),
        "trades_sha256": evaluator.digests,
        "validation_config_version": bound.version,
        "validation_config_sha256": bound.sha256,
        "research_conclusion_only": True,
        **server_day_record(request.backtest),
        **data_quality_record(spec, opened.quality),
        **declared_costs_record(request.backtest),
    }
    if evaluator.witness_seeds:
        means = witness_means(outcome, len(evaluator.witness_seeds))
        metrics["witness_seeds"] = len(evaluator.witness_seeds)
        metrics["witness_means_r"] = None if means is None else list(means)
    p_value = primary.get("p_value")
    return ExperimentResult(
        result_id=uuid7(),
        experiment_id=spec.experiment_id,
        completed_at=clock.now(),
        status="COMPLETED",
        decision="INCONCLUSIVE",
        claim=spec.claim,
        n_observations=len(realistic),
        n_unit="TRADES",
        metrics=metrics,
        cost_scenarios=_scenario_results(outcome, evaluator),
        p_value=p_value if isinstance(p_value, float) else None,
        data_origins=spec.data_origins,
        reproducibility=opened.reproducibility,
        analysis=declared_costs_text(request.backtest)
        + (
            f"Walk-forward à exécution simulée ({EXECUTION_KIND}) sur la région de développement, "
            f"{len(outcome.windows)} fenêtres ; positions hors échantillon seulement, purgées et sous embargo. "
            "Mesure du passé : jamais une qualification prospective ni une autorisation de trading. Décision à "
            "prendre sur la famille complète (validation.decision)."
        ),
    )


def market_evidence(
    report: WalkForwardReport,
    *,
    configurations_tested: int,
    pbo: float | None,
    deflated_sharpe: float | None,
) -> MarketEvidence:
    """Preuves de marché d'un walk-forward : moyennes hors échantillon de la stratégie (réaliste et majorées), du
    témoin aléatoire et fenêtres déjà exposées. ``pbo`` et ``deflated_sharpe`` viennent de la famille."""
    strategy = _mean(report.values())
    if strategy is None:
        raise BacktestError("aucune position hors échantillon : aucune preuve de marché")
    stressed = {name: mean for name in _STRESS if (mean := _mean(report.values("STRATEGY", name))) is not None}
    baseline = _mean(report.values("BASELINE", "REALISTIC"))
    return MarketEvidence(
        execution_prudence=report.execution_prudence,
        server_day_measured=report.server_day_measured,
        data_quality_resolved=report.data_quality_resolved,
        stressed_means=stressed,
        strategy_mean=strategy,
        random_baseline_mean=baseline,
        configurations_tested=configurations_tested,
        pbo=pbo,
        deflated_sharpe=deflated_sharpe,
        previously_exposed_windows=report.walk_forward.previously_exposed_windows,
        witness_means=report.witness_means(),
    )
